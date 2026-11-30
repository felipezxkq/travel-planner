# Architecture

This document explains the key decisions, the alternatives that were rejected, the guarantees the system gives, and the limits it accepts. Each guarantee points at the test that demonstrates it in [traceability.md](traceability.md).

## Shape of the system

```
browser ──► web (nginx: static SPA + reverse proxy)
              ├─ /api/*        ─► core-api ──┐
              └─ /assistant/*  ─► assistant  │ MCP (read-only, user-scoped token)
                                    │        ▼
                                    └──────► core-api  /mcp
core-api ─────► PostgreSQL ◄───── core-worker
core-api, core-worker ──HTTP (openAPI.json)──► external travel provider (the mock here)
core-api, core-worker ──► document storage (volume)
```

It is a **modular monolith with one background worker and one satellite service**. The candidate guide says a modular monolith and microservices are equally valid; the choice here is argued boundary by boundary, each one justified by the failure it contains.

| Boundary | Kind | Failure it contains / reason it exists |
| --- | --- | --- |
| `core` owns trips, participants, itinerary, bookings and documents in **one database** | data | The product's central guarantees cross all of them: a budget is itinerary estimates plus confirmed booking prices; a document is one snapshot of itinerary, costs and booking statuses; a booking intent must be saved atomically with the terms it accepts; membership authorizes everything. Splitting these into services with their own databases would turn local transactions into sagas in exactly the area the evaluation stresses (integrity), with no benefit: one team, one release cadence, no differential scaling between them. |
| `core-api` and `core-worker` are **two processes of the same image** | process | A slow or failing provider, or a stuck document render, cannot degrade interactive requests. The two have different lifecycles (drain on shutdown versus fast readiness) and scale independently. |
| `assistant` is a **separate service** | trust and credentials | The process that holds the model credential and handles model output has no database credentials, no provider token and no signing secret. Its only credential is a short-lived user token that the write API rejects. A bug in the assistant therefore cannot write. It also isolates long model streams from the transactional API. Cost accepted: one more container and a token hand-off. If that cost were not acceptable it could be folded into `core-api` by changing deployment only, because it talks to the application solely over MCP. |
| `provider-mock` is a **separate service with its own store and no shared code** | external dependency | Required by the assignment. A test asserts that no application code mentions the mock or its control API. |

Inside `core`, code is organized by capability (`trips`, `search`, `bookings`, `documents`, `provider/`, `mcp_server`, `events`) with pure calculation modules (`money`, `planning`) that perform no I/O.

**When this would change.** Independent teams, or loads with very different scaling profiles. The first pieces to separate would be a provider gateway (shared rate-limit budget, cache, circuit breaking) and a notification gateway (many idle connections), because neither shares a transaction with a trip. The transactional core would stay together; if it had to scale out, it would be partitioned by trip, which is the natural consistency boundary (every invariant is within one trip).

## Technology

| Piece | Choice | Why | Rejected |
| --- | --- | --- | --- |
| Backend | Python 3.13, FastAPI, Pydantic 2 | One model is the type, the runtime validation and the published OpenAPI. Strong property-based and contract testing tools. | TypeScript (Fastify/NestJS): shares types with the UI without generation and has higher raw throughput per core, neither of which is decisive here (types are generated from OpenAPI; the bottlenecks are PostgreSQL, the provider and the model). |
| Database | PostgreSQL 18, the only store | Transactional DDL (atomic migrations), row locks, `SKIP LOCKED`, partial unique indexes, JSONB snapshots, `LISTEN/NOTIFY`. | SQLite (single writer, no `SKIP LOCKED`); a document store (the data is relational with cross-entity invariants). |
| Data access | SQLAlchemy 2 (async) on psycopg 3, Alembic | One driver for the async app and for sync migrations. | An ORM that hides SQL: the guarantees rely on explicit guarded `UPDATE`s and row locks. |
| Background work | Rows are the work; workers claim them | See "Background work". | Celery/Redis (non-transactional enqueue, second source of truth); Temporal (second state store, dual write between commit and workflow start, hides the mechanism that must be explained). |
| Status updates | SSE hints + REST as truth | See "Status updates". | WebSocket (no bidirectional need); polling only (kept as the safety net). |
| MCP | Official Python SDK, Streamable HTTP, stateless | Mounted in `core-api` as a third interface over the same application functions and the same authorization. | A separate MCP proxy service (extra hop, duplicated schemas); stdio (cannot carry per-user credentials across a network). |
| Assistant | Own tool-use loop; the model sits behind one interface with two implementations: an Azure AI Foundry chat deployment (verified live) and Claude through the Anthropic API | Full control over grounding, error propagation and bounds in about 150 lines; the provider is a configuration choice because the assignment prescribes none. | A framework: more to explain, nothing gained for five read-only tools. |
| Frontend | React, Vite, TanStack Query, generated API types | "A hint invalidates a query, a refetch gives the truth" is exactly TanStack Query's model. | Server-side rendering (not needed). |
| Documents | Self-contained HTML, served as an attachment | Deterministic bytes from a snapshot, trivially inspectable and testable. | PDF: an extra rendering dependency with no effect on the guarantees. The renderer sits behind one function and could be swapped. |

