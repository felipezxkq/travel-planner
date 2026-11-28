/** Minimal hash routing: `#/` is the trip list and `#/trips/<id>` is one trip. */

import { useSyncExternalStore } from "react";

export type Route = { name: "trips" } | { name: "trip"; tripId: string };

export function parseRoute(hash: string): Route {
  const match = /^#\/trips\/([^/?#]+)\/?$/.exec(hash);
  if (match?.[1]) {
    try {
      return { name: "trip", tripId: decodeURIComponent(match[1]) };
    } catch {
      return { name: "trips" };
    }
  }
  return { name: "trips" };
}

export const tripsHref = "#/";

export function tripHref(tripId: string): string {
  return `#/trips/${encodeURIComponent(tripId)}`;
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener("hashchange", onChange);
  return () => window.removeEventListener("hashchange", onChange);
}

/** The current hash; a string, so React can compare snapshots by value. */
export function useHash(): string {
  return useSyncExternalStore(subscribe, () => window.location.hash);
}

export function navigate(href: string): void {
  window.location.hash = href.replace(/^#/, "");
}
