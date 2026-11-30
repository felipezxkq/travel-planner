# Demo walkthrough

Start the stack with `make up` and open <http://localhost:8080>, or open the hosted demo (its address comes with the submission). The seeded trip "Lisbon in June" (10 to 13 June 2030, 2 travelers, 1500.00 USD) has Alice as organizer, Bob as editor and Carol as viewer. Dave is not a participant.

Failure scenarios are triggered with the provider mock's control API. That API is not part of the provider contract and the application never calls it; here it plays the role of "the outside world misbehaving". The commands below use a small shell function, `mock`. Define it once for where you are running:

```bash
# Local stack: the control API is published on localhost only.
mock() { curl -s "http://localhost:4011$1" "${@:2}"; }
```

```bash
# Hosted demo: the same API behind the web entry point, for requests that carry the control key
# (see deploy/azure/README.md).
WEB=https://<web-address>
KEY=$(python3 -c "import json; print(json.load(open('deploy/azure/secrets.parameters.json'))['parameters']['mockControlKey']['value'])")
mock() { curl -s -H "X-Mock-Control-Key: $KEY" "$WEB/mock-control$1" "${@:2}"; }
```

To start over: `mock /control/reset -X POST` resets the provider; locally, `make clean-data && make up` resets everything.

Scenarios 8 and 9 kill a process and tamper with a stored file, so they need the local stack.

## 1. Main workflow

1. Sign in as **Bob**. Open the trip.
2. **Search** accommodation in Lisbon. Note the status line ("All suppliers answered"), the freshness ("searched N s ago"), and that every price is labelled an estimate.
3. **Add** "Three-night central hotel stay" (420.00). It appears in the itinerary with its schedule; the budget shows it under estimates. Add two overlapping activities (`offer-activity-001` and `offer-activity-002`) and see "Things to check" report the overlap and the missing transport.
4. Click **Book…** on the hotel. The dialog shows the current terms fetched from the provider. Confirm.
5. The booking shows "Pending: sending your request", then **Confirmed** within a second or two, without a reload. The budget moves 420.00 from estimates to confirmed.
6. Click **Generate document**. It goes from waiting to ready; download it. It states the trip version and the time it represents.
7. In a second browser (or a private window) sign in as **Carol**: she sees everything, can download the document and use the assistant, and has no editing controls. Sign in as **Dave**: the trip is not listed, and its URL answers "not found".

## 2. Price changed before booking (US-07)

```bash
mock /control/offers/offer-activity-003 -X PATCH -H 'content-type: application/json' -d '{"price":"175.00"}'
```

Add `offer-activity-003` first (150.00), run the command, then click **Book…**. The dialog highlights "Price: 150.00 USD → 175.00 USD" and the confirm button names the new price. To see the race instead, open the dialog first, run the command, then confirm: the booking ends as "Not booked: the price or terms changed", with the next step.

## 3. Lost response: unknown, then reconciled, never doubled (US-08)

```bash
mock /control/faults -X POST -H 'content-type: application/json' \
  -d '{"operation":"createBooking","kind":"stall_after_commit","delay_ms":20000,"count":3}'
```

The provider will accept the next booking and then withhold its answer for longer than the application waits, three times in a row (the first attempt and two retries). Book any option:

- after about 6 s the booking shows **Unknown: the provider gave no clear answer**, with next steps, and the budget counts it under "requested or unresolved";
- while it is unknown, the option cannot be removed or booked again;
- about 15 s later it becomes **Confirmed**. Open **History**: `requested → no_clear_answer → … → replayed`.

With a single fault (`"count":1`) the same thing happens, but the unknown state lasts only about a second because the first retry already succeeds.

Check the provider's side (exactly one booking for that reference):

```bash
mock /control/state | python3 -c "import json,sys; [print(b['booking']['clientReference'], b['booking']['status']) for b in json.load(sys.stdin)['bookings']]"
```

## 4. Partial bookings (US-08)

