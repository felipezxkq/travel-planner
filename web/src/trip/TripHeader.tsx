import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";

import { api, unwrap } from "../api/client";
import type { TripView } from "../api/client";
import { keys } from "../api/queries";
import { ActionStatus } from "../components/ActionStatus";
import { TripFormFields } from "../components/TripFormFields";
import { describeError } from "../lib/errors";
import { absMoney, formatUsd, maxMoney, moneyShare } from "../lib/money";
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
    <header className="hero">
      <div className="container">
        <div className="hero-grid">
          <div className="hero-main">
            <p className="eyebrow">
              {trip.destinations.join(" · ")} · {formatDateRange(trip.starts_on, trip.ends_on)} · {trip.travelers}{" "}
              {trip.travelers === 1 ? "traveler" : "travelers"}
            </p>
            <h1>{trip.name}</h1>
            <p className="hero-chips">
              <span className={live ? "live live-live" : "live live-reconnecting"} role="status">
                <span aria-hidden="true">{live ? "●" : "○"}</span> {connectionLabel(sync, lastFetchFailed)}
              </span>
              <span className="chip chip-on-ink">Your role: {ROLE_LABEL[trip.role]}</span>
              <span className="hero-meta">
                Version {trip.seq} · as of {formatInstant(trip.as_of)}
              </span>
            </p>
            <p className="hero-help">{ROLE_HELP[trip.role]}</p>
            {!live && (
              <p className="hero-help">
                Live updates are not connected right now. The trip is still re-read every 25 seconds and when you return
                to this window, so what you see stays correct, only less immediate.
              </p>
            )}
            <div className="hero-chips">
              {canEdit && !editing && (
                <button
                  type="button"
                  className="on-ink-solid"
                  onClick={() => {
                    action.clear();
                    setFormEpoch((epoch) => epoch + 1);
                    setEditing(true);
                  }}
                >
                  Edit details
                </button>
              )}
              <button type="button" className="on-ink" onClick={onRefresh} disabled={isFetching}>
                {isFetching ? "Refreshing…" : "Refresh now"}
              </button>
            </div>
          </div>
          <BudgetMeter trip={trip} />
        </div>
        {canEdit && editing && (
          <div className="hero-extra">
            <DetailsForm
              key={formEpoch}
              trip={trip}
              action={action}
              onClose={() => setEditing(false)}
              onStartOver={() => void startOverFromLatest()}
            />
          </div>
        )}
        {!editing && <ActionStatus action={action} />}
      </div>
    </header>
  );
}

/**
 * The budget at a glance. Every figure is the backend's string; only the widths of the bar are
 * computed here, as proportions of the larger of budget and total.
 */
function BudgetMeter({ trip }: { trip: TripView }) {
  const costs = trip.costs;
  const whole = maxMoney(costs.budget, costs.total);
  const parts = [
    ["confirmed", "Confirmed", costs.confirmed],
    ["pending", "Pending", costs.pending],
    ["estimated", "Estimates", costs.estimated],
  ] as const;
  return (
    <section className={costs.over_budget ? "meter meter-over" : "meter"} aria-label="Budget at a glance">
      <div className="meter-head">
        <span className="meter-label">{costs.over_budget ? "Over budget by" : "Remaining"}</span>
        <span>of {formatUsd(costs.budget)} budget</span>
      </div>
      <p className="meter-figure">{formatUsd(costs.over_budget ? absMoney(costs.remaining) : costs.remaining)}</p>
      <div className="meter-bar" aria-hidden="true">
        {parts.map(([key, , amount]) => (
          <span key={key} className={`meter-${key}`} style={{ width: `${moneyShare(amount, whole)}%` }} />
        ))}
      </div>
      <ul className="meter-legend">
        {parts.map(([key, label, amount]) => (
          <li key={key}>
            <i className={`meter-${key}`} aria-hidden="true" />
            {label} {formatUsd(amount)}
          </li>
        ))}
      </ul>
    </section>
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
      <TripFormFields
        idPrefix="edit-trip"
        values={values}
        onChange={setValues}
        problems={problems}
        disabled={action.busy}
      />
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