## Money

All amounts are USD. Inside the system money is **integer cents**; at every edge (provider JSON, our API, stored snapshots, documents) it is the contract's string with exactly two decimals. The only arithmetic is integer addition and subtraction, so **no rounding ever occurs** and totals are exactly reproducible.

- Requests accept only the string form. A JSON number is rejected rather than guessed at (`1500` could mean dollars or cents). This rule exists because a test caught the first implementation reading `420` as cents.
- `Decimal` was rejected after review: FastAPI turns a `Decimal` in a plain dict into a float, Pydantic accepts `"1e2"`, and `NUMERIC` rounds silently. Integers fail loudly instead.
- A price covers the whole option for its stated travelers (provider contract); nothing multiplies by nights or people.
- The budget keeps three buckets apart: **confirmed** (the price the provider accepted; fixed forever), **pending** (requested or unresolved bookings, counted at the accepted price because they may become commitments), **estimate** (unbooked options at their last quote).

## Search and freshness

The backend calls the provider and maps the outcome to four states: `complete`, `partial` (some suppliers failed; their warnings are shown), `empty`, `failed`. Every call has per-phase timeouts and an overall deadline, so a slow provider yields an answer, not a hang.

The provider answers one search for all its suppliers, so a single stalled supplier can hold the whole response past the deadline. When that happens the suppliers seen in earlier answers are asked one by one, in parallel, for a few seconds: those that answer are shown and the others are named. That answer is always reported as `partial` and never cached, because the contract has no operation that lists suppliers, so one never seen before could be missing. If no supplier is known yet, the search fails clearly. Worst case with the default settings: about ten seconds.

Relevance is deterministic and documented: filters first (`max_price`, words), then available before unavailable, then cheapest, then earliest start, then offer id. No vector search: the guide says sophisticated techniques earn nothing, and the fixtures are structured.

Reuse: complete results are cached in memory for at most 60 s, and never beyond the earliest `validUntil` they contain. Partial and failed results are never cached. Every response says whether it was reused and how old it is, and a caller can ask for a fresh search. The cache is never the source of an itinerary price or a booking: adding an option and reviewing it both re-read the provider.

## Itinerary and concurrent edits

Every change to a trip runs in one transaction that first locks the trip row, so changes to one trip are serialized. The trip has a change sequence, and each part (details, participants, order, each item) records the sequence at which it last changed. A command states the sequence its author was looking at. If the part it touches changed after that, the command is refused with `EDIT_CONFLICT`, listing who changed what, and nothing is overwritten. Unrelated edits do not conflict: two people adding different options both succeed.

- Role and freshness are checked inside the same transaction, under the lock.
- The client sends only an offer id when adding an option; the server fetches terms and price from the provider.
- An option with a live or confirmed booking cannot be removed or re-quoted (cancellation is out of scope), so the itinerary and budget cannot drift from reality. Removal is soft: history keeps a row to point at.

Rejected: last-write-wins (loses edits), pessimistic edit locks (stale locks), CRDT/OT (the PRD marks real-time collaboration optional, and bookings cannot be merged).

The simplified travel rules (what counts as overlap, as "inside the trip", as a missing night) are pure functions in `planning.py` and are shown to users verbatim.

## Booking protocol

1. **Review.** The editor asks for current terms; the server re-reads the offer from the provider, stores it on the itinerary item and reports what changed (price, availability, schedule, party size). A quote merely re-issued with a new revision is not a change to re-confirm.
2. **Confirm (explicit user action).** In one transaction the server checks that the confirmed revision and price are still the stored ones, and saves the booking intent together with a generated `clientReference`, an `Idempotency-Key` and the exact request body. It answers `202`. Nothing has been sent.
3. **Submit.** The worker claims the row, commits, and only then calls the provider. The result is written in a second transaction through a guarded transition.

