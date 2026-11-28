import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";

import { api, unwrap } from "../api/client";
import type { TripView } from "../api/client";
import { keys } from "../api/queries";
import { ActionStatus } from "../components/ActionStatus";
import { TripFormFields } from "../components/TripFormFields";
import { describeError } from "../lib/errors";
import { formatUsd } from "../lib/money";
import { formatDateRange, formatInstant } from "../lib/time";
import {
  TRIP_FORM_FIELDS,
  changedDetails,
  formValuesFromTrip,
  mergeProblems,
  toTripDetails,
  validateTripForm,
} from "../lib/tripForm";
import type { TripFormValues } from "../lib/tripForm";
import { connectionLabel, isLive } from "../lib/tripSync";
import type { SyncState } from "../lib/tripSync";
import { ROLE_LABEL } from "../screens/TripsScreen";
import { savedMessage, useTripAction } from "./useTripAction";
import type { TripAction } from "./useTripAction";

const ROLE_HELP = {
  organizer: "You can edit the trip, book, generate documents and manage participants.",
  editor: "You can edit the trip, request bookings and generate documents.",
  viewer: "You can see everything and download documents, but not change anything.",
} as const;

interface Props {
  trip: TripView;
  canEdit: boolean;
  sync: SyncState;
  lastFetchFailed: boolean;
  isFetching: boolean;
  onRefresh: () => void;
}

export function TripHeader({ trip, canEdit, sync, lastFetchFailed, isFetching, onRefresh }: Props) {
  const live = isLive(sync, lastFetchFailed);
  const queryClient = useQueryClient();
  const action = useTripAction(trip.id);
  const [editing, setEditing] = useState(false);
  // Remounting the form (new key) re-reads the latest trip as its baseline.
  const [formEpoch, setFormEpoch] = useState(0);

  async function startOverFromLatest(): Promise<void> {
    await queryClient.refetchQueries({ queryKey: keys.trip(trip.id) });
    action.clear();
    setFormEpoch((epoch) => epoch + 1);
  }

  return (
    <header className="trip-header">
      <div className="row row-spread">
        <h1>{trip.name}</h1>
        <p className="row">
          <span className={live ? "live live-live" : "live live-reconnecting"} role="status">
            <span aria-hidden="true">{live ? "●" : "○"}</span> {connectionLabel(sync, lastFetchFailed)}
          </span>
          <button type="button" className="quiet" onClick={onRefresh} disabled={isFetching}>
            {isFetching ? "Refreshing…" : "Refresh now"}
          </button>
        </p>
      </div>
      <dl className="facts">
        <div>
          <dt>Destinations</dt>
          <dd>{trip.destinations.join(", ")}</dd>
        </div>
        <div>
          <dt>Dates</dt>
          <dd>{formatDateRange(trip.starts_on, trip.ends_on)}</dd>
        </div>
        <div>
          <dt>Travelers</dt>
          <dd>{trip.travelers}</dd>
        </div>
        <div>
          <dt>Budget</dt>
          <dd>
            {formatUsd(trip.budget)} <span className="muted">{trip.currency}</span>
          </dd>
        </div>
        <div>
          <dt>Your role</dt>
          <dd>
            <strong>{ROLE_LABEL[trip.role]}</strong> <span className="muted">{ROLE_HELP[trip.role]}</span>
          </dd>
        </div>
        <div>
          <dt>Version</dt>
          <dd>
            {trip.seq} <span className="muted">as of {formatInstant(trip.as_of)}</span>
          </dd>
        </div>
      </dl>
      {!live && (
        <p className="muted">
          Live updates are not connected right now. The trip is still re-read every 25 seconds and when you return to
          this window, so what you see stays correct, only less immediate.
        </p>
      )}
      {canEdit && !editing && (
        <button
          type="button"
          onClick={() => {
            action.clear();
            setFormEpoch((epoch) => epoch + 1);
            setEditing(true);
          }}
        >
          Edit details
        </button>
      )}
      {canEdit && editing && (
        <DetailsForm
          key={formEpoch}
          trip={trip}
          action={action}
          onClose={() => setEditing(false)}
          onStartOver={() => void startOverFromLatest()}
        />
      )}
      {!editing && <ActionStatus action={action} />}
    </header>
  );
}

