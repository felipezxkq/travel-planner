/**
 * Keeps one trip's view correct. `GET /api/trips/{id}` is the source of truth; the event stream
 * only says "something changed, fetch again". The snapshot is refetched on: stream open and
 * `hello` (so also after every reconnect), every `change` hint, window focus, coming back
 * online, and a 25 s timer. Losing any number of hints therefore only delays an update.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useReducer } from "react";

import { api, tripEventsUrl, unwrap } from "../api/client";
import type { TripView } from "../api/client";
import { keys } from "../api/queries";
import { isStatus } from "../lib/errors";
import { initialSyncState, parseHintData, reconnectDelayMs, syncReducer } from "../lib/tripSync";
import type { SyncState } from "../lib/tripSync";

export const SAFETY_REFETCH_MS = 25_000;

export interface TripSync {
  trip: TripView | undefined;
  /** Error of the most recent fetch, if it failed. `trip` may still hold the last good version. */
  error: unknown;
  isLoading: boolean;
  isFetching: boolean;
  /** The server revoked the subscription, or the trip now answers 404. */
  accessLost: boolean;
  /** The most recent refetch failed, so `trip` (if any) may be out of date. */
  lastFetchFailed: boolean;
  sync: SyncState;
  /** Local time of the last successful fetch. */
  fetchedAt: number;
  refresh: () => void;
  /** After access ended: start over (the user may have been added again). */
  retryAccess: () => void;
}

/** Three missed 15-second heartbeats. */
const HEARTBEAT_SILENCE_MS = 45_000;

export function useTripSync(tripId: string): TripSync {
  const queryClient = useQueryClient();
  const [sync, dispatch] = useReducer(syncReducer, initialSyncState);

  const query = useQuery({
    queryKey: keys.trip(tripId),
    queryFn: ({ signal }) => unwrap(api.GET("/api/trips/{trip_id}", { params: { path: { trip_id: tripId } }, signal })),
    refetchInterval: (current) => (isStatus(current.state.error, 404) ? false : SAFETY_REFETCH_MS),
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  });

  const accessLost = sync.revoked || isStatus(query.error, 404);

  // A failed refetch is reported to the state machine, which may decide the stream is dead.
  const errorUpdatedAt = query.errorUpdatedAt;
  useEffect(() => {
    if (errorUpdatedAt > 0) {
      dispatch({ type: "fetch_failed", at: errorUpdatedAt });
    }
  }, [errorUpdatedAt]);

  // A hint (or reconnect, or focus) bumps the token; the snapshot is then fetched again. A fetch
  // already in flight is cancelled and restarted, because it may predate the change.
  const refetchToken = sync.refetchToken;
  useEffect(() => {
    if (refetchToken > 0) {
      void queryClient.invalidateQueries({ queryKey: keys.trip(tripId) });
    }
  }, [refetchToken, queryClient, tripId]);

  const streamEpoch = sync.streamEpoch;
  useEffect(() => {
    if (accessLost) {
      return;
    }
    let source: EventSource | null = null;
    let timer: number | undefined;
    let stopped = false;
    let failures = 0;
    // The server sends a `ping` event every 15 s. A stream that stays silent for three beats is
    // dead even if the browser still reports it open (for example behind a proxy), so it is replaced.
    let lastBeat = Date.now();

    const open = (): void => {
      if (stopped) {
        return;
      }
      const stream = new EventSource(tripEventsUrl(tripId));
      source = stream;
      lastBeat = Date.now();
      stream.onopen = () => {
        failures = 0;
        lastBeat = Date.now();
        dispatch({ type: "open" });
      };
      stream.addEventListener("ping", () => {
        lastBeat = Date.now();
      });
      stream.addEventListener("hello", (event) => {
        lastBeat = Date.now();
        const seq = parseHintData((event as MessageEvent).data).seq;
        dispatch({ type: "hello", seq: typeof seq === "number" ? seq : null });
      });
      stream.addEventListener("change", (event) => {
        lastBeat = Date.now();
        const kind = parseHintData((event as MessageEvent).data).kind;
        dispatch({ type: "change", kind: typeof kind === "string" ? kind : null });
      });
      stream.addEventListener("revoked", () => {
        stopped = true;
        stream.close();
        dispatch({ type: "revoked" });
      });
      stream.onerror = () => {
        failures += 1;
        // While readyState is CONNECTING the browser reconnects by itself. After an HTTP-level
        // refusal it stops (CLOSED), so reopen here with a bounded backoff.
        const gaveUp = stream.readyState === EventSource.CLOSED;
        dispatch({ type: "error", gaveUp });
        if (gaveUp && !stopped) {
          timer = window.setTimeout(open, reconnectDelayMs(failures));
        }
      };
    };

    open();
    const watchdog = window.setInterval(() => {
      if (!stopped && Date.now() - lastBeat > HEARTBEAT_SILENCE_MS) {
        source?.close();
        dispatch({ type: "error", gaveUp: true });
        open();
      }
    }, 10_000);
    const onFocus = (): void => dispatch({ type: "focus" });
    const onOnline = (): void => dispatch({ type: "online" });
    window.addEventListener("focus", onFocus);
    window.addEventListener("online", onOnline);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      window.clearInterval(watchdog);
      source?.close();
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("online", onOnline);
    };
  }, [tripId, accessLost, streamEpoch]);

  const refresh = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: keys.trip(tripId) });
  }, [queryClient, tripId]);

  const retryAccess = useCallback(() => {
    dispatch({ type: "reset" });
    void queryClient.resetQueries({ queryKey: keys.trip(tripId) });
  }, [queryClient, tripId]);

  return {
    trip: query.data,
    error: query.error,
    isLoading: query.isPending,
    isFetching: query.isFetching,
    accessLost,
    lastFetchFailed: query.isError,
    sync,
    fetchedAt: query.dataUpdatedAt,
    refresh,
    retryAccess,
  };
}
