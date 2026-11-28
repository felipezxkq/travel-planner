# Provider mock

A standalone mock of the external travel provider defined by
[`docs/assignment/openAPI.json`](../../docs/assignment/openAPI.json). The application talks to
it only over HTTP, through that contract. The mock shares no code with the other services and
keeps its own SQLite store.

One process serves two ports:

| Port | What | Auth |
| --- | --- | --- |
| `4010` | The public contract under `/v1` (five operations) and `/healthz` | Bearer token |
| `4011` | The control API under `/control` and `/healthz`. **Not part of the contract.** Tests and demo scripts use it; the application never does. | none |

## Run

```bash
cd services/provider-mock
uv sync
uv run python -m provider_mock      # Ctrl-C or SIGTERM stops both ports cleanly
```

```bash
curl -s localhost:4010/v1/offers/search \
  -H 'Authorization: Bearer travel-demo-token' -H 'Content-Type: application/json' \
  -d '{"category":"accommodation","destination":"Lisbon","startsOn":"2030-06-10","endsOn":"2030-06-13","travelers":2}'
```

The `Dockerfile` (python:3.13-slim, uv, non-root user, `/data` volume for the database) builds
from this directory: `docker build -t provider-mock services/provider-mock`.

### Environment

| Variable | Default | Meaning |
| --- | --- | --- |
| `PROVIDER_TOKENS` | `travel-demo-token,travel-demo-token-2` | Comma-separated bearer tokens. Each token is one caller; bookings, client references and idempotency keys are scoped to it. |
| `MOCK_DB_PATH` | `./var/mock.sqlite` | SQLite file (WAL). Everything the mock knows lives here. |
| `QUOTE_TTL_SECONDS` | `900` | Lifetime of a new or refreshed quote. |
| `MOCK_HOST` | `127.0.0.1` | Bind address of both ports (`0.0.0.0` in the image). |
| `MOCK_PUBLIC_PORT` | `4010` | Port of the contract. |
| `MOCK_CONTROL_PORT` | `4011` | Port of the control API. |
| `MOCK_FIXTURES_PATH` | packaged file | Replacement for the fixture file. |
| `MOCK_BUSY_TIMEOUT_MS` | `5000` | SQLite `busy_timeout`. |
| `MOCK_SHUTDOWN_GRACE_SECONDS` | `5` | How long SIGTERM waits for in-flight (for example stalled) requests. |
| `MOCK_LOG_LEVEL` | `INFO` | Log level. Every error response is logged with its `requestId`. |

The clock is the real wall clock (UTC). There is no controllable clock: expiry scenarios move
an offer's `validUntil` through the control API instead.

## Fixtures

The data lives in one readable file:
[`src/provider_mock/fixtures.json`](src/provider_mock/fixtures.json). It is loaded once, when
the database has no offers, and again on `POST /control/reset`.

**Location names** (matching is case-insensitive):

| Role | Names | UTC offset in June 2030 |
| --- | --- | --- |
| Destinations | `Lisbon`, `Porto` | `+01:00` |
| Transport origins | `London` | `+01:00` |
| | `Madrid` | `+02:00` |

**Suppliers**

| `providerId` | Serves |
| --- | --- |
| `supplier-a` | transport, accommodation, activity |
| `supplier-b` | transport, accommodation |
| `supplier-c` | activity only |

Every category has two suppliers, so a partial search can be shown for each of them.

**Offers** (37; all dates are in June 2030)

| Category | Offers | Notes |
| --- | --- | --- |
| transport | `offer-transport-001` to `-012` | London or Madrid to Lisbon or Porto, mostly 10 June. `-007` is a night train that leaves on 9 June. `-012` leaves Madrid at 00:30 on 11 June, which is still 10 June in Lisbon. |
| accommodation | `offer-hotel-001` to `-012` | Stays of 10 to 13 June (`-006`: 10 to 12 June). `offer-hotel-007` starts out **unavailable**. |
| activity | `offer-activity-001` to `-013` | 11 and 12 June. Overlapping pairs on the same day and for the same party: `-001`/`-002` (Lisbon, 11 June), `-005`/`-006` (Lisbon, 12 June), `-009`/`-010` (Porto, 11 June). `-008` costs `0.00`. |

Party sizes 1, 2 and 4 exist in every category. `offer-hotel-001` and `offer-transport-001`
equal the contract examples (price, schedule, initial revision `quote-hotel-001-v1` /
`quote-transport-001-v1`); only `validUntil` follows the real clock.

Revisions look like `quote-<offer id without "offer-">-v<n>`; `n` grows by one with every
change of terms. Treat them as opaque.

