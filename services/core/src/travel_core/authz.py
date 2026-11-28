"""The single authorization decision used by REST, SSE subscriptions and MCP tools.

Roles (PRD "Users"): viewer can inspect; editor inherits viewer and can plan, book and generate
documents; organizer inherits editor and manages participants.
"""

import uuid
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from travel_core.errors import Forbidden, NotFound
from travel_core.models import TripMember


class Action(StrEnum):
    VIEW = "view"
    EDIT = "edit"
    MANAGE = "manage"


_ALLOWED: dict[str, frozenset[Action]] = {
    "viewer": frozenset({Action.VIEW}),
    "editor": frozenset({Action.VIEW, Action.EDIT}),
    "organizer": frozenset({Action.VIEW, Action.EDIT, Action.MANAGE}),
}

_DENIED_MESSAGE = {
    Action.EDIT: "Your role on this trip is view-only, so you cannot change it, request bookings or generate documents.",
    Action.MANAGE: "Only an organizer can manage participants.",
}


def role_allows(role: str, action: Action) -> bool:
    return action in _ALLOWED.get(role, frozenset())


async def authorize(session: AsyncSession, user_id: uuid.UUID, trip_id: uuid.UUID, action: Action) -> str:
    """Return the caller's role, or raise.

    A caller who is not a participant gets NotFound, the same answer as for a trip that does not
    exist, so trip identifiers cannot be probed. Call this inside the transaction that performs
    the change, after locking the trip row, so a concurrent role change cannot slip through.
    """
    role = await session.scalar(select(TripMember.role).where(TripMember.trip_id == trip_id, TripMember.user_id == user_id))
    if role is None:
        raise NotFound("Trip not found.")
    if not role_allows(role, action):
        raise Forbidden(_DENIED_MESSAGE.get(action, "You are not allowed to do this."))
    return role
