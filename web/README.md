# Web frontend

React 19 + TypeScript (strict) + Vite single-page application for the travel planning platform.
Server state is handled with TanStack Query; there is no UI component library, only plain CSS
(`src/styles.css`: design tokens first, then components) and two self-hosted variable fonts
(Fraunces for headings, Inter for text; no request leaves the application's origin). The UI exists
so that every workflow of the PRD can be completed and its outcome understood: status is always
carried by text or a symbol as well as colour.

## Run in development

Requirements: Node 20.19+ (or 22.12+) and npm.

```sh
npm install
npm run dev          # http://localhost:5173
```

The browser only ever talks to one origin. The dev server proxies, exactly like nginx does in
the container:

| Path | Target | Override |
| --- | --- | --- |
| `/api/*` | `http://localhost:8000` (core service) | `VITE_API_TARGET` |
| `/assistant/*` | `http://localhost:8100` (assistant service) | `VITE_ASSISTANT_TARGET` |

Paths are forwarded unchanged (no prefix is stripped). Example against the Compose stack, which
publishes the core API on port 8001:

```sh
VITE_API_TARGET=http://localhost:8001 npm run dev
```

The values can also go in `.env.local` (not committed). The Compose stack does not publish the
assistant service; without one on `VITE_ASSISTANT_TARGET` the assistant panel reports that the
service cannot be reached and everything else works. Routing is hash based (`#/`,
`#/trips/<id>`), so no server-side route configuration is needed; unknown paths still fall back
to `index.html` in dev, preview and nginx.

## Scripts

| Script | What it does |
| --- | --- |
| `npm run dev` | Dev server with the proxy above |
| `npm run build` | Type check, then production bundle into `dist/` |
| `npm run preview` | Serve `dist/` locally with the same proxy |
| `npm run typecheck` | `tsc --noEmit` for the app and for the tooling files |
| `npm run lint` | ESLint (flat config: recommended JS/TS rules + React hooks rules) |
| `npm test` | Vitest unit tests |
| `npm run gen:api` | Regenerate `src/api/schema.d.ts` from `../services/core/openapi.json` |
| `npm run check:api` | Fail if the committed `schema.d.ts` differs from a fresh generation |
| `npm run check` | All of the above checks in sequence |

From the repository root, `make check` runs these together with the backend checks.

## How the API types are generated

`services/core/openapi.json` is the contract of the core service. `npm run gen:api` runs
`openapi-typescript` on it and writes `src/api/schema.d.ts`. That file is **generated and
committed**; never edit it by hand.

- `src/api/client.ts` builds an `openapi-fetch` client from those types, so every path, path
  parameter, query parameter, request body and response body used by the UI is checked by
  `npm run typecheck`. A contract change the UI does not follow fails the type check.
- `npm run check:api` regenerates into a temporary directory and compares. It fails when the
  backend contract changed and nobody ran `npm run gen:api` (drift check, part of `make check`).
- Because the generated file is committed, the Docker build needs only this directory.

The assistant service is not part of that OpenAPI document. Its three calls
(`GET /assistant/status`, `POST /assistant/chat` and its event stream) are written by hand in
`src/api/assistant.ts`.

## Behaviour worth knowing before changing the code

**Money never becomes a number.** Amounts are the contract strings (`"420.00"`) from the API to
the screen and back. `src/lib/money.ts` only validates, normalises typed input (`1500` ->
`1500.00` on blur) and formats (`$1,500.00`) by string manipulation. The frontend performs no
arithmetic on money: every subtotal, total and budget difference is computed by the backend.

**The trip view is always a refetch of `GET /api/trips/{id}`.** Server-sent events
(`/api/trips/{id}/events`) are hints only. The trip is refetched on stream open and `hello`
(therefore after every reconnect), on every `change`, when the window regains focus, when the
network comes back, and every 25 seconds regardless. Missing hints only delay an update. The
header shows "Live" only while the stream is open and the last refetch worked; otherwise
"Reconnecting…", plus a notice when the version on screen may be out of date. If the API fails
while the stream still looks open, the stream is replaced (at most every 20 s), because a dead
stream is not always reported to the browser. `revoked`, or a 404 on refetch, shows "You no
longer have access to this trip" and stops all requests for it. Logic: `src/lib/tripSync.ts` (pure
reducer, unit tested) and `src/trip/useTripSync.ts`.

**Every write says whether it was saved.** `src/trip/useTripAction.ts` runs one action at a
time per section: "… not saved yet" while in flight, "Saved … version N" only after the server
acknowledged, otherwise the server's message with its request id. After a successful write the
trip is refetched before controls are enabled again, so the next `base_seq` is always a version
the user has seen. Nothing is retried automatically.

**Edit conflicts (409 `EDIT_CONFLICT`)** render a panel: "Your change was not saved", who
changed what (`details.changes`), and "Load the latest version". The details form sends only
the fields the user changed, with the `seq` of the version the form was opened on.

**Booking is two explicit steps.** "Book…" re-reads current terms from the provider and shows
them (price, availability, validity, restrictions, and what changed). "Confirm booking at
$X" sends the reviewed revision and price plus a request key generated once per dialog, so a
double click or a resend after a lost response cannot create a second booking. A 202 is
reported as "saved and queued, not booked yet".

**Roles.** Viewers see everything but no mutating controls. This is presentation only; the
backend enforces permissions and its 403 message is shown if it ever answers one.

**The assistant is read-only.** The panel says so, shows each tool call (including failures),
and marks answers that were stopped or interrupted as incomplete. The conversation lives in
component state only.

## Layout

```
src/
  api/        schema.d.ts (generated), typed client, queries, assistant client
  lib/        pure logic with unit tests: money, errors, tripSync, sse, assistant, forms, time
  components/ shared pieces: ErrorNotice, ActionStatus, form fields
  screens/    SignIn, Trips, Trip
  trip/       one file per section of the trip page, plus useTripSync / useTripAction
scripts/      check-api.mjs (drift check)
```

## Tests

`npm test` runs Vitest on the pure logic in `src/lib`: money validation, normalisation and
display; error mapping (conflicts, field validation, non-envelope bodies); the live-connection
reducer (reconnect, lost hints, revocation); the SSE parser (events split at every byte
position); the assistant stream reducer; and form validation. There are no component or
end-to-end tests in this package.

## Container

`Dockerfile` builds the bundle with `node:22-alpine` and serves it with
`nginxinc/nginx-unprivileged:alpine` (non-root, port 8080). `nginx.conf.template` is rendered at
container start with two variables:

| Variable | Default |
| --- | --- |
| `CORE_API_UPSTREAM` | `http://core-api:8000` |
| `ASSISTANT_UPSTREAM` | `http://assistant:8100` |

It serves the SPA with an `index.html` fallback, proxies `/api/` and `/assistant/` without
buffering (event streams) and with a one-hour read timeout, answers `GET /healthz` with `ok`,
and does **not** expose the core service's `/mcp` endpoint.

Limits: nginx resolves the upstream names once at start, so restart this container after
recreating a backend container. `/healthz` reports only that nginx is up, not that the
backends are.
