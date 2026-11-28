"""Signed identity tokens. Only this service holds the signing secret.

Tokens carry identity only. Roles are never embedded: they are read from the database on every
authorization check, so revoking access takes effect immediately.

Two audiences:
- `app`: the browser session cookie. Accepted by the REST API and the SSE subscription.
- `mcp`: a short-lived token handed to the assistant. Accepted only by the read-only MCP endpoint;
  the REST API rejects it, so the assistant can never hold a credential that is able to write.
"""

import uuid
from datetime import timedelta
from typing import Literal

import jwt

from travel_core.clock import utcnow
from travel_core.config import Settings
from travel_core.errors import Unauthenticated

Audience = Literal["app", "mcp"]
_ALGORITHM = "HS256"
SESSION_COOKIE = "tp_session"


def issue_token(settings: Settings, user_id: uuid.UUID, audience: Audience) -> str:
    ttl = settings.session_ttl_s if audience == "app" else settings.assistant_token_ttl_s
    now = utcnow()
    claims = {"sub": str(user_id), "aud": audience, "iat": now, "exp": now + timedelta(seconds=ttl)}
    return jwt.encode(claims, settings.session_secret.get_secret_value(), algorithm=_ALGORITHM)


def verify_token(settings: Settings, token: str, audience: Audience) -> uuid.UUID:
    try:
        claims = jwt.decode(
            token,
            settings.session_secret.get_secret_value(),
            algorithms=[_ALGORITHM],
            audience=audience,
            options={"require": ["sub", "aud", "exp"]},
        )
        return uuid.UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise Unauthenticated("Sign in to continue.") from exc
