---
description: Run every check a change must pass and report failures with their cause
---

Run `make check` from the repository root. It needs Docker (a throwaway PostgreSQL for the core
tests) and starts the provider mock as a subprocess.

If anything fails:
1. Show the failing test or rule and the relevant output.
2. Find the cause in the code. Do not weaken, skip or delete the test to make it pass. If the test
   itself is wrong, explain why before changing it.
3. Fix, then run the smallest suite that covers the fix (`make test-core`, `make test-mock`,
   `make test-assistant` or `make test-web`), then `make check` again.

Report what failed, the cause, and the final result. State plainly anything that still fails.
