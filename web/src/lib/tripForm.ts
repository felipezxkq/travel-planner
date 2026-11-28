/** Pure logic of the trip details form (create and edit): parsing, validation, and the PATCH body. */

import { moneyProblem, normalizeMoneyInput } from "./money";

/** Form state. Everything is the text the user typed; conversion happens on submit. */
export interface TripFormValues {
  name: string;
  destinations: string;
  starts_on: string;
  ends_on: string;
  travelers: string;
  budget: string;
}

export type TripFormField = keyof TripFormValues;
export const TRIP_FORM_FIELDS: TripFormField[] = ["name", "destinations", "starts_on", "ends_on", "travelers", "budget"];

export interface TripDetails {
  name: string;
  destinations: string[];
  starts_on: string;
  ends_on: string;
  travelers: number;
  budget: string;
}

export const emptyTripForm: TripFormValues = {
  name: "",
  destinations: "",
  starts_on: "",
  ends_on: "",
  travelers: "2",
  budget: "",
};

export function formValuesFromTrip(trip: TripDetails): TripFormValues {
  return {
    name: trip.name,
    destinations: trip.destinations.join(", "),
    starts_on: trip.starts_on,
    ends_on: trip.ends_on,
    travelers: String(trip.travelers),
    budget: trip.budget,
  };
}

/** "Lisbon, Porto ,," -> ["Lisbon", "Porto"] */
export function parseDestinations(text: string): string[] {
  return text
    .split(",")
    .map((part) => part.trim())
    .filter((part) => part !== "");
}

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

/** Problems per field, mirroring the backend's rules so most mistakes are caught before sending. */
export function validateTripForm(values: TripFormValues): Partial<Record<TripFormField, string>> {
  const problems: Partial<Record<TripFormField, string>> = {};
  const name = values.name.trim();
  if (name === "") {
    problems.name = "Give the trip a name.";
  } else if (name.length > 200) {
    problems.name = "Use at most 200 characters.";
  }
  const destinations = parseDestinations(values.destinations);
  if (destinations.length === 0) {
    problems.destinations = "Enter at least one destination. Separate several with commas.";
  } else if (destinations.length > 10) {
    problems.destinations = "Enter at most 10 destinations.";
  } else if (destinations.some((d) => d.length > 200)) {
    problems.destinations = "Each destination can have at most 200 characters.";
  }
  if (!ISO_DATE.test(values.starts_on)) {
    problems.starts_on = "Choose the start date.";
  }
  if (!ISO_DATE.test(values.ends_on)) {
    problems.ends_on = "Choose the end date.";
  } else if (ISO_DATE.test(values.starts_on) && values.ends_on < values.starts_on) {
    // ISO dates compare correctly as text.
    problems.ends_on = "The end date must not be before the start date.";
  }
  if (!/^[0-9]{1,2}$/.test(values.travelers.trim())) {
    problems.travelers = "Enter a whole number of travelers from 1 to 20.";
  } else {
    const travelers = Number(values.travelers.trim());
    if (travelers < 1 || travelers > 20) {
      problems.travelers = "Enter a whole number of travelers from 1 to 20.";
    }
  }
  const budget = moneyProblem(normalizeMoneyInput(values.budget));
  if (budget) {
    problems.budget = budget;
  }
  return problems;
}

/** Convert validated form values to the API shape. Call only when `validateTripForm` found nothing. */
export function toTripDetails(values: TripFormValues): TripDetails {
  return {
    name: values.name.trim(),
    destinations: parseDestinations(values.destinations),
    starts_on: values.starts_on,
    ends_on: values.ends_on,
    travelers: Number(values.travelers.trim()),
    budget: normalizeMoneyInput(values.budget),
  };
}

/**
 * Only the fields the user actually changed, compared with the version the form was opened on.
 * Sending just those lets the backend judge the edit against what this user saw, and an
 * untouched field can never overwrite someone else's newer value.
 */
export function changedDetails(base: TripDetails, next: TripDetails): Partial<TripDetails> {
  const patch: Partial<TripDetails> = {};
  if (next.name !== base.name) {
    patch.name = next.name;
  }
  if (next.destinations.length !== base.destinations.length || next.destinations.some((d, i) => d !== base.destinations[i])) {
    patch.destinations = next.destinations;
  }
  if (next.starts_on !== base.starts_on) {
    patch.starts_on = next.starts_on;
  }
  if (next.ends_on !== base.ends_on) {
    patch.ends_on = next.ends_on;
  }
  if (next.travelers !== base.travelers) {
    patch.travelers = next.travelers;
  }
  if (next.budget !== base.budget) {
    patch.budget = next.budget;
  }
  return patch;
}

/** Merge client-side problems with the server's per-field problems (422 `details.fields`). */
export function mergeProblems(
  client: Partial<Record<TripFormField, string>>,
  server: { field: string; problem: string }[],
): Partial<Record<TripFormField, string[]>> {
  const merged: Partial<Record<TripFormField, string[]>> = {};
  for (const field of TRIP_FORM_FIELDS) {
    const list: string[] = [];
    const own = client[field];
    if (own) {
      list.push(own);
    }
    for (const entry of server) {
      if ((entry.field === field || entry.field.startsWith(`${field}.`)) && !list.includes(entry.problem)) {
        list.push(entry.problem);
      }
    }
    if (list.length > 0) {
      merged[field] = list;
    }
  }
  return merged;
}
