/**
 * Runs one user action against a trip and reports what happened to it, so every participant
 * "can tell whether their change was saved" (US-06):
 *
 *   working -> done  ("Saved", shown only after the server acknowledged the write)
 *           -> error (the server's message; an edit conflict gets its own panel)
 *
 * After a successful write the trip is refetched BEFORE the action finishes. Controls stay
 * disabled until then, so the next change is always based on a version the user has seen;
 * the client never fabricates a newer `seq` for itself. Nothing is retried automatically.
 */

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useRef, useState } from "react";

import { keys } from "../api/queries";

export type ActionFeedback =
  | { state: "idle" }
  | { state: "working"; label: string }
  | { state: "done"; message: string; at: number }
  | { state: "error"; error: unknown; label: string };

export interface TripAction {
  feedback: ActionFeedback;
  busy: boolean;
  /** Run `work`; resolves to its result, or undefined when it failed (the failure is in `feedback`). */
  run: <T>(label: string, work: () => Promise<T>, done: (result: T) => string) => Promise<T | undefined>;
  /** Load the latest trip version and clear the message (the "reload" of the conflict panel). */
  reload: () => void;
  clear: () => void;
}

export function useTripAction(tripId: string): TripAction {
  const queryClient = useQueryClient();
  const [feedback, setFeedback] = useState<ActionFeedback>({ state: "idle" });
  const inFlight = useRef(false);

  const run = useCallback(
    async <T,>(label: string, work: () => Promise<T>, done: (result: T) => string): Promise<T | undefined> => {
      if (inFlight.current) {
        return undefined; // a double click must not send the same change twice
      }
      inFlight.current = true;
      setFeedback({ state: "working", label });
      try {
        const result = await work();
        await queryClient.invalidateQueries({ queryKey: keys.trip(tripId) });
        setFeedback({ state: "done", message: done(result), at: Date.now() });
        return result;
      } catch (error) {
        setFeedback({ state: "error", error, label });
        return undefined;
      } finally {
        inFlight.current = false;
      }
    },
    [queryClient, tripId],
  );

  const reload = useCallback(() => {
    setFeedback({ state: "idle" });
    void queryClient.invalidateQueries({ queryKey: keys.trip(tripId) });
  }, [queryClient, tripId]);

  const clear = useCallback(() => setFeedback({ state: "idle" }), []);

  return { feedback, busy: feedback.state === "working", run, reload, clear };
}

export function savedMessage(what: string, seq: number): string {
  return `Saved: ${what}. The trip is now at version ${seq}.`;
}