Because identity and body are persisted before the first call and reused verbatim, every retry is the same request. The provider either returns the existing booking or creates exactly one.

### What each provider answer means

| Answer to `POST /bookings` | No earlier uncertain attempt | An earlier attempt was uncertain |
| --- | --- | --- |
| 201 / 200 with a valid booking | Adopt its status (`pending`, `confirmed`, `failed`) after checking it matches our reference, offer and price | Same |
| 409 `OFFER_CHANGED`, `OFFER_UNAVAILABLE`; 404; 400 | `rejected`: not booked, with next steps | Look up by reference: found → adopt; not found → see finality rule |
| 409 `REFERENCE_CONFLICT`, `IDEMPOTENCY_CONFLICT` | Look up by reference and adopt (the contract says a booking may already exist) | Same |
| 429, 503 (the provider's own error body) | Retry with backoff, honoring `Retry-After`; if the quote expires first, `rejected` | Stay `unknown`; retry |
| 401 | `needs_attention`: an operator problem, not a booking outcome | Same |
| Timeout, connection error, cancellation, 5xx, or any body that does not validate against the contract | `unknown` | `unknown` |

Only the provider's own contract error body counts as proof that nothing was created. A `503` produced by something in between is treated as uncertainty.

### Closing an uncertain booking

A lookup by reference that finds a booking always wins. A lookup that finds nothing is **not** proof: the contract says "an in-flight create may still complete later". An uncertain intent is closed as "not booked" only when both hold:

- the provider has no booking under our reference, and
- the accepted quote's `validUntil` passed more than a safety margin ago. The contract says "a new acceptance at or after it must be rejected", so no late copy of the request can still be accepted.

Until then the booking is shown as unknown, counted in the budget as a possible commitment, and cannot be removed or booked again.

### Why this cannot double-book or lose a booking

- At most one live or confirmed intent per item: a partial unique index.
- Leases with a fencing token: a worker whose lease expired cannot write a late result. The lease is configured to outlive the hard deadline of the call it protects, which is checked at startup.
- A crash between "sent" and "recorded" leaves a marker; the next claim treats that attempt as possibly delivered.
- Terminal states never change, by the `WHERE` clause of the only statement that writes status. Every transition appends to `booking_events` with the provider's `requestId`.
- An intent is never retried under a different provider credential, because the contract scopes deduplication to the caller.

## Background work

There is no queue. Booking intents that are not resolved and documents that are not generated **are** the work. Workers claim due rows with `FOR UPDATE SKIP LOCKED` and a lease; the claim commits before any network call, so no transaction is held across I/O. The intent and its work are therefore saved by the same commit, and domain state and job state cannot disagree. Any number of workers can run.

On `SIGTERM` the worker stops claiming and lets the step in progress finish within a grace period.

## Documents

A document is an immutable snapshot plus the state of the job that renders it.

- **Request:** under the trip lock, the trip is frozen into a JSON snapshot (with a schema version, the trip sequence and a timestamp). Later edits cannot alter it. Requesting again for identical content returns the same document.
- **Generate:** render from the snapshot, write to a temporary file, fsync, atomic rename, fsync the directory, and only then mark the row `ready` with the file's SHA-256 and size. Storage is content-addressed, so an interrupted attempt and its retry land on the same file.
- **Download:** participants only. The bytes are checked against the recorded hash and size before they are served. A mismatch flags the document as `missing` and tells the user to regenerate, which rebuilds identical content from the stored snapshot.
- **Sweep:** periodically re-verifies ready documents and deletes leftovers of interrupted writes.
- Files are served as attachments with a sandbox policy, and all text is escaped, so provider or user text cannot become markup.

## Status updates

Events say only "something about trip X changed". Clients refetch the trip over REST. The notification is sent **after** the business transaction commits, on its own connection, best effort: a failed notification is logged and never fails or delays a commit. Clients also refetch on connect, on reconnect, on window focus and on a timer, so correctness never depends on a notification arriving.

The subscription is authorized at connect and re-checked for its whole life; it ends when access is revoked. Per-subscriber queues are bounded: a slow client is told to resync instead of consuming memory.

## Identity and permissions

Test identities (the assignment allows it): sign-in is choosing one. The core service signs two kinds of token:

- a session cookie (audience `app`), accepted by the REST API and the SSE subscription;
- a short-lived assistant token (audience `mcp`), accepted only by the MCP endpoint.

Tokens carry identity only. One function, `authorize(user, trip, action)`, decides for REST, SSE and MCP, reading the role from the database on every call, so revocation is immediate. A non-participant gets `404`, the same as for a trip that does not exist.

## Read-only MCP layer and the assistant

The MCP server registers five tools, none of which writes: `list_trips`, `get_trip`, `get_budget`, `search_offers`, `get_offer`. Read-only is structural, not a matter of prompting:

- a test pins the exact tool list;
- identity is read from each request's own verified token, never from tool arguments;
- the assistant's token is rejected by every REST endpoint;
- tool errors are returned as short sanitized strings.

The assistant discovers tools at runtime (`tools/list`) and can call only what was listed. Tool results go back to the model unchanged and failures are marked as errors. The agent loop keeps the conversation in a neutral shape and each model client translates it to its provider's format, so switching provider changes no agent logic. The prompt asks for grounded answers; whether a real model follows it is measured by the model-backed evaluations, not assumed.

Provider calls made on behalf of the assistant use a separate concurrency lane, so a conversation cannot starve bookings.

## Diagnostics and operations

- JSON logs with a correlation id per request and per worker pass; the same id is returned as `X-Request-Id` and in every error body.
- Every booking carries its history: each attempt, the HTTP status and the provider's `requestId`.
- `/healthz` is liveness. `/readyz` is ready only when the database is reachable, the schema is at the revision the build expects, and the change listener is connected.
- Migrations run as a separate one-shot step guarded by an advisory lock, never at application start.
- All configuration comes from the environment; secrets are never logged.

## Guarantees and their limits

| Guarantee | Limit accepted |
| --- | --- |
| No silently lost edits | Conflicts are detected per part of a trip, not per field; two people editing different fields of the trip details conflict. |
| At most one provider booking per intent | Relies on the provider honoring its idempotency contract, and on the provider credential not changing while intents are unresolved (enforced: such intents stop and need an operator). |
| Uncertain bookings are never shown as failed or confirmed | Resolution can take until the quote's validity ends (15 minutes with the mock's defaults) when the provider has no record. If the provider is unreachable, the booking stays unknown for as long as that lasts. |
| A document never shows as ready before its file exists | Storage is one local volume shared by API and worker. Several hosts need shared or object storage; that is proposed, not implemented. |
| State is recoverable after any disconnection | Hints can be lost; the UI then lags by at most its refetch interval. |
| Totals are exact | Only USD, only sums. |

