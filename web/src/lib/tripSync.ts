/**
 * Pure state machine behind the trip's live connection (see `trip/useTripSync.ts`).
 *
 * Server-sent events are only HINTS that the trip changed. They carry no trip data and may be
 * lost, so the rule is: every signal that the view might be stale triggers a refetch of
 * `GET /api/trips/{id}`, and a refetch is always safe to repeat. Correctness never depends on
 * receiving a particular event: reconnects, window focus and a periodic timer refetch too.
 */

export type Connection = "connecting" | "live" | "reconnecting";

export interface SyncState {
  connection: Connection;
  /** The server said this user's access ended. Terminal: nothing reconnects after it. */
  revoked: boolean;
  /** How many times the stream has opened. Above 1 means at least one reconnect happened. */
  opens: number;
  /** Consecutive failures since the last successful open; drives the reconnect backoff. */
  failures: number;
  /** Incremented whenever the trip must be refetched. The hook refetches when it changes. */
  refetchToken: number;
  /** Highest trip sequence announced by a `hello`, for display and diagnosis only. */
  helloSeq: number | null;
  /** Incremented to make the hook close the stream and open a new one. */
  streamEpoch: number;
  /** When the stream was last replaced because it looked dead (ms), to bound how often that happens. */
  lastRecycleAt: number | null;
}

export type SyncEvent =
  | { type: "open" }
  | { type: "hello"; seq: number | null }
  | { type: "change"; kind: string | null }
  | { type: "revoked" }
  /** `gaveUp` is true when the browser will not retry by itself (the server refused the stream). */
  | { type: "error"; gaveUp: boolean }
  | { type: "focus" }
  | { type: "online" }
  /** A refetch of the trip failed (network or server error) at local time `at` (ms). */
  | { type: "fetch_failed"; at: number }
  /** The user asked to try again after access ended. */
  | { type: "reset" };

export const initialSyncState: SyncState = {
  connection: "connecting",
  revoked: false,
  opens: 0,
  failures: 0,
  refetchToken: 0,
  helloSeq: null,
  streamEpoch: 0,
  lastRecycleAt: null,
};

/** A stream that looks dead is replaced at most this often. */
export const RECYCLE_MIN_INTERVAL_MS = 20_000;

function refetch(state: SyncState): SyncState {
  return { ...state, refetchToken: state.refetchToken + 1 };
}

export function syncReducer(state: SyncState, event: SyncEvent): SyncState {
  if (event.type === "reset") {
    return { ...initialSyncState, refetchToken: state.refetchToken + 1 };
  }
  if (state.revoked) {
    return state;
  }
  switch (event.type) {
    case "open":
      // A (re)opened stream says nothing about what happened while it was closed, so the
      // snapshot is refetched on every open, not only the first.
      return refetch({ ...state, connection: "live", opens: state.opens + 1, failures: 0 });
    case "hello":
      return refetch({ ...state, connection: "live", failures: 0, helloSeq: event.seq });
    case "change":
      return refetch({ ...state, connection: "live" });
    case "revoked":
      return { ...state, revoked: true, connection: "reconnecting" };
    case "error": {
      // Hints may be missing from now on. The periodic refetch keeps the view correct meanwhile.
      const next: SyncState = { ...state, connection: "reconnecting", failures: state.failures + 1 };
      // A refused stream (401, 404, proxy error) is a reason to ask the API directly what is going on.
      return event.gaveUp ? refetch(next) : next;
    }
    case "focus":
    case "online":
      return refetch(state);
    case "fetch_failed": {
      // The API is failing while the stream still claims to be open. A stream can be dead without
      // the browser noticing (a proxy holding the connection, a silent network drop), and its
      // keep-alive comments are invisible to EventSource. So stop calling it live and replace it.
      // Rate limited, and no refetch is requested here: that would loop on a failing API.
      if (state.connection !== "live") {
        return state;
      }
      if (state.lastRecycleAt !== null && event.at - state.lastRecycleAt < RECYCLE_MIN_INTERVAL_MS) {
        return state;
      }
      return { ...state, connection: "reconnecting", streamEpoch: state.streamEpoch + 1, lastRecycleAt: event.at };
    }
    default:
      return state;
  }
}

/** Delay before reopening a stream the browser gave up on: 1 s, 2 s, 4 s ... capped at 15 s. */
export function reconnectDelayMs(failures: number): number {
  const exponent = Math.min(Math.max(failures, 1) - 1, 4);
  return Math.min(1000 * 2 ** exponent, 15000);
}

/** Parse the JSON `data` of a hint. Hints are best effort, so malformed data is ignored, never fatal. */
export function parseHintData(data: unknown): Record<string, unknown> {
  if (typeof data !== "string" || data === "") {
    return {};
  }
  try {
    const parsed: unknown = JSON.parse(data);
    return typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

/**
 * What the indicator says. It is "Live" only when the stream is open AND the last refetch
 * worked: an open stream is no evidence that the page is up to date.
 */
export function connectionLabel(state: SyncState, lastFetchFailed = false): string {
  if (state.revoked) {
    return "Access ended";
  }
  if (lastFetchFailed) {
    return "Reconnecting…";
  }
  switch (state.connection) {
    case "live":
      return "Live";
    case "connecting":
      return "Connecting…";
    case "reconnecting":
      return "Reconnecting…";
  }
}

export function isLive(state: SyncState, lastFetchFailed = false): boolean {
  return !state.revoked && !lastFetchFailed && state.connection === "live";
}
