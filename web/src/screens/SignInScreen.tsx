import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, unwrap } from "../api/client";
import { dropUserData, keys, useUsers } from "../api/queries";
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
    <main className="page page-narrow">
      <h1>Travel planner</h1>
      <h2>Sign in</h2>
      <p>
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
        <ul className="plain-list">
          {users.data.map((user) => (
            <li key={user.id}>
              <button type="button" onClick={() => void signIn(user.handle)} disabled={pending !== null}>
                {pending === user.handle ? "Signing in…" : `Sign in as ${user.display_name}`}{" "}
                <span className="muted">({user.handle})</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {error !== null && <ErrorNotice error={error} onDismiss={() => setError(null)} />}
    </main>
  );
}
