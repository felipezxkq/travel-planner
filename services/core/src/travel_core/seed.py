"""Seed the test identities: `python -m travel_core.seed`. Safe to run repeatedly.

The assignment allows test identities instead of an identity system. Sign-in is choosing one of
these; there are no passwords.
"""

import asyncio
import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from travel_core.config import get_settings
from travel_core.models import Trip, TripChange, TripMember, User
from travel_core.runtime import Runtime

TEST_USERS = (
    ("alice", "Alice (organizer in the demo)"),
    ("bob", "Bob (editor in the demo)"),
    ("carol", "Carol (viewer in the demo)"),
    ("dave", "Dave (not a participant)"),
)


def user_id_for(handle: str) -> uuid.UUID:
    """Stable ids, so seeding twice or on another machine yields the same users."""
    return uuid.uuid5(uuid.NAMESPACE_DNS, f"{handle}.test-identity.travel-planner")


async def seed_users(rt: Runtime) -> None:
    async with rt.sessions() as session, session.begin():
        for handle, name in TEST_USERS:
            statement = insert(User).values(id=user_id_for(handle), handle=handle, display_name=name)
            await session.execute(statement.on_conflict_do_nothing(index_elements=[User.handle]))


async def seed_demo_trip(rt: Runtime) -> None:
    """A starting point for the demo walkthrough: one shared trip, created only on an empty database."""
    alice, bob, carol = (user_id_for(h) for h in ("alice", "bob", "carol"))
    async with rt.sessions() as session, session.begin():
        if await session.scalar(select(func.count()).select_from(Trip)):
            return
        trip = Trip(
            name="Lisbon in June",
            destinations=["Lisbon"],
            starts_on=date(2030, 6, 10),
            ends_on=date(2030, 6, 13),
            travelers=2,
            budget_cents=150_000,
            created_by=alice,
        )
        session.add(trip)
        await session.flush()
        for user, role in ((alice, "organizer"), (bob, "editor"), (carol, "viewer")):
            session.add(TripMember(trip_id=trip.id, user_id=user, role=role, added_by=alice))
        session.add(
            TripChange(trip_id=trip.id, seq=1, actor_id=alice, kind="trip_created", summary="Created the demo trip.")
        )


async def main() -> None:
    rt = Runtime.build(get_settings())
    try:
        await seed_users(rt)
    finally:
        await rt.aclose()


if __name__ == "__main__":
    asyncio.run(main())
