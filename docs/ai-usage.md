# How AI was used, and how its output was verified

This project was built with Claude Code. The development setup is committed so that the work is reproducible and so that a change can be made the same way during review.

## Tools and models

| Role | Tool and model |
| --- | --- |
| Main agent: design, core service, assistant, tests, evaluations, documentation | Claude Code with Claude Fable 5.2 |
| Parallel implementation agents for two self-contained pieces: the provider mock and the frontend | Claude Code subagents, each started from a written brief |
| Adversarial design review, two rounds before any code was written | Claude Opus 5.5 at high effort, as a skeptical interviewer |
| The application's own assistant | A `gpt-6-luna` deployment on Azure AI Foundry, or Claude through the Anthropic API (not part of the development setup) |

## The committed harness

| File | Purpose |
| --- | --- |
| [`CLAUDE.md`](../CLAUDE.md) | Project instructions every agent reads first: layout, commands, the ten invariants that back the guarantees, and the Python/asyncio traps agents tend to fall into. |
| [`.claude/settings.json`](../.claude/settings.json) | Commands that may run without asking (checks and tests), and things that are refused (editing the supplied assignment files, deleting data volumes). |
| [`.claude/agents/adversarial-interviewer.md`](../.claude/agents/adversarial-interviewer.md) | The reviewer used to attack design decisions. Read-only. |
| [`.claude/commands/check.md`](../.claude/commands/check.md) | `/check`: run everything a change must pass; never weaken a test to make it pass. |
| [`.claude/commands/trace.md`](../.claude/commands/trace.md) | `/trace US-08`: confirm that the traceability matrix still points at tests that prove what it claims. |
| [`.claude/commands/failure-scenario.md`](../.claude/commands/failure-scenario.md) | `/failure-scenario <description>`: add a provider failure end to end, test first. |
| [`Makefile`](../Makefile) | The workflow scripts the commands rely on (`make check`, `make evals`, `make up`). |

To use it: install Claude Code, open the repository, and work normally; the instructions and commands load automatically. `make check` needs Docker, `uv` and Node 20 or later.

## Process

1. **Requirements first.** The three assignment files were read in full and scanned for hidden instructions before anything else. They are treated as data throughout (the reviewer agent and `CLAUDE.md` say so).
2. **Decisions before code.** The architecture was proposed, then attacked twice by the adversarial reviewer. The decisions were changed where it was right.
3. **A written contract between agents.** The mock and the frontend were delegated with briefs that fixed their interfaces. Their reports were not taken on trust: the mock's suite was re-run independently, and the core tests exercise the mock as a real process.
4. **Tests against real dependencies.** No database fakes; the provider is the real mock over HTTP.
5. **A traceability matrix** maps every acceptance criterion to its mechanism and its test.

## What the review rounds changed

The adversarial review is the main reason several decisions can be defended. It found, before any code existed:

- The first reconciliation argument relied on provider revisions never repeating, which the contract does not promise. It was replaced by the `validUntil` rule.
- `Decimal` for money has silent failure modes in this stack (float conversion in FastAPI, exponent notation accepted by Pydantic, silent rounding in `NUMERIC`). Money became integer cents.
- Sending the change notification inside the business transaction could make a commit fail. It moved to after the commit.
- Wrapping provider-calling tools in a read-only transaction would have held a connection across a slow HTTP call.
- Introducing Redis at a thousand users contradicted "PostgreSQL only" without need.

## What verification caught in generated code

Running the code against real dependencies found real defects that reading it had not:

| Defect | Found by |
| --- | --- |
| A JSON number sent as money (`420`) was read as 420 cents. | A parametrized money test; fixed by a request-only money type that accepts only the string form. |
| An unknown URL returned plain text instead of the standard error body. | The "every error has one shape" test. |
| A reused search result hid a supplier outage for up to a minute. | The evaluation suite against the running stack; led to the "fresh search" option and to documenting the trade-off. |
| An empty list from an MCP tool reached the model with no content. | The same evaluation suite. |
| The MCP session manager must be started and stopped by the same task. | The first API test failed at teardown. |
| The model-backed suite marked a correct answer as wrong: the model wrote "can’t" with a typographic apostrophe and the check only knew the plain one. | Reading the failed answer that the runner prints; the check was fixed, the model was right. |
| Azure rejected the first real request: function tools are not accepted with reasoning enabled for that deployment on Chat Completions. | The first live call; requests now turn reasoning off, and this is documented as a limitation. |
| A resilience check assumed the provider had committed a booking that the mock had in fact cancelled when the client died. | Running the resilience suite; the scenario was corrected to use a commit-then-stall fault. |

## What has not been verified

- **The Anthropic provider against the real API.** No Anthropic key was available. The assistant was verified live with the Azure AI Foundry provider instead (8 scenarios, 3 runs each, all passing; see [`evals/README.md`](../evals/README.md)).
- **The frontend end to end in an automated way.** It is type-checked against the generated API types and unit-tested; the workflows were exercised by hand.
- **Scaling numbers** in the architecture document are estimates, not measurements.