## Control API (port 4011, not part of the contract)

Request bodies use `snake_case` and reject unknown fields. Contract objects embedded in
answers (`Offer`, `Booking`) keep the contract's `camelCase` shape. Errors are
`{code, message, request_id, details?}`. Interactive docs: `http://localhost:4011/control/docs`.

| Method and path | Body | Effect |
| --- | --- | --- |
| `POST /control/reset` | none | Clears bookings, idempotency records, faults, supplier modes and the outcome policy; reloads fixtures (revisions start at `v1` again). Answers with the state. |
| `GET /control/state` | none | `now`, `suppliers` (with modes), `faults` (queue), `booking_outcome`, `counts`, and `bookings` of **all** callers. Each booking entry is `{caller, idempotency_key, request, resolve_at, resolve_to, booking}` where `booking` is the contract `Booking`. |
| `PUT /control/suppliers/{providerId}` | `{"mode": "ok"\|"unavailable"\|"timeout"\|"rate_limited", "latency_ms": 0, "retry_after": 1}` | How that supplier behaves. In search: a failed supplier becomes a warning (`PROVIDER_UNAVAILABLE`, `PROVIDER_TIMEOUT`, `RATE_LIMITED`). For `getOffer` and `createBooking` on its offers: `unavailable` answers 503, `rate_limited` answers 429 with `Retry-After: retry_after`, `timeout` stalls for `latency_ms` and then answers 503. `ok` with `latency_ms` is a slow supplier that still succeeds. `latency_ms` and `retry_after` are optional. |
| `PATCH /control/offers/{offerId}` | any of `{"price": "450.00", "available": false, "valid_for_seconds": 60}` | Changes the offer and bumps its revision (only if something really changed). `valid_for_seconds <= 0` makes the quote already expired. Answers with the contract `Offer` as stored (no refresh). |
| `POST /control/faults` | `{"operation": "searchOffers"\|"getOffer"\|"createBooking"\|"getBookingByReference"\|"getBooking", "kind": "error_503"\|"error_429"\|"delay"\|"stall_after_commit"\|"garbage_after_commit", "count": 1, "delay_ms": 0, "retry_after": 1}` | Queues a one-shot fault (`count` times). Faults are consumed first-in first-out by authenticated requests of that operation. Answers 201 with the queue. |
| `DELETE /control/faults` | none | Empties the queue. |
| `PUT /control/booking-outcome` | `{"mode": "confirmed"\|"pending"\|"failed", "resolve_to": "confirmed"\|"failed"\|null, "resolve_after_ms": 500\|null, "failure_code": "...", "failure_message": "..."}` | Outcome of bookings accepted from now on. `pending` with `resolve_after_ms` becomes `resolve_to` once that time has passed (evaluated on read, so it also works across restarts); without it the booking stays pending until resolved manually. |
| `POST /control/bookings/{bookingId}/resolve` | `{"status": "confirmed"\|"failed", "failure_code": "...", "failure_message": "..."}` | Resolves a **pending** booking. 409 `INVALID_TRANSITION` for a terminal one, 404 for an unknown one. |

Fault kinds:

| Kind | What the matching request sees |
| --- | --- |
| `error_503` | 503 `PROVIDER_UNAVAILABLE` before anything is done. Nothing is created or bound. |
| `error_429` | 429 `RATE_LIMITED` with `Retry-After: retry_after`, before anything is done. |
| `delay` | Sleeps `delay_ms`, then proceeds normally. |
| `stall_after_commit` | Performs the operation fully (for `createBooking` the booking **is** committed), then sleeps `delay_ms` before answering. A client with a shorter timeout sees a lost response. |
| `garbage_after_commit` | Performs the operation fully, then answers HTTP 500 with an HTML body that is not in the contract. |

`caller` in the state is the first 16 hex digits of the SHA-256 of the token
(`travel-demo-token` is `4991f6af369188e0`, `travel-demo-token-2` is `fafec50a8208646e`); raw
tokens are neither stored nor logged.

## Demo scenarios

```bash
P=localhost:4010/v1; C=localhost:4011/control
AUTH='Authorization: Bearer travel-demo-token'; JSON='Content-Type: application/json'
SEARCH='{"category":"accommodation","destination":"Lisbon","startsOn":"2030-06-10","endsOn":"2030-06-13","travelers":2}'
BOOK='{"clientReference":"trip-42-hotel-attempt-1","offerId":"offer-hotel-001","expectedOfferRevision":"quote-hotel-001-v1","expectedPrice":{"amount":"420.00","currency":"USD"}}'
curl -s -X POST $C/reset >/dev/null       # start every scenario from the fixtures
```