interface DetailsFormProps {
  trip: TripView;
  action: TripAction;
  onClose: () => void;
  onStartOver: () => void;
}

function DetailsForm({ trip, action, onClose, onStartOver }: DetailsFormProps) {
  const queryClient = useQueryClient();
  // The version this form was opened on (the newest one loaded at that moment). Edits are judged
  // against it, not against whatever arrives in the background while the user is typing.
  const [opened] = useState<TripView>(() => queryClient.getQueryData<TripView>(keys.trip(trip.id)) ?? trip);
  const [base] = useState(() => ({ seq: opened.seq, details: toTripDetails(formValuesFromTrip(opened)) }));
  const [values, setValues] = useState<TripFormValues>(() => formValuesFromTrip(opened));
  const [submitted, setSubmitted] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const clientProblems = submitted ? validateTripForm(values) : {};
  const serverFields = action.feedback.state === "error" ? describeError(action.feedback.error).fields : [];
  const problems = mergeProblems(clientProblems, serverFields);
  const stale = trip.seq !== base.seq;

  async function onSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setSubmitted(true);
    setNote(null);
    if (Object.keys(validateTripForm(values)).length > 0) {
      return;
    }
    const patch = changedDetails(base.details, toTripDetails(values));
    if (Object.keys(patch).length === 0) {
      setNote("Nothing to save: no field differs from the version you opened.");
      return;
    }
    const saved = await action.run(
      "Saving trip details",
      () =>
        unwrap(
          api.PATCH("/api/trips/{trip_id}", {
            params: { path: { trip_id: trip.id } },
            body: { base_seq: base.seq, ...patch },
          }),
        ),
      (result) => savedMessage("trip details", result.seq),
    );
    if (saved) {
      onClose();
    }
  }

  return (
    <form className="panel" onSubmit={(event) => void onSubmit(event)} noValidate aria-label="Edit trip details">
      <h2>Edit details</h2>
      {stale && (
        <div className="notice notice-warning" role="status">
          <p>
            The trip changed while this form was open (you opened version {base.seq}; it is now version {trip.seq}).
            Saving is checked against version {base.seq}: if someone changed the details, your save is refused and
            nothing is overwritten.
          </p>
          <button type="button" onClick={onStartOver}>
            Start over from the latest version
          </button>
        </div>
      )}
      <TripFormFields idPrefix="edit-trip" values={values} onChange={setValues} problems={problems} disabled={action.busy} />
      {Object.keys(clientProblems).length > 0 && (
        <p className="notice notice-error" role="alert">
          Nothing was saved. Fix the highlighted fields and try again.
        </p>
      )}
      {note && (
        <p className="status" role="status">
          {note}
        </p>
      )}
      {action.feedback.state === "error" && (
        <p className="muted">
          Your entries are still in the form above. “Load the latest version” resets the form to the saved trip so you
          can apply them again.
        </p>
      )}
      <ActionStatusForForm action={action} onStartOver={onStartOver} />
      <div className="row">
        <button type="submit" className="primary" disabled={action.busy}>
          {action.busy ? "Saving…" : "Save details"}
        </button>
        <button type="button" className="quiet" onClick={onClose} disabled={action.busy}>
          Cancel
        </button>
      </div>
    </form>
  );
}

/** Same as ActionStatus, but "reload" also resets the form's baseline to the latest version. */
function ActionStatusForForm({ action, onStartOver }: { action: TripAction; onStartOver: () => void }) {
  return <ActionStatus action={{ ...action, reload: onStartOver }} shownFields={TRIP_FORM_FIELDS} />;
}
