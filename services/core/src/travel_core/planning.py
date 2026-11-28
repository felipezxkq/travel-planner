"""Pure calculations over an itinerary: schedule and information checks, and the budget.

No I/O here, so these rules are cheap to test exhaustively. The simplified travel rules below
are shown to users verbatim (PRD US-04: "The application explains any simplified scheduling or
travel rules").
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from travel_core.money import format_money

SIMPLIFIED_RULES: tuple[str, ...] = (
    "All amounts are USD. An offer price covers the whole option for its stated travelers; it is never "
    "multiplied by nights or people.",
    "Totals are exact sums of cents. No rounding is applied anywhere.",
    "An option belongs to the trip when the calendar date of its start and end, read in the time offset "
    "the provider supplied, falls within the trip dates.",
    "Two options conflict when their time ranges overlap. Transport and activities are checked against "
    "each other; stays are only checked against other stays (an activity during a hotel stay is normal).",
    "No travel time between places is modelled: back-to-back options are not flagged.",
    "A night is covered when a stay includes it. Trips without any transport option are flagged.",
    "A quoted price is an estimate until booked. 'Expired' is judged by this application's clock; the "
    "provider re-checks price and availability at the moment of booking.",
)

BLOCKING_KINDS = ("activity", "transport")


@dataclass(frozen=True, slots=True)
class TripFacts:
    destinations: tuple[str, ...]
    starts_on: date
    ends_on: date
    travelers: int
    budget_cents: int


@dataclass(frozen=True, slots=True)
class ItemFacts:
    id: str
    category: str
    title: str
    destination: str
    origin: str | None
    starts_at: datetime
    ends_at: datetime
    starts_at_raw: str
    ends_at_raw: str
    travelers: int
    price_cents: int
    available: bool
    valid_until: datetime
    # Latest booking intent for this item, if any.
    booking_status: str | None = None
    booking_price_cents: int | None = None


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    severity: str  # "info" | "warning" | "problem"
    message: str
    item_ids: tuple[str, ...] = ()


_OPEN_BOOKING = ("submitting", "pending", "unknown", "needs_attention")


def has_live_booking(item: ItemFacts) -> bool:
    return item.booking_status == "confirmed" or item.booking_status in _OPEN_BOOKING


def local_date(raw: str) -> date:
    """Calendar date in the offset the provider supplied (the destination-local date)."""
    return datetime.fromisoformat(raw).date()


def analyze_itinerary(trip: TripFacts, items: list[ItemFacts], now: datetime) -> list[Finding]:
    findings: list[Finding] = []
    trip_places = {d.casefold() for d in trip.destinations}

    for item in items:
        live = has_live_booking(item)
        if not live and not item.available:
            findings.append(
                Finding(
                    "OFFER_UNAVAILABLE",
                    "problem",
                    f"“{item.title}” was unavailable when last checked. Choose another option or refresh it.",
                    (item.id,),
                )
            )
        elif not live and item.valid_until <= now:
            findings.append(
                Finding(
                    "PRICE_EXPIRED",
                    "warning",
                    f"The quoted price for “{item.title}” ({format_money(item.price_cents)} USD) has expired. "
                    "Treat it as an estimate; refresh it to see current terms.",
                    (item.id,),
                )
            )
        start_day, end_day = local_date(item.starts_at_raw), local_date(item.ends_at_raw)
        if start_day < trip.starts_on or end_day > trip.ends_on:
            findings.append(
                Finding(
                    "OUTSIDE_TRIP_DATES",
                    "warning",
                    f"“{item.title}” runs {start_day.isoformat()} to {end_day.isoformat()}, outside the trip dates "
                    f"({trip.starts_on.isoformat()} to {trip.ends_on.isoformat()}).",
                    (item.id,),
                )
            )
        if item.travelers != trip.travelers:
            findings.append(
                Finding(
                    "PARTY_SIZE_MISMATCH",
                    "warning",
                    f"“{item.title}” is priced for {item.travelers} traveler(s) but the trip has {trip.travelers}.",
                    (item.id,),
                )
            )
        places = {item.destination.casefold()}
        if item.category == "transport" and item.origin:
            places.add(item.origin.casefold())
        if not places & trip_places:
            findings.append(
                Finding(
                    "DESTINATION_NOT_IN_TRIP",
                    "warning",
                    f"“{item.title}” is in {item.destination}, which is not one of the trip destinations.",
                    (item.id,),
                )
            )

    ordered = sorted(items, key=lambda i: (i.starts_at, i.id))
    for index, first in enumerate(ordered):
        for second in ordered[index + 1 :]:
            if second.starts_at >= first.ends_at:
                break  # sorted by start: nothing later can overlap `first`
            both_blocking = first.category in BLOCKING_KINDS and second.category in BLOCKING_KINDS
            both_stays = first.category == "accommodation" and second.category == "accommodation"
            if both_blocking or both_stays:
                findings.append(
                    Finding(
                        "SCHEDULE_OVERLAP",
                        "problem",
                        f"“{first.title}” and “{second.title}” overlap in time.",
                        (first.id, second.id),
                    )
                )

    nights = [trip.starts_on + timedelta(days=n) for n in range((trip.ends_on - trip.starts_on).days)]
    covered: set[date] = set()
    for item in items:
        if item.category == "accommodation":
            day, last = local_date(item.starts_at_raw), local_date(item.ends_at_raw)
            while day < last:
                covered.add(day)
                day += timedelta(days=1)
    uncovered = [n for n in nights if n not in covered]
    if uncovered:
        listed = ", ".join(n.isoformat() for n in uncovered[:7]) + ("…" if len(uncovered) > 7 else "")
        findings.append(Finding("MISSING_ACCOMMODATION", "info", f"No stay selected for the night(s) of {listed}."))
    if not any(i.category == "transport" for i in items):
        findings.append(Finding("MISSING_TRANSPORT", "info", "No transport option selected yet."))

    return findings


@dataclass(frozen=True, slots=True)
class BudgetLine:
    item_id: str
    title: str
    category: str
    amount_cents: int
    kind: str  # "confirmed" | "pending" | "estimate"
    note: str


@dataclass(frozen=True, slots=True)
class Budget:
    lines: tuple[BudgetLine, ...]
    confirmed_cents: int
    pending_cents: int
    estimated_cents: int
    total_cents: int
    budget_cents: int
    remaining_cents: int  # may be negative
    over_budget: bool


def compute_budget(trip: TripFacts, items: list[ItemFacts], now: datetime) -> Budget:
    """Itemized costs in three buckets that are never mixed up:

    - confirmed: the price the provider accepted for a confirmed booking (fixed; later provider
      price changes do not affect it);
    - pending: bookings requested but not yet resolved (including unknown outcomes), counted at the
      accepted price because they may still become real commitments;
    - estimate: selected options that are not booked, at their last quoted price.
    """
    lines: list[BudgetLine] = []
    for item in items:
        if item.booking_status == "confirmed" and item.booking_price_cents is not None:
            lines.append(
                BudgetLine(
                    item.id,
                    item.title,
                    item.category,
                    item.booking_price_cents,
                    "confirmed",
                    "Confirmed booking at the accepted price.",
                )
            )
        elif item.booking_status in _OPEN_BOOKING and item.booking_price_cents is not None:
            note = (
                "Booking outcome unknown; counted in case it was accepted."
                if item.booking_status in ("unknown", "needs_attention")
                else "Booking requested; not confirmed yet."
            )
            lines.append(BudgetLine(item.id, item.title, item.category, item.booking_price_cents, "pending", note))
        else:
            if not item.available:
                note = "Estimate from the last quote; the option was unavailable when last checked."
            elif item.valid_until <= now:
                note = "Estimate from an expired quote; the price may have changed."
            else:
                note = "Estimate from the current quote; not a guaranteed price."
            lines.append(BudgetLine(item.id, item.title, item.category, item.price_cents, "estimate", note))

    confirmed = sum(line.amount_cents for line in lines if line.kind == "confirmed")
    pending = sum(line.amount_cents for line in lines if line.kind == "pending")
    estimated = sum(line.amount_cents for line in lines if line.kind == "estimate")
    total = confirmed + pending + estimated
    remaining = trip.budget_cents - total
    return Budget(
        lines=tuple(lines),
        confirmed_cents=confirmed,
        pending_cents=pending,
        estimated_cents=estimated,
        total_cents=total,
        budget_cents=trip.budget_cents,
        remaining_cents=remaining,
        over_budget=remaining < 0,
    )
