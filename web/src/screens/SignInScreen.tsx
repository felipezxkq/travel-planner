import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, unwrap } from "../api/client";
import { dropUserData, keys, useUsers } from "../api/queries";
import { BrandMark } from "../components/BrandMark";
import { ErrorNotice } from "../components/ErrorNotice";

/** Test identities only: pick one. There are no passwords by design (see the project README). */
export function SignInScreen() {
  const queryClient = useQueryClient();
  const users = useUsers();
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function signIn(handle: string): Promise<void> {
    setPending(handle);
    setError(null);
    try {
      const session = await unwrap(api.POST("/api/session", { body: { handle } }));
      dropUserData(queryClient);
      queryClient.setQueryData(keys.session, session.user);
    } catch (cause) {
      setError(cause);
    } finally {
      setPending(null);
    }
  }

  return (
    <div className="signin">
      <aside className="signin-hero">
        <p className="brand">
          <BrandMark size={28} />
          Travel planner
        </p>
        <div className="signin-pitch">
          <p className="eyebrow">Group travel, planned together</p>
          <h1>One plan everyone can trust.</h1>
          <p className="signin-lead">
            Search options, build an itinerary with exact costs, book without doubles, and ask a read-only assistant
            about your trip.
          </p>
        </div>
        <p className="signin-note">Demo with fictional data. Bookings are simulated; no payment is taken.</p>
      </aside>
      <main className="signin-main">
        <h2>Choose who you are</h2>
        <p className="muted">
          This demo uses test identities without passwords. Pick who you are; open a second browser profile to act as
          someone else at the same time.
        </p>
        {users.isPending && <p role="status">Loading test identities…</p>}
        {users.isError && (
          <>
            <ErrorNotice error={users.error} />
            <button type="button" onClick={() => void users.refetch()}>
              Try again
            </button>
          </>
        )}
        {users.data && users.data.length === 0 && (
          <p className="notice notice-warning">No test identities exist yet. Seed the database (see the README).</p>
        )}
        {users.data && users.data.length > 0 && (
          <ul className="identity-list">
            {users.data.map((user) => (
              <li key={user.id}>
                <button
                  type="button"
                  className="identity"
                  onClick={() => void signIn(user.handle)}
                  disabled={pending !== null}
                >
                  <span className="avatar avatar-lg" aria-hidden="true">
                    {user.display_name.slice(0, 1).toUpperCase()}
                  </span>
                  <span className="identity-text">
                    <strong>{pending === user.handle ? "Signing in…" : `Sign in as ${user.display_name}`}</strong>
                    <span className="muted">({user.handle})</span>
                  </span>
                  <svg
                    aria-hidden="true"
                    width="20"
                    height="20"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path d="M5 12h14M13 6l6 6-6 6" />
                  </svg>
                </button>
              </li>
            ))}
          </ul>
        )}
        {error !== null && <ErrorNotice error={error} onDismiss={() => setError(null)} />}
      </main>
    </div>
  );
}
