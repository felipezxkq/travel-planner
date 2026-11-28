import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, unwrap } from "../api/client";
import type { Booking, TripView } from "../api/client";
import { keys } from "../api/queries";
import { ActionStatus } from "../components/ActionStatus";
import { ErrorNotice } from "../components/ErrorNotice";
import { formatUsd } from "../lib/money";
import { formatInstant } from "../lib/time";
import { OUTCOME_HELP, OUTCOME_LABEL, OUTCOME_SYMBOL } from "./labels";
import { useTripAction } from "./useTripAction";

/**
 * US-08: every booking keeps its own outcome and explanation. "Failed" (the request produced no
 * booking) and "Outcome unknown" (the answer was lost, it may be booked) are different states
 * with different wording and next steps, and they are never merged.
 */
export function BookingsPanel({ trip, canEdit }: { trip: TripView; canEdit: boolean }) {
  const action = useTripAction(trip.id);
  const counts = { pending: 0, confirmed: 0, failed: 0, unknown: 0 };
  for (const booking of trip.bookings) {
    counts[booking.outcome] += 1;
  }

  function checkNow(booking: Booking): void {
    void action.run(
      `Asking for a check of “${booking.item_title}” with the provider`,
      () => unwrap(api.POST("/api/bookings/{booking_id}/reconcile", { params: { path: { booking_id: booking.id } } })),
      (detail) =>
        `Check requested for “${detail.item_title}”. Current state: ${OUTCOME_LABEL[detail.outcome]}. ` +
        "The result appears here when the provider answers.",
    );
  }

  return (
    <section id="bookings" tabIndex={-1} aria-labelledby="bookings-title" className="panel">
      <h2 id="bookings-title">Bookings</h2>
      {trip.bookings.length === 0 ? (
        <p>No booking has been requested. Bookings are simulated; no payment is taken.</p>
      ) : (
        <p>
          {counts.confirmed} confirmed · {counts.pending} pending · {counts.unknown} with unknown outcome · {counts.failed}{" "}
          failed. Each booking is independent: one failing does not undo another.
        </p>
      )}
      <ActionStatus action={action} />
      <ul className="cards">
        {trip.bookings.map((booking) => (
          <BookingCard
            key={booking.id}
            booking={booking}
            canEdit={canEdit}
            busy={action.busy}
            onCheck={() => checkNow(booking)}
          />
        ))}
      </ul>
    </section>
  );
}

interface CardProps {
  booking: Booking;
  canEdit: boolean;
  busy: boolean;
  onCheck: () => void;
}

function BookingCard({ booking, canEdit, busy, onCheck }: CardProps) {
  const [showHistory, setShowHistory] = useState(false);
  const unresolved = booking.outcome === "pending" || booking.outcome === "unknown";
  const historyId = `booking-history-${booking.id}`;
  return (
    <li className={`card booking booking-${booking.outcome}`}>
      <div className="row row-spread">
        <h3>{booking.item_title}</h3>
        <p className={`outcome outcome-${booking.outcome}`}>
          <span aria-hidden="true">{OUTCOME_SYMBOL[booking.outcome]} </span>
          {OUTCOME_LABEL[booking.outcome]}
        </p>
      </div>
      <p className="muted">{OUTCOME_HELP[booking.outcome]}</p>
      <p>
        <strong>{booking.headline}</strong>
      </p>
      <p>{booking.explanation}</p>
      {booking.next_steps.length > 0 && (
        <>
          <p>Next steps:</p>
          <ul>
            {booking.next_steps.map((step, index) => (
              <li key={index}>{step}</li>
            ))}
          </ul>
        </>
      )}
      <dl className="facts">
        <div>
          <dt>Accepted price</dt>
          <dd>
            {formatUsd(booking.accepted_price)} <span className="muted">{booking.currency}</span>. The price accepted
            when the booking was requested; it stays the same when provider prices change later.
          </dd>
        </div>
        <div>
          <dt>Accepted quote</dt>
          <dd>
            Revision <span className="code">{booking.accepted_revision}</span>, valid until{" "}
            {formatInstant(booking.accepted_valid_until)}
          </dd>
        </div>
        <div>
          <dt>Our reference</dt>
          <dd className="code">{booking.client_reference}</dd>
        </div>
        <div>
          <dt>Provider booking id</dt>
          <dd className="code">{booking.provider_booking_id ?? "None received"}</dd>
        </div>
        <div>
          <dt>Requested</dt>
          <dd>
            {formatInstant(booking.created_at)} by {booking.requested_by.display_name}
          </dd>
        </div>
        <div>
          <dt>Last update</dt>
          <dd>
            {formatInstant(booking.updated_at)}
            {booking.resolved_at ? `, resolved ${formatInstant(booking.resolved_at)}` : ", not resolved yet"}
          </dd>
        </div>
        <div>
          <dt>Detail</dt>
          <dd>
            Internal status <span className="code">{booking.status}</span>, {booking.attempts} attempt
            {booking.attempts === 1 ? "" : "s"}
            {booking.status_code ? (
              <>
                , provider code <span className="code">{booking.status_code}</span>
              </>
            ) : null}
            {booking.status_message ? `: ${booking.status_message}` : ""}
          </dd>
        </div>
      </dl>
      <div className="row">
        {unresolved && canEdit && (
          <button type="button" onClick={onCheck} disabled={busy} aria-label={`Check “${booking.item_title}” with the provider now`}>
            Check now
          </button>
        )}
        <button
          type="button"
          className="quiet"
          aria-expanded={showHistory}
          aria-controls={historyId}
          onClick={() => setShowHistory((open) => !open)}
        >
          {showHistory ? "Hide history" : "History"}
        </button>
      </div>
      <div id={historyId}>{showHistory && <BookingHistory booking={booking} />}</div>
    </li>
  );
}

function BookingHistory({ booking }: { booking: Booking }) {
  // Keyed by `updated_at`: when the booking changes, its history is read again.
  const history = useQuery({
    queryKey: keys.booking(booking.id, booking.updated_at),
    queryFn: () => unwrap(api.GET("/api/bookings/{booking_id}", { params: { path: { booking_id: booking.id } } })),
  });
  if (history.isPending) {
    return <p role="status">Loading history…</p>;
  }
  if (history.isError) {
    return (
      <>
        <ErrorNotice error={history.error} context="Loading the booking history" />
        <button type="button" onClick={() => void history.refetch()}>
          Try again
        </button>
      </>
    );
  }
  if (history.data.events.length === 0) {
    return <p>No events recorded yet.</p>;
  }
  return (
    <div className="table-scroll">
      <table>
        <caption>History of this booking</caption>
        <thead>
          <tr>
            <th scope="col">Time</th>
            <th scope="col">Event</th>
            <th scope="col">Status change</th>
            <th scope="col">Attempt</th>
            <th scope="col">HTTP status</th>
            <th scope="col">Provider request id</th>
            <th scope="col">Detail</th>
          </tr>
        </thead>
        <tbody>
          {history.data.events.map((event, index) => (
            <tr key={index}>
              <td>{formatInstant(event.at)}</td>
              <td className="code">{event.kind}</td>
              <td>
                {event.from_status || event.to_status ? `${event.from_status ?? "–"} → ${event.to_status ?? "–"}` : "–"}
              </td>
              <td>{event.attempt ?? "–"}</td>
              <td>{event.http_status ?? "–"}</td>
              <td className="code">{event.provider_request_id ?? "–"}</td>
              <td>
                {event.detail ?? "–"}
                {event.correlation_id ? <span className="request-id"> correlation {event.correlation_id}</span> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
