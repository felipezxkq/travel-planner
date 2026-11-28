---
description: Add a provider failure scenario end to end (mock control, application behavior, test)
argument-hint: "<what the provider does wrong>"
---

Implement the scenario "$ARGUMENTS" without breaking the invariants in CLAUDE.md.

1. Decide what the provider contract (docs/assignment/openAPI.json) says about this behavior. If it
   is ambiguous, pick a reading and add it to docs/contract-ambiguities.md.
2. If the mock cannot produce it yet, add a control option in services/provider-mock (the control
   API is tests-only and must never be called by services/core).
3. Decide how the application must classify it using the table "What each provider answer means"
   in docs/architecture.md. Uncertainty is never downgraded to failure.
4. Write the test first in services/core/tests/test_bookings.py (or the relevant file), against the
   real mock over HTTP, ending with an assertion on the provider's own state ("exactly one booking
   for this reference" or "none").
5. Make it pass, run `make check`, and add a row to docs/traceability.md.
