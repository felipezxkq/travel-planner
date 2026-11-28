/** Pure logic of the search form and the presentation of the four search outcomes (US-03). */

import { moneyProblem, normalizeMoneyInput } from "./money";

export type SearchCategory = "transport" | "accommodation" | "activity";

export interface SearchFormValues {
  category: SearchCategory;
  destination: string;
  origin: string;
  starts_on: string;
  ends_on: string;
  travelers: string;
  max_price: string;
  text: string;
  /** Ask the provider again instead of reusing a recent (cached) result. */
  fresh: boolean;
}

export type SearchFormField = Exclude<keyof SearchFormValues, "fresh">;
export const SEARCH_FORM_FIELDS: SearchFormField[] = [
  "category",
  "destination",
  "origin",
  "starts_on",
  "ends_on",
  "travelers",
  "max_price",
  "text",
];

export interface SearchBody {
  category: SearchCategory;
  destination: string;
  origin?: string;
  starts_on?: string;
  ends_on?: string;
  travelers?: number;
  max_price?: string;
  text?: string;
  fresh: boolean;
}

export function validateSearchForm(values: SearchFormValues): Partial<Record<SearchFormField, string>> {
  const problems: Partial<Record<SearchFormField, string>> = {};
  if (values.destination.trim() === "") {
    problems.destination = "Enter a destination.";
  }
  if (values.category === "transport" && values.origin.trim() === "") {
    problems.origin = "Transport searches need an origin (where you travel from).";
  }
  if (values.starts_on && values.ends_on && values.ends_on < values.starts_on) {
    problems.ends_on = "The end date must not be before the start date.";
  }
  const travelers = values.travelers.trim();
  if (travelers !== "" && (!/^[0-9]{1,2}$/.test(travelers) || Number(travelers) < 1 || Number(travelers) > 20)) {
    problems.travelers = "Enter a whole number from 1 to 20, or leave it empty to use the trip's travelers.";
  }
  if (values.max_price.trim() !== "") {
    const problem = moneyProblem(normalizeMoneyInput(values.max_price));
    if (problem) {
      problems.max_price = problem;
    }
  }
  if (values.text.length > 200) {
    problems.text = "Use at most 200 characters.";
  }
  return problems;
}

/** Request body: optional fields left empty are omitted, so the backend applies the trip's defaults. */
export function toSearchBody(values: SearchFormValues): SearchBody {
  const body: SearchBody = { category: values.category, destination: values.destination.trim(), fresh: values.fresh };
  if (values.origin.trim() !== "") {
    body.origin = values.origin.trim();
  }
  if (values.starts_on) {
    body.starts_on = values.starts_on;
  }
  if (values.ends_on) {
    body.ends_on = values.ends_on;
  }
  if (values.travelers.trim() !== "") {
    body.travelers = Number(values.travelers.trim());
  }
  if (values.max_price.trim() !== "") {
    body.max_price = normalizeMoneyInput(values.max_price);
  }
  if (values.text.trim() !== "") {
    body.text = values.text.trim();
  }
  return body;
}

export type SearchStatus = "complete" | "partial" | "empty" | "failed";

export interface SearchStatusView {
  label: string;
  symbol: string;
  /** What the status means for the list below it. */
  meaning: string;
  tone: "ok" | "warning" | "neutral" | "error";
}

/** The four outcomes are told apart by label, symbol and wording, not by colour alone. */
export const SEARCH_STATUS: Record<SearchStatus, SearchStatusView> = {
  complete: {
    label: "Complete results",
    symbol: "✓",
    meaning: "Every supplier answered. The list below is everything that matched.",
    tone: "ok",
  },
  partial: {
    label: "Partial results",
    symbol: "!",
    meaning: "Some suppliers did not answer. The options below are real, but others may be missing.",
    tone: "warning",
  },
  empty: {
    label: "No results",
    symbol: "0",
    meaning: "The search worked, and nothing matched. This is an answer, not an error.",
    tone: "neutral",
  },
  failed: {
    label: "Search failed",
    symbol: "✕",
    meaning: "No supplier could be searched, so nothing is known about what is on offer. Try again.",
    tone: "error",
  },
};
