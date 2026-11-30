import { useState } from "react";

import { api, unwrap } from "../api/client";
import type { Item, Quote, TripView } from "../api/client";
import { ActionStatus } from "../components/ActionStatus";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { formatUsd } from "../lib/money";
import { dayParts, formatInstant, formatLocalOffset } from "../lib/time";
import { BookingDialog } from "./BookingDialog";
import { CATEGORY_LABEL, PRICE_KIND_LABEL } from "./labels";
import { savedMessage, useTripAction } from "./useTripAction";

export function describeQuoteChanges(quote: Quote): string {
  if (!quote.changed || quote.changes.length === 0) {
    return "the terms are unchanged";
  }
  return quote.changes.map((change) => `${change.field}: ${change.before} → ${change.after}`).join("; ");
}

export function ItineraryPanel({ trip, canEdit }: { trip: TripView; canEdit: boolean }) {
  const action = useTripAction(trip.id);
  const [bookingItemId, setBookingItemId] = useState<string | null>(null);
  const [removingId, setRemovingId] = useState<string | null>(null);
  const items = [...trip.items].sort((a, b) => a.position - b.position);
  const bookingItem = items.find((item) => item.id === bookingItemId) ?? null;
  const removingItem = items.find((item) => item.id === removingId) ?? null;
  const path = { trip_id: trip.id };

  function move(index: number, delta: -1 | 1): void {
    const ids = items.map((item) => item.id);
    const target = index + delta;
    const moved = ids[index];
    const other = ids[target];
    if (moved === undefined || other === undefined) {
      return;
    }
    ids[index] = other;
    ids[target] = moved;
    void action.run(
      "Saving the new order",
      // base_seq is the version on screen: if the itinerary changed since, the server refuses.
      () =>
        unwrap(
          api.PUT("/api/trips/{trip_id}/items/order", {
            params: { path },
            body: { base_seq: trip.seq, item_ids: ids },
          }),
        ),
      (result) => savedMessage("itinerary order", result.seq),
    );
  }

  function remove(item: Item): void {
    setRemovingId(null);
    void action.run(
      `Removing “${item.title}”`,
      () =>
        unwrap(
          api.DELETE("/api/trips/{trip_id}/items/{item_id}", {
            params: { path: { ...path, item_id: item.id }, query: { base_seq: trip.seq } },
          }),
        ),
      (result) => savedMessage(`removed “${item.title}”`, result.seq),
    );
  }

  function refresh(item: Item): void {
    void action.run(
      `Asking the provider for the current price of “${item.title}”`,
      () =>
        unwrap(
          api.POST("/api/trips/{trip_id}/items/{item_id}/refresh", { params: { path: { ...path, item_id: item.id } } }),
        ),
      (quote) =>
        `Price refreshed for “${item.title}”: ${describeQuoteChanges(quote)}. Current estimate ${formatUsd(quote.item.price)}` +
        `${quote.item.available ? "" : ", not available"}. The trip is at version ${quote.seq}.`,
    );
  }

  return (
    <section id="itinerary" tabIndex={-1} aria-labelledby="itinerary-title" className="panel">
      <h2 id="itinerary-title">Itinerary</h2>
      <ActionStatus action={action} />
      {items.length === 0 ? (
        <p>The itinerary is empty. {canEdit ? "Search below and add options." : "An editor can add options."}</p>
      ) : (
        <ol className="cards">
          {items.map((item, index) => {
            const bookable = item.price_kind === "estimate";
            const when = dayParts(item.starts_at);
            return (
              <li key={item.id} className="card item">
                {when && (
                  <div className="item-date" aria-hidden="true">
                    <span>{when.month}</span>
                    <strong>{when.day}</strong>
                  </div>
                )}
                <div className="item-body">
                  <p className="eyebrow-accent">{CATEGORY_LABEL[item.category]}</p>
                  <div className="row row-spread">
                    <h3>
                      {index + 1}. {item.title}
                    </h3>
                    <p className="price">
                      {formatUsd(item.price)} <span className="muted">{item.currency}</span>{" "}
                      <span className={`tag tag-${item.price_kind}`}>{PRICE_KIND_LABEL[item.price_kind]}</span>
                    </p>
                  </div>
                  <p>{item.description}</p>
                  <dl className="facts">
                    <div>
                      <dt>Type</dt>
                      <dd>
                        {CATEGORY_LABEL[item.category]} · supplier {item.provider_id}
                      </dd>
                    </div>
                    <div>
                      <dt>Where</dt>
                      <dd>{item.origin ? `${item.origin} → ${item.destination}` : item.destination}</dd>
                    </div>
                    <div>
                      <dt>When (destination time)</dt>
                      <dd>
                        {formatLocalOffset(item.starts_at)} to {formatLocalOffset(item.ends_at)}
                      </dd>
                    </div>
                    <div>
                      <dt>Travelers</dt>
                      <dd>{item.travelers} (the price covers all of them)</dd>
                    </div>
                    <div>
                      <dt>Availability</dt>
                      <dd>{item.available ? "Available when last checked" : <strong>Not available</strong>}</dd>
                    </div>
                    {bookable && (
                      <div>
                        <dt>Quote valid until</dt>
                        <dd>
                          {formatInstant(item.valid_until)}{" "}
                          {item.price_expired && <strong className="tag tag-expired">Price expired: refresh it</strong>}
                        </dd>
                      </div>
                    )}
                    <div>
                      <dt>Terms last retrieved</dt>
                      <dd>{formatInstant(item.fetched_at)}</dd>
                    </div>
                    <div>
                      <dt>Restrictions</dt>
                      <dd>{item.restrictions.length > 0 ? item.restrictions.join("; ") : "None stated"}</dd>
                    </div>
                    {item.booking && (
                      <div>
                        <dt>Booking</dt>
                        <dd>
                          Status: <strong>{item.booking.status}</strong>, accepted price{" "}
                          {formatUsd(item.booking.accepted_price)}. See Bookings below.
                        </dd>
                      </div>
                    )}
                  </dl>
                  {canEdit && (
                    <div className="row">
                      <button
                        type="button"
                        onClick={() => move(index, -1)}
                        disabled={action.busy || index === 0}
                        aria-label={`Move “${item.title}” up`}
                      >
                        ↑ Move up
                      </button>
                      <button
                        type="button"
                        onClick={() => move(index, 1)}
                        disabled={action.busy || index === items.length - 1}
                        aria-label={`Move “${item.title}” down`}
                      >
                        ↓ Move down
                      </button>
                      {bookable && (
                        <>
                          <button type="button" onClick={() => refresh(item)} disabled={action.busy}>
                            Refresh price
                          </button>
                          <button
                            type="button"
                            className="primary"
                            onClick={() => setBookingItemId(item.id)}
                            disabled={action.busy}
                            aria-label={`Book “${item.title}”: review current terms first`}
                          >
                            {item.booking ? "Book again…" : "Book…"}
                          </button>
                        </>
                      )}
                      {bookable ? (
                        <button
                          type="button"
                          className="danger"
                          onClick={() => setRemovingId(item.id)}
                          disabled={action.busy}
                          aria-label={`Remove “${item.title}”`}
                        >
                          Remove
                        </button>
                      ) : (
                        // The server refuses to remove an option with a live or confirmed booking (cancellation
                        // is out of scope), so the control is not offered at all.
                        <small className="muted">Has a booking, so it cannot be removed.</small>
                      )}
                    </div>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
      )}
      {removingItem && canEdit && (
        <ConfirmDialog
          title={`Remove “${removingItem.title}”?`}
          confirmLabel="Remove from the itinerary"
          onConfirm={() => remove(removingItem)}
          onCancel={() => setRemovingId(null)}
        >
          <p>
            It leaves the itinerary and its estimate ({formatUsd(removingItem.price)}) leaves the budget. You can add it
            again from Search.
          </p>
        </ConfirmDialog>
      )}
      {bookingItem && canEdit && (
        <BookingDialog
          key={bookingItem.id}
          tripId={trip.id}
          item={bookingItem}
          onClose={() => setBookingItemId(null)}
        />
      )}
    </section>
  );
}
