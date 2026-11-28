"""Keeps the docstring quotations honest: every quoted contract sentence must really exist."""

from __future__ import annotations

import importlib
import inspect
import re
from pathlib import Path
from typing import Any

from tests.support import Contract

# A docstring cites the contract as:  <Where>: "<sentence copied from openAPI.json>"
_CITATION = re.compile(
    r'^\s*(?:Contract|Schema|Response|Parameter|Security scheme)[^:\n]*: "', re.M
)
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"', re.S)


def _strings(node: Any) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [text for value in node.values() for text in _strings(value)]  # type: ignore[reportUnknownVariableType]
    if isinstance(node, list):
        return [text for value in node for text in _strings(value)]  # type: ignore[reportUnknownVariableType]
    return []


def _normalize(text: str) -> str:
    return " ".join(text.split())


def _test_docstrings() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in sorted(Path(__file__).parent.glob("test_*.py")):
        module = importlib.import_module(f"tests.{path.stem}")
        for name, function in inspect.getmembers(module, inspect.isfunction):
            if name.startswith("test_") and function.__doc__:
                found.append((f"{path.name}::{name}", function.__doc__))
    return found


def test_quoted_contract_sentences_exist_verbatim(contract: Contract) -> None:
    """Every sentence a test quotes after a contract citation is a verbatim substring of a
    description in the unmodified openAPI.json, and the suite quotes a meaningful number."""
    haystack = [_normalize(text) for text in _strings(contract.spec)]
    quotes: list[tuple[str, str]] = []
    for test_id, doc in _test_docstrings():
        for citation in _CITATION.finditer(doc):
            match = _QUOTED.match(doc, citation.end() - 1)
            assert match is not None, f"{test_id}: unterminated quotation"
            quotes.append((test_id, _normalize(match.group(1))))

    missing = sorted(
        {
            f"{test_id}: {quote!r}"
            for test_id, quote in quotes
            if not any(quote in text for text in haystack)
        }
    )
    assert not missing, "quotations not found in openAPI.json:\n" + "\n".join(missing)
    assert len({quote for _, quote in quotes}) >= 40