**One supplier down gives a partial search** (200, `partial: true`, one warning):

```bash
curl -s -X PUT $C/suppliers/supplier-b -H "$JSON" -d '{"mode":"unavailable"}'
curl -s $P/offers/search -H "$AUTH" -H "$JSON" -d "$SEARCH"
```

**All queried suppliers down** (503 `PROVIDER_UNAVAILABLE`):

```bash
curl -s -X PUT $C/suppliers/supplier-a -H "$JSON" -d '{"mode":"unavailable"}'
curl -s -X PUT $C/suppliers/supplier-b -H "$JSON" -d '{"mode":"timeout","latency_ms":2000}'
curl -si $P/offers/search -H "$AUTH" -H "$JSON" -d "$SEARCH"
```

**Rate limit** (429 with `Retry-After: 7` for a single-supplier query; for one request of
any operation use the `error_429` fault):

```bash
curl -s -X POST $C/reset >/dev/null
curl -s -X PUT $C/suppliers/supplier-b -H "$JSON" -d '{"mode":"rate_limited","retry_after":7}'
curl -si $P/offers/search -H "$AUTH" -H "$JSON" \
  -d '{"category":"accommodation","destination":"Lisbon","startsOn":"2030-06-10","endsOn":"2030-06-13","travelers":2,"providerId":"supplier-b"}'
curl -s -X POST $C/faults -H "$JSON" -d '{"operation":"getOffer","kind":"error_429","retry_after":3}'
curl -si $P/offers/offer-hotel-001 -H "$AUTH"
```

**Price change between review and booking** (409 `OFFER_CHANGED`, then the offer shows
`450.00` with revision `quote-hotel-001-v2`):

```bash
curl -s -X POST $C/reset >/dev/null
curl -s -X PATCH $C/offers/offer-hotel-001 -H "$JSON" -d '{"price":"450.00"}'
curl -s $P/bookings -H "$AUTH" -H "$JSON" -H 'Idempotency-Key: intent-1' -d "$BOOK"
curl -s $P/offers/offer-hotel-001 -H "$AUTH"
```

**Quote expiry** (the booking is rejected with 409 `OFFER_CHANGED`; the next read refreshes
the quote with a new revision and a future `validUntil`):

```bash
curl -s -X POST $C/reset >/dev/null
curl -s -X PATCH $C/offers/offer-hotel-001 -H "$JSON" -d '{"valid_for_seconds":0}'
curl -s $P/bookings -H "$AUTH" -H "$JSON" -H 'Idempotency-Key: intent-1' \
  -d '{"clientReference":"trip-42-hotel-attempt-1","offerId":"offer-hotel-001","expectedOfferRevision":"quote-hotel-001-v2","expectedPrice":{"amount":"420.00","currency":"USD"}}'
curl -s $P/offers/offer-hotel-001 -H "$AUTH"      # now quote-hotel-001-v3, valid again
```

**Offer became unavailable** (409 `OFFER_UNAVAILABLE` for the current revision; the stale
`v1` revision would get `OFFER_CHANGED`; `offer-hotel-007` is unavailable from the start):

```bash
curl -s -X POST $C/reset >/dev/null
curl -s -X PATCH $C/offers/offer-hotel-001 -H "$JSON" -d '{"available":false}'
curl -s $P/bookings -H "$AUTH" -H "$JSON" -H 'Idempotency-Key: intent-1' \
  -d '{"clientReference":"trip-42-hotel-attempt-1","offerId":"offer-hotel-001","expectedOfferRevision":"quote-hotel-001-v2","expectedPrice":{"amount":"420.00","currency":"USD"}}'
```

**Lost response after commit** (the client times out, yet the booking exists; the lookup and
the retry with the same key both return it, and there is exactly one booking):

```bash
curl -s -X POST $C/reset >/dev/null
curl -s -X POST $C/faults -H "$JSON" -d '{"operation":"createBooking","kind":"stall_after_commit","delay_ms":10000}'
curl -s -m 1 $P/bookings -H "$AUTH" -H "$JSON" -H 'Idempotency-Key: intent-1' -d "$BOOK"   # times out
curl -s $P/bookings/by-reference/trip-42-hotel-attempt-1 -H "$AUTH"                        # 200
curl -si $P/bookings -H "$AUTH" -H "$JSON" -H 'Idempotency-Key: intent-1' -d "$BOOK"       # 200 replay
curl -s $C/state                                                                            # one booking
```

