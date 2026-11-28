import type { User } from "../api/client";
import { ErrorNotice } from "../components/ErrorNotice";
import { describeError } from "../lib/errors";
import { tripsHref } from "../lib/router";
import { formatInstant } from "../lib/time";
import { AssistantPanel } from "../trip/AssistantPanel";
import { BookingsPanel } from "../trip/BookingsPanel";
import { BudgetPanel } from "../trip/BudgetPanel";
import { DocumentsPanel } from "../trip/DocumentsPanel";
import { FindingsPanel } from "../trip/FindingsPanel";
import { ItineraryPanel } from "../trip/ItineraryPanel";
import { ParticipantsPanel } from "../trip/ParticipantsPanel";
import { RulesPanel } from "../trip/RulesPanel";
import { SearchPanel } from "../trip/SearchPanel";
import { TripHeader } from "../trip/TripHeader";
import { useTripSync } from "../trip/useTripSync";

const SECTIONS = [
  ["findings", "Things to check"],
  ["itinerary", "Itinerary"],
  ["search", "Search"],
  ["budget", "Budget"],
  ["bookings", "Bookings"],
  ["documents", "Documents"],
  ["participants", "Participants"],
  ["assistant", "Assistant"],
  ["rules", "How this is calculated"],
] as const;

function jumpTo(sectionId: string): void {
  // Section links scroll instead of changing the hash, which is reserved for routing.
  const element = document.getElementById(sectionId);
  element?.scrollIntoView({ block: "start" });
  element?.focus({ preventScroll: true });
}

export function TripScreen({ tripId, user }: { tripId: string; user: User }) {
  const state = useTripSync(tripId);
  const { trip } = state;

  if (state.accessLost) {
    const info = state.error ? describeError(state.error) : null;
    return (
      <section className="notice notice-error" role="alert">
        <h1>You no longer have access to this trip</h1>
        <p>
          Either you were removed from it, or it does not exist. Nothing more is loaded for it and live updates have
          stopped.
        </p>
        {info && (
          <p className="request-id">
            {info.message} · error code {info.code}
            {info.requestId ? ` · request id ${info.requestId}` : ""}
          </p>
        )}
        <div className="row">
          <a href={tripsHref}>Back to your trips</a>
          <button type="button" className="quiet" onClick={state.retryAccess}>
            Check again
          </button>
        </div>
      </section>
    );
  }

  if (!trip) {
    if (state.error) {
      return (
        <>
          <h1>Trip</h1>
          <ErrorNotice error={state.error} context="Loading the trip" />
          <div className="row">
            <button type="button" onClick={state.refresh}>
              Try again
            </button>
            <a href={tripsHref}>Back to your trips</a>
          </div>
        </>
      );
    }
    return <p role="status">Loading the trip…</p>;
  }

  const canEdit = trip.role !== "viewer";
  const canManage = trip.role === "organizer";

  return (
    <>
      <TripHeader
        trip={trip}
        canEdit={canEdit}
        sync={state.sync}
        lastFetchFailed={state.lastFetchFailed}
        isFetching={state.isFetching}
        onRefresh={state.refresh}
      />
      {state.lastFetchFailed && (
        <div className="notice notice-warning" role="status">
          <p className="notice-title">Could not refresh the trip</p>
          <p>
            You are looking at the version loaded at {formatInstant(trip.as_of)}. It may be out of date. The page keeps
            trying; saving is still checked against the latest version on the server.
          </p>
          <p className="request-id">{describeError(state.error).message}</p>
        </div>
      )}
      <nav aria-label="Trip sections" className="section-nav">
        {SECTIONS.map(([id, label]) => (
          <button key={id} type="button" className="link" onClick={() => jumpTo(id)}>
            {label}
          </button>
        ))}
      </nav>
      <FindingsPanel trip={trip} />
      <ItineraryPanel trip={trip} canEdit={canEdit} />
      <SearchPanel trip={trip} canEdit={canEdit} />
      <BudgetPanel trip={trip} />
      <BookingsPanel trip={trip} canEdit={canEdit} />
      <DocumentsPanel trip={trip} canEdit={canEdit} />
      <ParticipantsPanel trip={trip} canManage={canManage} currentUser={user} />
      <AssistantPanel trip={trip} />
      <RulesPanel trip={trip} />
    </>
  );
}