## Known limitations

- **Model-backed evidence is small and from one model.** The assistant was evaluated live with a `gpt-6-luna` deployment on Azure AI Foundry: 8 scenarios, 3 runs each, all passing. That shows the behavior on those scenarios with that model; it is not a guarantee, and wording is judged by regular expressions. The Anthropic provider is implemented and unit-tested but was never run against the real API.
- With the Azure deployment used, function tools require reasoning to be switched off on Chat Completions. Moving to the Responses API would allow reasoning with tools; not implemented.
- On Azure the assistant signs in to the model with a managed identity, which renews its own tokens. That path is exercised only by the hosted demo and by a unit test with a stand-in credential; locally the assistant uses an API key.
- Test identities only; no passwords. The session cookie is `SameSite=Strict`; there is no CSRF token.
- The search cache is per process. Replicas may show different estimates for up to its lifetime.
- Outbound rate limiting is per process (concurrency lanes plus honoring `Retry-After`), not a shared budget.
- `LISTEN/NOTIFY` is the fan-out. At high write rates it should be replaced by a dedicated bus; this would not affect correctness because notifications are only hints.
- Itinerary rules are deliberately simple and are listed in the UI. No travel time between places is modelled.
- No end-to-end browser test suite. The frontend is covered by type checks against the generated API types, unit tests and a manual walkthrough.
- Soft-removed items and resolved bookings are never purged.

## Scaling (estimates, not measurements)

"Users" means registered users; trip planning is low-frequency.

| Users | What runs | What changes |
| --- | --- | --- |
| 100 | The Compose stack on one host | Nothing. The real risk is a single host without backups. |
| 1,000 | Same shape, two API replicas and two workers | Managed PostgreSQL with backups; object storage once there is more than one host. Replicas are for availability, not load. |
| 1,000,000 | Same shape with more around it | Connection pooler, shared search cache, a dedicated notification bus, read replicas for views (trip reads stay on the primary or are conditioned on the version). The provider's rate limit and the model's cost are exhausted first. Bookings stay well under ten per second, which a PostgreSQL-backed queue handles easily. |

One million *concurrent* users would be a different system (data partitioned by trip, a dedicated push tier).
