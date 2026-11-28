/** Wording shared by the trip sections. Status is always carried by text, never by colour alone. */

import type { Booking, Category, Item, TripDocument } from "../api/client";

export const CATEGORY_LABEL: Record<Category, string> = {
  transport: "Transport",
  accommodation: "Accommodation",
  activity: "Activity",
};

export const PRICE_KIND_LABEL: Record<Item["price_kind"], string> = {
  estimate: "Estimate, not a booking",
  pending: "Booking requested, not confirmed yet",
  confirmed: "Confirmed booking price",
};

export const COST_KIND_LABEL: Record<Item["price_kind"], string> = {
  estimate: "Estimate",
  pending: "Pending booking",
  confirmed: "Confirmed",
};

export const OUTCOME_LABEL: Record<Booking["outcome"], string> = {
  pending: "Pending",
  confirmed: "Confirmed",
  failed: "Failed",
  unknown: "Outcome unknown",
};

export const OUTCOME_SYMBOL: Record<Booking["outcome"], string> = {
  pending: "…",
  confirmed: "✓",
  failed: "✕",
  unknown: "?",
};

export const OUTCOME_HELP: Record<Booking["outcome"], string> = {
  pending: "The request is saved and being processed. It is not booked yet.",
  confirmed: "The provider confirmed this booking.",
  failed: "This request did not produce a booking.",
  unknown: "The provider's answer was lost or unclear. It may or may not be booked; this is not a failure.",
};

export const DOCUMENT_STATUS_LABEL: Record<TripDocument["status"], string> = {
  queued: "Waiting",
  running: "In progress",
  ready: "Ready",
  failed: "Failed",
  missing: "File missing",
};

export const DOCUMENT_STATUS_HELP: Record<TripDocument["status"], string> = {
  queued: "Waiting to be generated. You can keep using the application.",
  running: "Being generated now.",
  ready: "Complete and available for download.",
  failed: "Generation failed. No file is offered.",
  missing: "The stored file is missing or does not match its record, so it is not offered for download.",
};

export const SEVERITY_LABEL = { problem: "Problems", warning: "Warnings", info: "Notes" } as const;
