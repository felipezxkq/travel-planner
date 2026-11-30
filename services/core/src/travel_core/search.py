"""Option search (PRD US-03): call the provider, tell the four outcomes apart, and be explicit about freshness.

Reuse policy. Complete results are kept in memory for a short time, keyed by the full query. An
entry is dropped at the earliest of the configured TTL and the first `validUntil` among its
offers, so a cached list never contains a quote that has since expired. Partial and failed
results are never cached: that would freeze a transient supplier outage. Every response says
whether it came from the cache and how old it is, and a caller can ask for a fresh search. Cached
results are never used to book: booking
always re-reads current terms from the provider, and the provider validates them atomically.

The cache is per process. With several replicas they may show slightly different estimates for up
to the TTL, which is acceptable for estimates and is documented as a limit.

One stalled supplier. The provider answers a search for all of its suppliers in one response, so
a supplier that stalls can hold that whole response past our deadline. When that happens the
suppliers seen in earlier answers are asked one by one, in parallel, for a short time: those
that answer are shown, the rest are named as not having answered, and the result is always
reported as partial (the contract has no way to list suppliers, so one we have never seen could
be missing). With no supplier known yet, the search fails as before.
"""

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import select

from travel_core import planning, views
from travel_core.authz import Action, authorize
from travel_core.clock import utcnow
from travel_core.models import BookingIntent, ItineraryItem, Trip
from travel_core.provider.client import Lane
from travel_core.provider.types import (
    Offer,
    ProviderRefused,
    ProviderUnreachable,
    SearchQuery,
    SearchResult,
    SupplierWarning,
)
from travel_core.runtime import Runtime
from travel_core.schemas import OfferOut, SearchIn, SearchOut, SupplierWarningOut

log = logging.getLogger("travel_core.search")


@dataclass
class _Entry:
    result: SearchResult
    stored_monotonic: float
    expires_monotonic: float


class SearchCache:
    def __init__(self, ttl_s: int, max_entries: int):
        self._ttl = ttl_s
        self._max = max_entries
        self._entries: dict[SearchQuery, _Entry] = {}

    def get(self, query: SearchQuery) -> tuple[SearchResult, int] | None:
        entry = self._entries.get(query)
        if entry is None:
            return None
        now = time.monotonic()
        if now >= entry.expires_monotonic:
            del self._entries[query]
            return None
        return entry.result, int(now - entry.stored_monotonic)

    def put(self, query: SearchQuery, result: SearchResult) -> None:
        if result.partial or self._ttl <= 0:
            return
        now_wall = utcnow()
        lifetime = float(self._ttl)
        for offer in result.offers:
            lifetime = min(lifetime, (offer.valid_until - now_wall).total_seconds())
        if lifetime <= 0:
            return
        if len(self._entries) >= self._max:
            self._entries.pop(next(iter(self._entries)))
        now = time.monotonic()
        self._entries[query] = _Entry(result, now, now + lifetime)

    def clear(self) -> None:
        self._entries.clear()


def get_cache(rt: Runtime) -> SearchCache:
    cache = rt.extras.get("search_cache")
    if cache is None:
        cache = SearchCache(rt.settings.search_cache_ttl_s, rt.settings.search_cache_max_entries)
        rt.extras["search_cache"] = cache
    return cache


def known_suppliers(rt: Runtime) -> set[str]:
    """Supplier ids seen in provider answers so far (per process). The contract offers no way to list them."""
    known = rt.extras.get("known_suppliers")
    if known is None:
        known = set()
        rt.extras["known_suppliers"] = known
    return known


