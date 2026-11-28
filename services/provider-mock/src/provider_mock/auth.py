"""Bearer-token authentication. The caller identity is the token."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Sequence


def caller_id(token: str) -> str:
    """Stable caller identity derived from a token, so raw tokens are never stored or logged."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def authenticate(authorization: str | None, tokens: Sequence[str]) -> str | None:
    """Return the caller identity for an ``Authorization`` header, or None when it is not valid."""
    if authorization is None:
        return None
    scheme, _, credential = authorization.partition(" ")
    presented = credential.strip()
    if scheme.lower() != "bearer" or not presented:
        return None
    matched: str | None = None
    for token in tokens:
        # Compare against every token so timing does not reveal which one matched.
        if hmac.compare_digest(presented.encode("utf-8"), token.encode("utf-8")):
            matched = token
    return None if matched is None else caller_id(matched)