Add two options. Make one unavailable after you confirm it but before the worker sends it (confirm, then immediately run):

```bash
mock /control/offers/offer-activity-007 -X PATCH -H 'content-type: application/json' -d '{"available":false}'
```

Simpler to reproduce: make the provider slow to give yourself time.

```bash
mock /control/faults -X POST -H 'content-type: application/json' -d '{"operation":"createBooking","kind":"error_503","count":2}'
```

Confirm both bookings, then run the `PATCH` above. One ends confirmed, the other "Not booked"; both stay visible, each with its own explanation and next steps. Nothing is rolled back.

## 5. Pending at the provider, then failed

```bash
mock /control/booking-outcome -X PUT -H 'content-type: application/json' \
  -d '{"mode":"pending","resolve_to":"failed","resolve_after_ms":8000,"failure_code":"SUPPLIER_DECLINED","failure_message":"The supplier declined the reservation."}'
```

Book an option: it shows "Pending: the provider accepted the request and is processing it", then "Failed: the provider could not complete the booking". Restore the default with `mock /control/reset -X POST`.

## 6. Supplier outages in search (US-03)

```bash
mock /control/suppliers/supplier-c -X PUT -H 'content-type: application/json' -d '{"mode":"unavailable"}'
```

Search activities with "fresh results" ticked: **partial results**, with a warning naming `supplier-c`, and Supplier A's options still usable. Take `supplier-a` down too: the search **fails** clearly instead of looking empty. A rate-limited supplier:

```bash
mock /control/suppliers/supplier-c -X PUT -H 'content-type: application/json' -d '{"mode":"rate_limited","retry_after":7}'
```

Search activities from `supplier-c` only: "rate limiting … try again in 7 s".

A supplier that stalls instead of failing:

```bash
mock /control/suppliers/supplier-c -X PUT -H 'content-type: application/json' -d '{"mode":"timeout","latency_ms":20000}'
```

Search activities once before running the command (so the application has seen both suppliers), then again with "fresh results" ticked: after about ten seconds, **partial results** from `supplier-a`, with `supplier-c` named as not having answered in time. Restore with `{"mode":"ok"}`.

## 7. Two editors at once (US-06)

Open the trip as Alice in one window and Bob in another. In both, start editing the budget. Save Alice's first, then Bob's: Bob sees "Your change was not saved", who changed what, and a button to load the latest version. Alice's value is intact. Now have each add a different option at the same time: both succeed.

## 8. Worker killed in the middle of a booking

```bash
mock /control/faults -X POST -H 'content-type: application/json' \
  -d '{"operation":"createBooking","kind":"stall_after_commit","delay_ms":8000}'
```

Confirm a booking, then within a few seconds:

```bash
docker compose kill -s SIGKILL core-worker && docker compose up -d core-worker
```

The booking stays "Pending" (the application has seen no outcome and claims none). When the dead worker's lease expires (45 s), the new worker notices the unrecorded attempt, replays it and shows **Confirmed**. History shows `attempt_interrupted`. The provider still has exactly one booking. `make evals` has a `resilience` suite that performs this automatically.

## 9. Document integrity (US-10)

Generate a document, then damage the stored file:

```bash
docker compose exec core-worker sh -c 'f=$(find /data/documents -name "*.html" | head -1); echo tampered >> "$f"'
```

Download it: the application refuses to serve bytes that do not match its record, marks the document "missing or damaged", and offers **Regenerate**, which rebuilds identical content from the stored snapshot. Edit the trip afterwards: the old document is flagged as outdated but its content never changes.

## 10. Assistant (US-11, US-12)

Needs `ANTHROPIC_API_KEY` in `.env`. As Carol, ask: "What could we do on the evening of 11 June within our budget?" The panel shows which tools were used. Ask it to book something: it explains that it can only read and recommend. Take all suppliers down (section 6) and ask again: it reports that it could not retrieve options.

Without a key, the panel says the assistant is not configured; everything else works.
