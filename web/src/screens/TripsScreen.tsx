import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";

import { api, unwrap } from "../api/client";
import { keys, useTrips } from "../api/queries";
import { ErrorNotice } from "../components/ErrorNotice";
import { TripFormFields } from "../components/TripFormFields";
import { describeError } from "../lib/errors";
import { formatUsd } from "../lib/money";
import { navigate, tripHref } from "../lib/router";
import { formatDateRange } from "../lib/time";
import { TRIP_FORM_FIELDS, emptyTripForm, mergeProblems, toTripDetails, validateTripForm } from "../lib/tripForm";
import type { TripFormField, TripFormValues } from "../lib/tripForm";

export const ROLE_LABEL = { organizer: "Organizer", editor: "Editor", viewer: "Viewer" } as const;

export function TripsScreen() {
  const trips = useTrips();
  return (
    <>
      <h1>Your trips</h1>
      {trips.isPending && <p role="status">Loading your trips…</p>}
      {trips.isError && (
        <>
          <ErrorNotice error={trips.error} />
          <button type="button" onClick={() => void trips.refetch()}>
            Try again
          </button>
        </>
      )}
      {trips.data && trips.data.length === 0 && (
        <p>You are not a participant of any trip yet. Create one below, or ask an organizer to add you.</p>
      )}
      {trips.data && trips.data.length > 0 && (
        <table>
          <caption className="visually-hidden">Trips you take part in</caption>
          <thead>
            <tr>
              <th scope="col">Trip</th>
              <th scope="col">Destinations</th>
              <th scope="col">Dates</th>
              <th scope="col">Travelers</th>
              <th scope="col" className="num">
                Budget
              </th>
              <th scope="col">Your role</th>
            </tr>
          </thead>
          <tbody>
            {trips.data.map((trip) => (
              <tr key={trip.id}>
                <th scope="row">
                  <a href={tripHref(trip.id)}>{trip.name}</a>
                </th>
                <td>{trip.destinations.join(", ")}</td>
                <td>{formatDateRange(trip.starts_on, trip.ends_on)}</td>
                <td>{trip.travelers}</td>
                <td className="num">{formatUsd(trip.budget)}</td>
                <td>{ROLE_LABEL[trip.role]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <NewTripForm />
    </>
  );
}

function NewTripForm() {
  const queryClient = useQueryClient();
  const [values, setValues] = useState<TripFormValues>(emptyTripForm);
  const [submitted, setSubmitted] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const clientProblems = submitted ? validateTripForm(values) : {};
  const serverFields = error !== null ? describeError(error).fields : [];
  const problems: Partial<Record<TripFormField, string[]>> = mergeProblems(clientProblems, serverFields);

  async function onSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setSubmitted(true);
    setError(null);
    if (Object.keys(validateTripForm(values)).length > 0) {
      return; // nothing was sent; the problems are shown next to the fields
    }
    setSaving(true);
    try {
      const created = await unwrap(api.POST("/api/trips", { body: toTripDetails(values) }));
      await queryClient.invalidateQueries({ queryKey: keys.trips });
      navigate(tripHref(created.id));
    } catch (cause) {
      setError(cause);
    } finally {
      setSaving(false);
    }
  }

  const hasClientProblems = Object.keys(clientProblems).length > 0;
  return (
    <section aria-labelledby="new-trip-title" className="panel">
      <h2 id="new-trip-title">New trip</h2>
      <p className="muted">You become the organizer. All amounts are in US dollars.</p>
      <form onSubmit={(event) => void onSubmit(event)} noValidate>
        <TripFormFields idPrefix="new-trip" values={values} onChange={setValues} problems={problems} disabled={saving} />
        {hasClientProblems && (
          <p className="notice notice-error" role="alert">
            The trip was not created. Fix the highlighted fields and try again.
          </p>
        )}
        {error !== null && <ErrorNotice error={error} context="Creating the trip" shownFields={TRIP_FORM_FIELDS} />}
        <button type="submit" className="primary" disabled={saving}>
          {saving ? "Creating… not saved yet" : "Create trip"}
        </button>
      </form>
    </section>
  );
}