async def search_each_supplier(rt: Runtime, query: SearchQuery, lane: Lane) -> SearchResult | None:
    """Ask each known supplier separately after the combined search gave no answer in time.

    Returns None when no supplier is known or none answered. The result is always partial: a
    supplier never seen before cannot be asked, so completeness cannot be claimed.
    """
    suppliers = sorted(known_suppliers(rt))
    if not suppliers:
        return None
    tasks = {
        asyncio.create_task(rt.provider.search_offers(replace(query, provider_id=supplier), lane=lane)): supplier
        for supplier in suppliers
    }
    wait_s = min(rt.settings.search_fallback_wait_s, rt.settings.provider_deadline_s)
    _, pending = await asyncio.wait(tasks, timeout=wait_s)
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)

    offers: list[Offer] = []
    warnings: dict[str, SupplierWarning] = {}
    searched_at: datetime | None = None
    answered = 0
    for task, supplier in tasks.items():
        if task in pending:
            warnings[supplier] = SupplierWarning(supplier, "PROVIDER_TIMEOUT", f"{supplier} did not answer in time.")
            continue
        error = task.exception()
        if error is None:
            result = task.result()
            answered += 1
            offers.extend(result.offers)
            for warning in result.warnings:
                warnings.setdefault(warning.provider_id, warning)
            searched_at = result.searched_at if searched_at is None else max(searched_at, result.searched_at)
        elif isinstance(error, ProviderRefused):
            if error.refused.http_status == 400:
                continue  # the provider no longer accepts this supplier id for this search
            warnings[supplier] = SupplierWarning(supplier, error.refused.code, error.refused.message)
        elif isinstance(error, ProviderUnreachable):
            warnings[supplier] = SupplierWarning(supplier, "PROVIDER_TIMEOUT", f"{supplier} did not answer in time.")
        else:
            raise error
    if answered == 0 or searched_at is None:
        return None
    return SearchResult(offers=tuple(offers), partial=True, warnings=tuple(warnings.values()), searched_at=searched_at)


def normalize_query(data: SearchIn, trip: Trip) -> SearchQuery:
    """Missing dates and party size default to the trip's. Location matching is case-insensitive per the contract."""
    return SearchQuery(
        category=data.category,
        destination=data.destination.strip().casefold(),
        origin=data.origin.strip().casefold() if data.origin else None,
        starts_on=(data.starts_on or trip.starts_on).isoformat(),
        ends_on=(data.ends_on or trip.ends_on).isoformat(),
        travelers=data.travelers or trip.travelers,
        provider_id=data.provider_id,
    )


def rank_offers(offers: list[Offer], *, max_price_cents: int | None, text: str | None) -> list[Offer]:
    """Deterministic relevance order, documented so results are reproducible:

    1. drop offers above `max_price` and offers that do not contain every word of `text`
       (title, description, restrictions; case-insensitive);
    2. available offers before unavailable ones;
    3. cheaper first; then earlier start; then offer id as a stable tie-break.
    """
    words = [w for w in (text or "").casefold().split() if w]

    def matches(offer: Offer) -> bool:
        if max_price_cents is not None and offer.price_cents > max_price_cents:
            return False
        if words:
            haystack = " ".join([offer.title, offer.description, *offer.restrictions]).casefold()
            return all(word in haystack for word in words)
        return True

    kept = [o for o in offers if matches(o)]
    kept.sort(key=lambda o: (not o.available, o.price_cents, o.starts_at, o.id))
    return kept


def offer_out(offer: Offer, now: datetime, *, remaining_cents: int | None, in_itinerary: bool) -> OfferOut:
    return OfferOut(
        id=offer.id,
        provider_id=offer.provider_id,
        category=offer.category,  # type: ignore[arg-type]
        title=offer.title,
        description=offer.description,
        destination=offer.destination,
        origin=offer.origin,
        starts_at=offer.starts_at_raw,
        ends_at=offer.ends_at_raw,
        travelers=offer.travelers,
        price=offer.price_cents,
        revision=offer.revision,
        available=offer.available,
        valid_until=offer.valid_until,
        price_expired=offer.valid_until <= now,
        restrictions=list(offer.restrictions),
        fits_budget=None if remaining_cents is None else offer.price_cents <= remaining_cents,
        in_itinerary=in_itinerary,
    )


