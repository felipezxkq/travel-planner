/** Query keys and the shared read queries. Mutations live next to the component that triggers them. */

import { QueryClient, useQuery } from "@tanstack/react-query";

import { ApiError, isStatus } from "../lib/errors";
import { api, setUnauthorizedHandler, unwrap } from "./client";
import type { User } from "./client";

export const keys = {
  session: ["session"] as const,
  users: ["users"] as const,
  trips: ["trips"] as const,
  trip: (tripId: string) => ["trip", tripId] as const,
  booking: (bookingId: string, updatedAt: string) => ["booking", bookingId, updatedAt] as const,
  assistantStatus: ["assistant-status"] as const,
};

/** Client errors are answers, not glitches: retrying a 4xx only delays showing the message. */
function shouldRetry(failureCount: number, error: unknown): boolean {
  if (error instanceof ApiError && error.status < 500) {
    return false;
  }
  return failureCount < 2;
}

export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: shouldRetry, staleTime: 0, refetchOnWindowFocus: true },
      // Writes are never retried automatically: a repeated write is the user's decision.
      mutations: { retry: false },
    },
  });
  // A 401 from any core API call means the session ended: dropping it shows the sign-in screen.
  setUnauthorizedHandler(() => client.setQueryData(keys.session, null));
  return client;
}

/** The signed-in user, or null when there is no valid session. */
export function useSession() {
  return useQuery({
    queryKey: keys.session,
    queryFn: async (): Promise<User | null> => {
      try {
        return (await unwrap(api.GET("/api/session"))).user;
      } catch (error) {
        if (isStatus(error, 401)) {
          return null;
        }
        throw error;
      }
    },
    staleTime: 60_000,
  });
}

export function useUsers(enabled = true) {
  return useQuery({
    queryKey: keys.users,
    queryFn: () => unwrap(api.GET("/api/users")),
    staleTime: 60_000,
    enabled,
  });
}

export function useTrips() {
  return useQuery({ queryKey: keys.trips, queryFn: () => unwrap(api.GET("/api/trips")) });
}

/**
 * Forget everything cached for the previous identity (trips, bookings, assistant status).
 * The session and the public list of test identities are kept: their observers stay mounted
 * across sign-in and sign-out, and removing a query from under a mounted observer detaches it.
 */
export function dropUserData(client: QueryClient): void {
  client.removeQueries({
    predicate: (query) => query.queryKey[0] !== keys.session[0] && query.queryKey[0] !== keys.users[0],
  });
}
