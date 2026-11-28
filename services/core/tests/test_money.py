"""Money rules (PRD US-05: USD totals, documented and reproducible rounding; guide: correct totals)."""

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError

from travel_core.money import MAX_CENTS, Cents, MoneyError, MoneyIn, format_money, format_signed_money, parse_money

cents = st.integers(min_value=0, max_value=10**12)


@given(cents)
def test_format_then_parse_is_identity(value: int) -> None:
    """Every amount survives the wire format exactly; no rounding exists to lose anything."""
    assert parse_money(format_money(value)) == value


@given(st.lists(cents, max_size=30))
def test_totals_are_exact_and_order_independent(values: list[int]) -> None:
    """A total equals the sum of its lines in any order (reproducible results)."""
    total = sum(values)
    assert sum(reversed(values)) == total
    assert parse_money(format_money(total)) == sum(parse_money(format_money(v)) for v in values)


@pytest.mark.parametrize("text,expected", [("0.00", 0), ("0.29", 29), ("420.00", 42000), ("1234567.89", 123456789)])
def test_parses_contract_strings(text: str, expected: int) -> None:
    assert parse_money(text) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "420",
        "420.0",
        "420.000",
        "1e2",
        "1E+2",
        "-1.00",
        "+1.00",
        " 1.00",
        "1.00 ",
        "01.00",
        ".50",
        "1,00",
        "",
        "NaN",
        420,
        420.0,
        0.1,
        None,
        True,
    ],
)
def test_rejects_anything_but_the_contract_string(bad: object) -> None:
    """Floats, exponent notation, wrong precision and signs never enter the system as money."""
    with pytest.raises(MoneyError):
        parse_money(bad)


def test_float_cannot_represent_what_integers_do() -> None:
    """Why floats are banned: this classic sum is wrong in binary floating point and exact in cents."""
    assert 0.1 + 0.2 != 0.3
    assert parse_money("0.10") + parse_money("0.20") == parse_money("0.30")


def test_formatting_refuses_non_integers_and_negatives() -> None:
    for bad in (1.5, "100", True, -1):
        with pytest.raises(MoneyError):
            format_money(bad)  # type: ignore[arg-type]
    assert format_signed_money(-3550) == "-35.50"
    assert format_signed_money(5) == "0.05"


class _Priced(BaseModel):
    price: Cents


class _PricedIn(BaseModel):
    price: MoneyIn


def test_api_models_serialize_money_as_string_never_number() -> None:
    """A price leaves the API as "420.00" (a JSON string), in both JSON and Python dump modes."""
    model = _Priced(price=42000)
    assert json.loads(model.model_dump_json()) == {"price": "420.00"}
    assert model.model_dump() == {"price": "420.00"}
    assert _Priced.model_validate({"price": "420.00"}).price == 42000


@pytest.mark.parametrize("bad", [420, 420.5, "420", "1e2", "-5.00", None])
def test_api_models_reject_numeric_money_input(bad: object) -> None:
    """A client sending a JSON number (or a malformed string) for money gets a validation error, not a guess."""
    with pytest.raises(ValidationError):
        _PricedIn.model_validate_json(json.dumps({"price": bad}))
    with pytest.raises(ValidationError):
        _PricedIn.model_validate({"price": bad})  # how FastAPI validates a parsed request body


def test_money_json_schema_is_a_patterned_string() -> None:
    """The published API schema tells clients money is a string, so generated frontend types cannot send numbers."""
    for model in (_Priced, _PricedIn):
        schema = model.model_json_schema()["properties"]["price"]
        assert schema["type"] == "string" and "pattern" in schema


def test_upper_bound_matches_database_bigint() -> None:
    assert parse_money(format_money(MAX_CENTS)) == MAX_CENTS
    with pytest.raises(MoneyError):
        parse_money(format_money(MAX_CENTS + 1))
