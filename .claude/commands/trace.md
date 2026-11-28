---
description: Check that a change keeps docs/traceability.md truthful
argument-hint: "[PRD story or area, for example US-08]"
---

For the story or area in $ARGUMENTS (or every story if none is given):

1. Read its acceptance criteria in docs/assignment/prd.md.
2. For each row of that story in docs/traceability.md, confirm the named test exists
   (`grep -rn "def <test name>" services/`) and that its assertions actually demonstrate the
   criterion. A test that only replays a prepared response does not count.
3. List criteria with no evidence, evidence that no longer exists, and evidence that does not
   prove what the row claims.

Do not edit the document unless asked. Report findings as a short list.
