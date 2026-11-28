/**
 * Typed client for the core API. Paths, bodies and responses come from `schema.d.ts`, which is
 * generated from `services/core/openapi.json` (`npm run gen:api`), so a contract change that
 * the UI does not follow fails the type check.
 *
 * The SPA and the API share one origin, so the session cookie (HttpOnly) is sent with
 * `credentials: "same-origin"` and the page never sees a credential.
 */

import createClient from "openapi-fetch";

import { ApiError, NetworkError, apiErrorFrom } from "../lib/errors";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type User = Schemas["UserOut"];
export type Role = Schemas["MemberOut"]["role"];
export type Member = Schemas["MemberOut"];
export type TripSummary = Schemas["TripSummary"];
export type TripView = Schemas["TripView"];
export type TripCreate = Schemas["TripCreate"];
export type TripUpdate = Schemas["TripUpdate"];
export type Item = Schemas["ItemOut"];
export type Finding = Schemas["FindingOut"];
export type Budget = Schemas["BudgetOut"];
export type BudgetLine = Schemas["BudgetLineOut"];
export type Booking = Schemas["BookingOut"];
export type BookingDetail = Schemas["BookingDetail"];
export type BookingEvent = Schemas["BookingEventOut"];
export type BookingRequest = Schemas["BookingIn"];
export type TripDocument = Schemas["DocumentOut"];
export type SearchRequest = Schemas["SearchIn"];
export type SearchResult = Schemas["SearchOut"];
export type Offer = Schemas["OfferOut"];
export type Quote = Schemas["QuoteOut"];
export type Saved = Schemas["Saved"];
export type Category = Schemas["SearchIn"]["category"];

export const api = createClient<paths>({ baseUrl: "", credentials: "same-origin" });

type UnauthorizedHandler = () => void;
let onUnauthorized: UnauthorizedHandler | null = null;

/**
 * Called whenever the core API answers 401: the session ended, so the application shows the
 * sign-in screen. Registered once at start-up (see `createQueryClient`).
 */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  onUnauthorized = handler;
}

interface FetchResult<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

/**
 * Await a client call and return its data together with the HTTP status (some endpoints
 * answer 202 for "created" and 200 for "already existed"). Any non-2xx response is thrown as
 * an `ApiError` carrying the backend envelope; a request without a response is a `NetworkError`.
 * Nothing here retries: whether to try again is always the user's decision.
 */
export async function send<T>(call: Promise<FetchResult<T>>): Promise<{ data: T; status: number }> {
  let result: FetchResult<T>;
  try {
    result = await call;
  } catch (cause) {
    if (cause instanceof ApiError) {
      throw cause;
    }
    if (cause instanceof DOMException && cause.name === "AbortError") {
      throw cause;
    }
    throw new NetworkError(
      "The server could not be reached. If you were saving something, it may or may not have been saved: " +
        "check your connection and look at the latest version before trying again.",
    );
  }
  const { response } = result;
  if (!response.ok) {
    if (response.status === 401) {
      onUnauthorized?.();
    }
    throw apiErrorFrom(response.status, result.error, response.headers.get("X-Request-Id"));
  }
  return { data: result.data as T, status: response.status };
}

/** Like `send`, for the common case where only the body matters. */
export async function unwrap<T>(call: Promise<FetchResult<T>>): Promise<T> {
  return (await send(call)).data;
}

export const tripEventsUrl = (tripId: string): string => `/api/trips/${encodeURIComponent(tripId)}/events`;

export const documentDownloadUrl = (documentId: string): string =>
  `/api/documents/${encodeURIComponent(documentId)}/download`;
