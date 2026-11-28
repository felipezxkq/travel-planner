import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, send, unwrap } from "../api/client";
import type { Booking, Item, Quote } from "../api/client";
import { keys } from "../api/queries";
import { ErrorNotice } from "../components/ErrorNotice";
import { describeError } from "../lib/errors";
import { formatUsd } from "../lib/money";
import { newRequestKey } from "../lib/requestKey";
import { formatInstant, formatLocalOffset } from "../lib/time";

type Phase =
  | { name: "checking" }
  | { name: "check_failed"; error: unknown }
  | { name: "review"; quote: Quote }
  | { name: "submitting"; quote: Quote }
  | { name: "refused"; quote: Quote; error: unknown }
  | { name: "requested"; booking: Booking; repeated: boolean };

interface Props {
  tripId: string;
  item: Item;
  onClose: () => void;
}

/**
 * US-07: booking is an explicit, two-step action. Opening the dialog re-reads the current terms
 * from the provider (review). Only the confirm button, which states the price, sends the booking
 * request, together with the exact revision and price that were on screen. If the server holds
 * different terms by then it refuses, and the user reviews again.
 */
export function BookingDialog({ tripId, item, onClose }: Props) {
  const queryClient = useQueryClient();
  const dialogRef = useRef<HTMLDialogElement>(null);
  // One key per opening of the dialog: sending twice (double click, or again after a lost
  // response) returns the same booking instead of creating a second one.
  const [requestKey] = useState(newRequestKey);
  const [phase, setPhase] = useState<Phase>({ name: "checking" });
  const sending = useRef(false);
  const itemId = item.id;

  const refreshTrip = useCallback(
    () => queryClient.invalidateQueries({ queryKey: keys.trip(tripId) }),
    [queryClient, tripId],
  );

  const review = useCallback(async () => {
    setPhase({ name: "checking" });
    try {
      const quote = await unwrap(
        api.POST("/api/trips/{trip_id}/items/{item_id}/refresh", {
          params: { path: { trip_id: tripId, item_id: itemId } },
        }),
      );
      setPhase({ name: "review", quote });
    } catch (error) {
      setPhase({ name: "check_failed", error });
    }
    void refreshTrip(); // the refresh may have updated the itinerary's stored terms
  }, [tripId, itemId, refreshTrip]);

  // Runs once per opening, also under React StrictMode's repeated effects in development:
  // the review asks the provider, so it must not be sent twice.
  const started = useRef(false);
  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) {
      dialog.showModal();
    }
    if (!started.current) {
      started.current = true;
      void review();
    }
  }, [review]);

  async function confirm(quote: Quote): Promise<void> {
    if (sending.current) {
      return;
    }
    sending.current = true;
    setPhase({ name: "submitting", quote });
    try {
      const { data, status } = await send(
        api.POST("/api/trips/{trip_id}/bookings", {
          params: { path: { trip_id: tripId } },
          body: {
            item_id: itemId,
            expected_revision: quote.item.revision,
            expected_price: quote.item.price,
            request_key: requestKey,
          },
        }),
      );
      setPhase({ name: "requested", booking: data, repeated: status === 200 });
    } catch (error) {
      setPhase({ name: "refused", quote, error });
    } finally {
      sending.current = false;
      void refreshTrip();
    }
  }

  const quote = phase.name === "review" || phase.name === "submitting" || phase.name === "refused" ? phase.quote : null;
  const refusedByNetwork = phase.name === "refused" && describeError(phase.error).kind === "network";

  return (
    <dialog ref={dialogRef} className="dialog" aria-labelledby="booking-dialog-title" onClose={onClose}>
      <h2 id="booking-dialog-title">Book “{item.title}”</h2>

      {phase.name === "checking" && (
        <p role="status">Checking the current price and availability with the provider… Nothing is booked yet.</p>
      )}

      {phase.name === "check_failed" && (
        <>
          <ErrorNotice error={phase.error} context="Checking current terms" />
          <p>Nothing was booked. The current terms could not be checked, so booking is not possible right now.</p>
        </>
      )}

      {quote && (
        <>
          <p className="muted">Current terms, checked with the provider at {formatInstant(quote.checked_at)}.</p>
          {quote.changed && (
            <div className="notice notice-warning" role="alert">
              <p className="notice-title">The terms changed since the itinerary was last updated</p>
              <ul>
                {quote.changes.map((change, index) => (
                  <li key={`${change.field}-${index}`}>
                    <strong>{change.field}</strong>: <del>{change.before}</del> → <strong>{change.after}</strong>
                  </li>
                ))}
              </ul>
              <p>Confirming below means you accept the new terms.</p>
            </div>
          )}
          <dl className="facts facts-stacked">
            <div>
              <dt>Price</dt>
              <dd>
                <strong>{formatUsd(quote.item.price)}</strong> ({quote.item.price} {quote.item.currency}) for{" "}
                {quote.item.travelers} traveler{quote.item.travelers === 1 ? "" : "s"}, whole option
              </dd>
            </div>
            <div>
              <dt>Availability</dt>
              <dd>{quote.item.available ? "Available" : <strong>Not available</strong>}</dd>
            </div>
            <div>
              <dt>Quote valid until</dt>
              <dd>
                {formatInstant(quote.item.valid_until)} {quote.item.price_expired && <strong>(expired)</strong>}
              </dd>
            </div>
            <div>
              <dt>When (destination time)</dt>
              <dd>
                {formatLocalOffset(quote.item.starts_at)} to {formatLocalOffset(quote.item.ends_at)}
              </dd>
            </div>
            <div>
              <dt>Restrictions</dt>
              <dd>{quote.item.restrictions.length > 0 ? quote.item.restrictions.join("; ") : "None stated"}</dd>
            </div>
          </dl>
          {!quote.bookable && (
            <div className="notice notice-error" role="alert">
              <p className="notice-title">This option cannot be booked right now</p>
              <p>{quote.reason ?? "The provider does not offer it for booking at the moment."}</p>
            </div>
          )}
        </>
      )}

      {phase.name === "refused" && (
        <>
          <ErrorNotice error={phase.error} context="Booking request" />
          <p>
            {refusedByNetwork
              ? "It is not known whether the request arrived. Sending it again is safe: the same request cannot create a second booking."
              : "No booking was requested. Review the current terms again before confirming."}
          </p>
        </>
      )}

      {phase.name === "requested" && (
        <div className="notice notice-info" role="status">
          <p className="notice-title">
            {phase.repeated ? "This booking request was already recorded" : "Booking request saved and queued"}
          </p>
          <p>
            <strong>It is not booked yet.</strong> The request was saved with the accepted price{" "}
            {formatUsd(phase.booking.accepted_price)} and will be sent to the provider. The outcome (confirmed, failed
            or unknown) appears under Bookings.
          </p>
          <p>
            {phase.booking.headline} {phase.booking.explanation}
          </p>
          <p className="request-id">Reference {phase.booking.client_reference}</p>
        </div>
      )}

      <div className="row">
        {(phase.name === "review" || phase.name === "submitting") && quote && (
          <button
            type="button"
            className="primary"
            onClick={() => void confirm(quote)}
            disabled={phase.name === "submitting" || !quote.bookable}
          >
            {phase.name === "submitting" ? "Sending the booking request…" : `Confirm booking at ${formatUsd(quote.item.price)}`}
          </button>
        )}
        {refusedByNetwork && quote && (
          <button type="button" className="primary" onClick={() => void confirm(quote)}>
            Send the same request again ({formatUsd(quote.item.price)})
          </button>
        )}
        {(phase.name === "review" || phase.name === "refused" || phase.name === "check_failed") && (
          <button type="button" onClick={() => void review()}>
            {phase.name === "review" ? "Check again" : "Review current terms again"}
          </button>
        )}
        <button type="button" className="quiet" onClick={() => dialogRef.current?.close()}>
          {phase.name === "requested" ? "Close" : "Cancel"}
        </button>
      </div>
    </dialog>
  );
}
