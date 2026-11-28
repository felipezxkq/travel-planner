# Provider contract: ambiguities and the readings chosen

The supplied [OpenAPI contract](assignment/openAPI.json) is unchanged (a test pins its SHA-256). Where it leaves room for interpretation, this is the reading implemented, and why. Part A matters to the **application** (the consumer); Part B to the **mock** (the implementation). The mock's own README repeats Part B with examples.

## A. Readings the application depends on

| # | Question | Reading | Consequence in the application |
| --- | --- | --- | --- |
| A1 | Does a 404 from `GET /bookings/by-reference` prove that no booking exists? | No. The contract says "an in-flight create may still complete later". | An uncertain booking is not closed on a 404 alone. It is closed as "not booked" only after the accepted quote's `validUntil` plus a safety margin, because "a new acceptance at or after it must be rejected". |
| A2 | Can a `revision` value ever be reused for different terms? | The contract calls it opaque and says it "changes" with the terms; it does not promise uniqueness over time. | The reconciliation argument does **not** rely on revisions never repeating. It relies on `validUntil` (A1). |
| A3 | Does a 409 rejection bind the `Idempotency-Key`? | No: "Rejection does not create a booking." A later request with the same key is evaluated afresh. | After an uncertain attempt, a 409 on the retry is not treated as proof; a lookup by reference follows. |
| A4 | "400, 401, 429, and 503 responses do not create a new booking": does that settle the whole intent? | It settles **that request**. It says nothing about an earlier request whose answer was lost. | Once any attempt was uncertain, these answers keep the booking `unknown`. |
| A5 | Is every 503 the provider's? | Only a 503 carrying the contract's `Error` body with a code valid for that status. | A 5xx or unreadable body from anything in between is uncertainty, not "nothing created". |
| A6 | What does 404 on `POST /bookings` mean? | The offer id is unknown to the provider. | Treated like a rejection ("the option no longer exists"). |
| A7 | What if the provider returns a booking that does not match our request (other reference, offer or price)? | Not specified. | It is not adopted; the intent stops and asks for an operator. |
| A8 | `REFERENCE_CONFLICT` / `IDEMPOTENCY_CONFLICT` on our own retry | "A pre-existing accepted booking may already exist ...; use the matching reference to inspect it." | Look up by reference and adopt the booking found. |
| A9 | Scope of idempotency | "scoped to the authenticated caller". | An intent is never retried under a different provider credential. Rotating the credential while bookings are unresolved needs an operator. |
| A10 | Which clock decides expiry? | The provider's, at booking time. | The UI's "expired" is this application's estimate and is labelled as such; the provider re-validates atomically. |
| A11 | Is `GET /offers/{id}` a pure read? | It "may refresh an expired quote with ... a new revision", and creates no hold or booking. | Treated as read-only for the assistant, but it runs in a separate concurrency lane and a re-issued revision alone is not shown as "terms changed". |
| A12 | Offers carry a UTC offset, not a time zone name | The offset in `startsAt`/`endsAt` is taken as destination-local time. | Local dates for "inside the trip" and "nights covered" come from that offset; the original strings are stored because the database normalizes to UTC. |
| A13 | Does the price need multiplying? | No: it "covers all travelers and the entire returned segment, stay, or activity". | Nothing multiplies a price. |

## B. Readings the mock implements

| # | Question | Reading |
| --- | --- | --- |
| B1 | "Returned options must fit the requested party" | `offer.travelers` equals the requested number. |
| B2 | "Inclusive destination-local calendar date window" | Both the start and end dates of the offer, in its own offset, fall inside the window. |
| B3 | Unavailable offers in search | Listed with `available=false`, not hidden. |
| B4 | When is an expired quote refreshed? | On search and on `GET /offers/{id}`, while the offer is available. `POST /bookings` never refreshes. |
| B5 | Order of checks in `POST /bookings` | Idempotency key, then reference conflict, then unknown offer (404), then `OFFER_CHANGED` (revision, price, expiry), then `OFFER_UNAVAILABLE`. |
| B6 | "A different semantic request body" | The four validated fields compared as canonical JSON; property order is irrelevant. |
| B7 | Which responses bind a key or reference? | Only acceptances. 400, 404, 409, 429 and 503 bind nothing. |
| B8 | 429 versus 503 in search | 429 only when exactly one supplier was queried and it is rate limited; otherwise 503. |
| B9 | A known supplier that does not serve the category | 200 with no offers. Only an unknown supplier id is 400. |
| B10 | Inventory | A booking does not consume the offer; several bookings of one offer are possible. |
| B11 | Caller identity | The bearer token. Two tokens can reuse the same key and reference independently. |
| B12 | Retention | Idempotency records are never purged, which satisfies "at least seven days". |
| B13 | "Fixtures must use future dates or a documented controllable clock" | Fixed dates in June 2030 and the real clock. Scenarios change offers (expire a quote, change a price) instead of moving time, so the application and the provider agree on "now". |

## Control interface

The contract says control endpoints are outside it and that application workflows must not depend on them. The mock's control API listens on a separate port (4011). Only tests, evaluations and the demo walkthrough call it; `test_platform.py::test_no_application_code_knows_the_mock` enforces that the application does not.
