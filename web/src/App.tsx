import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, unwrap } from "./api/client";
import type { User } from "./api/client";
import { dropUserData, keys, useSession } from "./api/queries";
import { BrandMark } from "./components/BrandMark";
import { ErrorNotice } from "./components/ErrorNotice";
import { parseRoute, tripsHref, useHash } from "./lib/router";
import { SignInScreen } from "./screens/SignInScreen";
import { TripScreen } from "./screens/TripScreen";
import { TripsScreen } from "./screens/TripsScreen";

export function App() {
  const session = useSession();
  const route = parseRoute(useHash());

  if (session.isPending) {
    return (
      <main className="container page-body">
        <p role="status">Checking your session…</p>
      </main>
    );
  }
  if (session.isError) {
    return (
      <main className="container page-body">
        <h1>Travel planner</h1>
        <ErrorNotice error={session.error} />
        <button type="button" onClick={() => void session.refetch()}>
          Try again
        </button>
      </main>
    );
  }
  if (!session.data) {
    return <SignInScreen />;
  }
  const user = session.data;
  return (
    <>
      <TopBar user={user} />
      <main>
        {route.name === "trip" ? (
          // Keyed by trip and user: nothing typed or loaded for one trip leaks into another.
          <TripScreen key={`${user.id}:${route.tripId}`} tripId={route.tripId} user={user} />
        ) : (
          <TripsScreen />
        )}
      </main>
    </>
  );
}

function TopBar({ user }: { user: User }) {
  const queryClient = useQueryClient();
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function signOut(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      await unwrap(api.DELETE("/api/session"));
      queryClient.setQueryData(keys.session, null);
      // Nothing cached for this identity may be shown to the next one.
      dropUserData(queryClient);
    } catch (cause) {
      setError(cause);
    } finally {
      setBusy(false);
    }
  }

  return (
    <header className="topbar">
      <div className="container topbar-inner">
        <a href={tripsHref} className="brand">
          <BrandMark />
          Travel planner
        </a>
        <nav aria-label="Main">
          <a href={tripsHref}>Your trips</a>
        </nav>
        <span className="topbar-user">
          <span className="avatar" aria-hidden="true">
            {user.display_name.slice(0, 1).toUpperCase()}
          </span>
          <span>
            Signed in as <strong>{user.display_name}</strong> <span className="muted">({user.handle})</span>
          </span>
        </span>
        <button type="button" className="on-ink" onClick={() => void signOut()} disabled={busy}>
          Sign out
        </button>
      </div>
      {error !== null && (
        <div className="container">
          <ErrorNotice error={error} onDismiss={() => setError(null)} />
        </div>
      )}
    </header>
  );
}