Use `"kind":"garbage_after_commit"` for a committed booking that is answered with a 500 and a
non-contract body, and `"kind":"error_503"` for a rejection that creates nothing.

**Pending, then confirmed or failed**:

```bash
curl -s -X POST $C/reset >/dev/null
# resolves by itself after 3 seconds
curl -s -X PUT $C/booking-outcome -H "$JSON" -d '{"mode":"pending","resolve_to":"confirmed","resolve_after_ms":3000}'
curl -s $P/bookings -H "$AUTH" -H "$JSON" -H 'Idempotency-Key: intent-1' -d "$BOOK"        # 201 pending
sleep 3; curl -s $P/bookings/by-reference/trip-42-hotel-attempt-1 -H "$AUTH"               # confirmed

# stays pending until resolved by hand, here as failed
curl -s -X PUT $C/booking-outcome -H "$JSON" -d '{"mode":"pending"}'
ID=$(curl -s $P/bookings -H "$AUTH" -H "$JSON" -H 'Idempotency-Key: intent-2' \
  -d '{"clientReference":"trip-42-flight-attempt-1","offerId":"offer-transport-001","expectedOfferRevision":"quote-transport-001-v1","expectedPrice":{"amount":"280.00","currency":"USD"}}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
curl -s -X POST $C/bookings/$ID/resolve -H "$JSON" -d '{"status":"failed","failure_code":"NO_SEATS","failure_message":"No seats left."}'
curl -s $P/bookings/$ID -H "$AUTH"                                                         # failed, with failure

# accepted but failed immediately
curl -s -X PUT $C/booking-outcome -H "$JSON" -d '{"mode":"failed"}'
```

## How the guarantees are kept

- **Atomic booking.** `POST /bookings` runs in one SQLite `BEGIN IMMEDIATE` transaction, in
  the order the contract gives: existing Idempotency-Key for the caller (same semantic body
  replays with 200, a different one is `IDEMPOTENCY_CONFLICT`), then `REFERENCE_CONFLICT`,
  then the offer (404), revision, price and `validUntil` (`OFFER_CHANGED`), availability
  (`OFFER_UNAVAILABLE`), then the insert. `UNIQUE (caller, client_reference)` and the primary
  key `(caller, idempotency_key)` back the checks. A rejection writes nothing, so it binds
  neither the key nor the reference.
- **Semantic body.** The validated request is stored as canonical JSON (sorted keys), so
  property order and whitespace do not matter.
- **Immutable snapshot.** The accepted offer is stored with the booking as JSON and never
  updated. Only `status`, `failure` and `updatedAt` change, and only through an update guarded
  by `status = 'pending'`.
- **Persistence.** WAL journal, `synchronous = FULL`, `busy_timeout`. Bookings, references and
  idempotency records survive restarts and are never purged (the contract asks for at least
  seven days); only `POST /control/reset` or deleting the file clears them. Supplier modes,
  queued faults and the outcome policy are in the same file and also survive a restart.
- **Money.** Integer cents in the store, contract strings on the wire; no `float`, no `Decimal`.
- **No blocking on the event loop.** Public handlers are `async`; each store call runs in the
  threadpool on its own connection, and every delay is an `asyncio.sleep`. Control handlers are
  plain `def`. No connection is shared across an `await`.

## Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright          # strict, src and tests
uv run pytest
```

The tests start the real server (uvicorn, ephemeral ports, temporary database) and talk to it
over HTTP. Every response of the public API is validated against the schemas of the unmodified
`openAPI.json`; contract-semantics tests quote the sentence they verify, and
`tests/test_contract_quotes.py` fails if a quoted sentence is not in the contract.
`tests/test_schemathesis.py` runs Schemathesis with the contract file as its schema. The
contract defines no `links`, so that run checks status, header, content-type and schema
conformance, rejection of invalid input, authentication and undeclared methods; it cannot
chain operations.

## Contract ambiguities and the reading chosen

1. **"Returned options must fit the requested party."** An offer fits when its `travelers`
   equals the requested number. Prices cover the whole party, so a larger offer would
   overcharge and a smaller one would not seat everyone.
2. **"Fit the ... date window."** An offer fits when both its start and its end fall on dates
   inside the inclusive window, as seen in the destination's local time. A stay of 10 to 13
   June is not returned for a window that ends on 12 June. For transport the destination-local
   date is used for the departure too (a flight leaving Madrid at 00:30 on 11 June starts on
   10 June, Lisbon time).
3. **Unavailable offers in search.** The contract only says `getOffer` may return
   `available=false`. Search also lists matching unavailable offers with `available=false`
   rather than hiding them; clients must look at the flag.
4. **Refreshing expired quotes.** Search and `getOffer` refresh an expired quote (new revision,
   `validUntil = now + QUOTE_TTL_SECONDS`) only while the offer is available. An unavailable
   offer cannot be quoted, so it keeps its expired quote and revision. `POST /bookings` never
   refreshes: an expired quote is `OFFER_CHANGED` even if revision and price match.
5. **`OFFER_CHANGED` before `OFFER_UNAVAILABLE`.** Checks run in the order of the contract
   sentence (revision, price, expiry, then availability). A stale revision of an offer that
   became unavailable gets `OFFER_CHANGED`; the current revision gets `OFFER_UNAVAILABLE`.
6. **`REFERENCE_CONFLICT` before the offer checks.** A new key with an accepted reference is a
   reference conflict even when the offer is unknown or the quote is stale, because it tells
   the caller that a booking already exists.
7. **"Semantic request body."** The four contract fields after validation. Amounts have one
   spelling under the contract pattern, so comparing them as strings is comparing values.
8. **Rejections bind nothing.** A rejected request (400, 404, 409, 429, 503) leaves its
   Idempotency-Key and clientReference unused; the same key can later carry a different body.
9. **429 versus 503 in search.** 429 with `Retry-After` only when exactly one supplier was
   queried and it is rate-limited. Several suppliers that all fail give 503, even if all are
   rate-limited. The 503/429 body lists the per-supplier codes in `details.warnings`.
10. **A known `providerId` that does not serve the category.** That supplier is still the one
    queried: 200 with no offers when it is healthy, 503/429 when it is failing. Only an
    unknown `providerId` is a 400.
11. **`origin` on non-transport searches** is accepted and ignored.
12. **Supplier mode `timeout` outside search.** The contract has no 504, so `getOffer` and
    `createBooking` stall for `latency_ms` and then answer 503; nothing is created.
13. **Supplier modes and faults come before idempotent replay.** A replay sent while the
    offer's supplier is failing gets the 503/429, not the stored booking. Lookups by id and by
    reference are not affected by supplier modes.
14. **No inventory.** The contract says search and `getOffer` hold nothing and does not say
    that a booking consumes the offer, so an accepted booking leaves the offer and its revision
    unchanged. Availability changes only through the control API.
15. **Caller identity.** The caller is the token. Two tokens are two callers that may reuse the
    same Idempotency-Key and clientReference independently. Changing `PROVIDER_TOKENS` hides
    the bookings of removed tokens but does not delete them.
16. **Authentication first.** A request without a valid token is 401 before its body, headers
    or path are looked at, and it never consumes a queued fault.
17. **`format: date` is enforced.** `startsOn`/`endsOn` must be real `YYYY-MM-DD` dates;
    anything else is 400 (JSON Schema alone would treat `format` as an annotation).
18. **Money pattern.** Enforced with ECMA-262 semantics: `"420.00\n"` is rejected, although
    Python-based validators accept it because their `$` matches before a final newline.
19. **Over-long path identifiers.** `getOffer`, `getBooking` and `getBookingByReference`
    document no 400, so an identifier longer than 128 characters is simply 404. A
    `clientReference` containing `/` can be looked up when it is percent-encoded.
20. **Statuses outside the contract.** Unknown paths (404) and wrong methods (405, with
    `Allow`) still use the `Error` body; 405 uses the code `BAD_REQUEST` because the enum has
    nothing closer. Request bodies over 1 MB are 400. An internal error would be a 500 with
    the `Error` body (code `PROVIDER_UNAVAILABLE`); the tests assert it never happens.
21. **Timestamps.** `validUntil`, `searchedAt`, `createdAt` and `updatedAt` are UTC with
    milliseconds (`2030-06-01T12:15:00.000Z`). `startsAt`/`endsAt` keep the offset of the
    place where they happen. A scheduled outcome sets `updatedAt` to the scheduled instant,
    not to the time of the read that noticed it.
22. **Reset.** `POST /control/reset` is the "deliberate fixture reset": it starts a new
    dataset, so revisions restart at `v1` with fresh `validUntil` values and booking ids from
    before the reset are gone. Booking ids are random (`booking-<32 hex>`), so an id from an
    earlier dataset never points at a different booking.

## Known limitations

- The public port serves no OpenAPI document of its own; the contract file is the reference.
- Schemathesis cannot reach `GET /bookings/{bookingId}` with a real id (ids are random and the
  contract has no links); that operation's 200 response is validated by the other tests.
- The Docker image was written but not built here.