async def search(
    rt: Runtime, user_id: uuid.UUID, trip_id: uuid.UUID, data: SearchIn, *, lane: Lane = "interactive"
) -> SearchOut:
    async with rt.sessions() as session:
        await authorize(session, user_id, trip_id, Action.VIEW)
        trip = await session.get(Trip, trip_id)
        assert trip is not None
        query = normalize_query(data, trip)
        items = (
            await session.scalars(
                select(ItineraryItem).where(ItineraryItem.trip_id == trip_id, ItineraryItem.removed_at.is_(None))
            )
        ).all()
        intents = list((await session.scalars(select(BookingIntent).where(BookingIntent.trip_id == trip_id))).all())
        latest = views.latest_booking_per_item(intents)
        facts = [views.item_facts(i, latest.get(i.id)) for i in items]
        budget = planning.compute_budget(views.trip_facts(trip), facts, utcnow())
        selected_offer_ids = {i.offer_id for i in items}
    # The session is closed: no transaction is held while the provider is called.

    cache = get_cache(rt)
    cached = None if data.fresh else cache.get(query)
    from_cache, age = False, 0
    if cached is not None:
        result, age = cached
        from_cache = True
    else:
        try:
            result = await rt.provider.search_offers(query, lane=lane)
        except ProviderRefused as exc:
            refused = exc.refused
            if refused.http_status == 400:
                return _failed(
                    "The provider rejected this search as invalid. Check the destination, dates and supplier.",
                    refused.code,
                )
            if refused.http_status == 429:
                wait = f" Try again in {refused.retry_after_s} s." if refused.retry_after_s else " Try again shortly."
                return _failed("The provider is rate limiting searches." + wait, refused.code, refused.retry_after_s)
            return _failed("Search failed: no supplier could answer. Nothing is shown; try again.", refused.code)
        except ProviderUnreachable as exc:
            log.warning("provider search gave no usable answer: %s", exc.reason)
            fallback = await search_each_supplier(rt, query, lane) if query.provider_id is None else None
            if fallback is None:
                return _failed(
                    "Search failed: the provider did not answer in time. Nothing is shown; try again.",
                    "PROVIDER_TIMEOUT",
                )
            result = fallback
        known = known_suppliers(rt)
        known.update(offer.provider_id for offer in result.offers)
        known.update(warning.provider_id for warning in result.warnings)
        cache.put(query, result)

    now = utcnow()
    ranked = rank_offers(list(result.offers), max_price_cents=data.max_price, text=data.text)
    offers = [
        offer_out(o, now, remaining_cents=budget.remaining_cents, in_itinerary=o.id in selected_offer_ids) for o in ranked
    ]
    warnings = [SupplierWarningOut(provider_id=w.provider_id, code=w.code, message=w.message) for w in result.warnings]

    if result.partial:
        failed = ", ".join(w.provider_id for w in result.warnings) or "some suppliers"
        status, message = (
            "partial",
            f"Partial results: {failed} did not answer. Options from those suppliers are missing.",
        )
    elif not result.offers:
        status, message = "empty", "The search completed and no supplier has matching options."
    elif not offers:
        status, message = "empty", "The search completed, but no option matches your price or text filter."
    else:
        status, message = "complete", "All suppliers answered."
    return SearchOut(
        status=status,  # type: ignore[arg-type]
        message=message + " Prices are estimates, not guaranteed and not bookings.",
        offers=offers,
        warnings=warnings,
        searched_at=result.searched_at,
        from_cache=from_cache,
        age_seconds=age if from_cache else max(0, int((now - result.searched_at).total_seconds())),
        total_before_filters=len(result.offers),
    )


def _failed(message: str, code: str, retry_after: int | None = None) -> SearchOut:
    return SearchOut(
        status="failed",
        message=message,
        offers=[],
        warnings=[],
        searched_at=None,
        from_cache=False,
        age_seconds=None,
        retry_after_seconds=retry_after,
        failure_code=code,
    )
