# Travel planning platform

A group trip planner: shared trips, provider search, an itinerary with costs, simulated bookings that stay honest under failure, downloadable trip documents, and a read-only AI assistant that works through MCP tools.

It implements the assignment in [`docs/assignment/`](docs/assignment/) (supplied files, unchanged).

| Read this | For |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Decisions, alternatives, guarantees and known limitations |
| [docs/traceability.md](docs/traceability.md) | Each acceptance criterion → mechanism → automated evidence |
| [docs/demo.md](docs/demo.md) | Walkthrough of the main workflow and of failure and concurrency scenarios |
| [docs/contract-ambiguities.md](docs/contract-ambiguities.md) | Where the provider contract is ambiguous and the reading chosen |
| [docs/ai-usage.md](docs/ai-usage.md) | How AI was used and how its output was verified |
| [evals/README.md](evals/README.md) | Search and assistant evaluations, setup and cost |
| [deploy/azure/README.md](deploy/azure/README.md) | The hosted demo on Azure Container Apps: what runs where, how to deploy and remove it |

## Run it

Requirements: Docker with Compose. Nothing else is needed to run the stack.

```bash
make up
```

This copies `.env.example` to `.env` if needed, builds the images, applies database migrations, seeds the test identities and a demo trip, and waits until every service is healthy. Then open <http://localhost:8080>.

Without `make`:

```bash
cp .env.example .env
```

```bash
docker compose up --build -d --wait
```

Sign in by choosing a test identity (there are no passwords): **Alice** organizes the demo trip, **Bob** can edit, **Carol** can view, **Dave** is not a participant.

| Command | What it does |
| --- | --- |
| `make ps` / `make logs` | Service health / logs |
| `make down` | Stop; data is kept in named volumes |
| `make backup` | Dump the database to `backup.sql` |
| `make clean-data` | Stop and delete all data |

### Services

| Service | Role | Port on the host |
| --- | --- | --- |
| `web` | Static frontend and reverse proxy (`/api` → core, `/assistant` → assistant) | 8080 |
| `core-api` | REST API, status subscriptions (SSE), read-only MCP endpoint | 8001, localhost only, for tools and evaluations |
| `core-worker` | Sends and reconciles bookings, generates documents, integrity sweeps | none |
| `assistant` | Model client plus MCP client; no database or provider credentials | none |
| `provider-mock` | The external travel provider of `openAPI.json` | 4010 (contract) and 4011 (control, tests and demo only), localhost only |
| `postgres` | The only application database | none |
| `migrate` | One-shot: migrations and seed, then exits | none |

### Configuration

Everything is configured through environment variables; [`.env.example`](.env.example) lists the ones Compose uses, with comments. Core settings are prefixed `TP_` (see `services/core/src/travel_core/config.py`), assistant settings `TA_`. To point the application at another implementation of the provider contract, change `TP_PROVIDER_BASE_URL` and `TP_PROVIDER_TOKEN`; nothing else in the application knows about the mock.

### The assistant: model provider and cost

The assistant is optional. Without a credential the stack runs and the assistant panel says it is not configured. The assignment does not prescribe a model provider; two are supported behind one small interface (`services/assistant/src/travel_assistant/model.py`), selected with `TA_PROVIDER`.

| `TA_PROVIDER` | What it uses | Settings | Status |
| --- | --- | --- | --- |
| `azure_openai` (default in `.env.example`) | A chat deployment in **Azure AI Foundry**, through its OpenAI-compatible `/openai/v1` endpoint | `AZURE_FOUNDRY_ENDPOINT`, `AZURE_FOUNDRY_API_KEY`, `AZURE_FOUNDRY_CHAT_DEPLOYMENT` | Verified end to end with a `gpt-6-luna` deployment (see evaluations) |
| `anthropic` | Claude through the Anthropic API | `ANTHROPIC_API_KEY`, `TA_MODEL` (default `claude-opus-5-5`), `TA_EFFORT` | Implemented and unit-tested; **never run against the real API** (no key was available) |

Azure notes:

- `AZURE_FOUNDRY_CHAT_DEPLOYMENT` is the deployment's name, not the model's. The credential is the resource's API key. When the assistant runs on Azure, `TA_AZURE_AUTH=managed_identity` replaces the key with the platform's identity (short-lived Entra ID tokens, renewed automatically); the hosted demo runs that way.
- `gpt-6-luna` was chosen because it is the cheapest chat model in the Azure catalogue at the time of writing: $0.10 per million input tokens and $0.50 per million output tokens (Global Standard, public Azure retail price list, 2026-11-28). The next tier up, `gpt-6.1-terra`, costs ten times as much.
- On this endpoint, Chat Completions rejects function tools while reasoning is enabled for that model, so requests set `reasoning_effort` to `none` (`TA_AZURE_REASONING_EFFORT`). Using the Responses API to keep reasoning on is a possible improvement, not implemented.
- A typical question takes three model turns and about 6,500 input tokens (tool definitions, the trip, search results) and 300 output tokens: under $0.001 with `gpt-6-luna`. Each answer's `done` event reports the tokens actually used.

Anthropic notes: on models that support it, requests opt into the API's server-side refusal fallback (a beta feature); disable with `TA_REFUSAL_FALLBACK=false`. List prices per million input / output tokens: `claude-opus-5-5` $4 / $20, `claude-sonnet-5-5` $2 / $10, `claude-haiku-5-5` $0.10 / $0.50.

## Checks, tests and evaluations

Development requirements: Docker, [`uv`](https://docs.astral.sh/uv/), Node 20 or later.

```bash
make check
```

runs linting, type checks and every test suite. Individual targets: `make lint`, `make types`, `make test-core`, `make test-mock`, `make test-assistant`, `make test-web`.

| Suite | What it is | Dependencies |
| --- | --- | --- |
| `services/core` (156 tests) | API, permissions, concurrency, booking protocol, documents, SSE, MCP, money, itinerary rules | A real PostgreSQL (started by `make test-db`) and the real provider mock as a subprocess over HTTP. No fakes. |
| `services/provider-mock` (226 tests) | Contract semantics with the contract sentence quoted in each test, 24-way concurrency, persistence across restart, Schemathesis against the unmodified contract | None |
| `services/assistant` (19 tests) | The agent loop with a scripted model against a real in-process MCP server; request shape, stream assembly and error mapping of both model clients | None; no model access |
| `web` | Type check against generated API types, unit tests, production build | None |

Evaluations run against the running stack:

```bash
make evals
```

| Suite | Model access | Result at the time of writing |
| --- | --- | --- |
| `deterministic` (`make evals`) | No | 33 of 33 checks pass |
| `hosted` (the part of `deterministic` that needs only the public entry point) | No | 21 of 21 pass against the Azure demo, see [deploy/azure/README.md](deploy/azure/README.md) |
| `resilience` (`cd evals && uv run python run_evals.py --suite resilience`) | No | 7 of 7 pass: worker killed mid-booking; database, API and provider restarted |
| `live` (`make evals-live`) | Yes, costs money | 8 of 8 scenarios pass in 3 of 3 runs each with `gpt-6-luna` on Azure AI Foundry (24 answers, 127,403 input and 5,703 output tokens, about $0.016). Not run with the Anthropic provider. Setup is in [evals/README.md](evals/README.md) |

### Testing priorities and limits

Priorities, in order: bookings under injected provider failures (each test ends by asking the provider how many bookings exist); permissions across REST, subscriptions and MCP; lost-update protection under real concurrency; contract conformance of both the mock and the client; money and documents under interruption; then search and assistant evaluations.

Not covered: automated browser tests of the frontend; the Anthropic provider against the real API (the Azure provider is the one verified live); load tests (scaling figures in the architecture document are estimates). The model-backed evaluation is small (8 scenarios, 3 runs each, one model), and its wording checks are regular expressions, so it is evidence of behavior on those scenarios, not a guarantee.

## What to know before reviewing

- **Test identities, not accounts.** Allowed by the assignment. Sign-in is a choice; the session is a signed cookie.
- **Destinations and data are limited** to the mock's fixtures: Lisbon and Porto, origins London and Madrid, June 2030, three logical suppliers. Location names and scenario controls are documented in [`services/provider-mock/README.md`](services/provider-mock/README.md).
- **Travel rules are deliberately simple** and are shown in the application under "How this is calculated".
- **Money** is USD only, exact to the cent, with no rounding anywhere (only sums are performed).
- **Out of scope**, as in the PRD: payments, cancellation, refunds, rollback across suppliers, currency conversion, real identity, live presence.

## Proposed deployment

Nothing here requires a particular cloud. The Compose file is the deployable description of the system; a production deployment keeps its shape and replaces what Compose only simulates.

| Piece | Local | Proposed |
| --- | --- | --- |
| `core-api`, `core-worker`, `assistant`, `web` | Containers from this repository's Dockerfiles (non-root, exec-form commands, health checks) | The same images on any container platform. `core-api` and `core-worker` scale horizontally: the API is stateless and workers claim work with `SKIP LOCKED`. |
| PostgreSQL | Container with a named volume | A managed PostgreSQL with backups and failover. `LISTEN` and migrations use a direct connection, not a transaction-mode pooler. |
| Documents | A volume shared by API and worker | Object storage behind the existing storage class (not implemented). |
| Migrations | The one-shot `migrate` service | A release step before new code starts. Migrations must be expand-then-contract, because old replicas keep running during a rollout. |
| Secrets | `.env` | The platform's secret store. Only `core` receives the signing secret and the provider token; only `assistant` receives the model key. |
| Provider | The mock | The real provider: change `TP_PROVIDER_BASE_URL` and `TP_PROVIDER_TOKEN`. |

### On Azure: what is deployed and what remains a proposal

A hosted demo of this repository runs on Azure Container Apps for the review. Its address is sent with the submission instead of being written here, because the demo is temporary. The template and script that create it are in [`deploy/azure/`](deploy/azure/README.md), with the decisions behind them.

| Piece | Deployed for the demo | Still a proposal for production |
| --- | --- | --- |
| `web`, `core-api`, `core-worker`, `assistant`, `provider-mock` | Azure Container Apps, one replica each. Only `web` is public. Images in Azure Container Registry, pulled with a managed identity. `migrate` is a Container Apps job that runs before the applications on each release. | More replicas of `core-api` and `core-worker`, the worker scaled by queue depth (a query on due rows). |
| PostgreSQL | Azure Database for PostgreSQL, Flexible Server, burstable tier. TLS and a generated password; reachable from Azure addresses. | Zone-redundant, on a private network, signed in with a managed identity. The built-in pooler for request traffic; `LISTEN` and migrations connect directly. |
| Documents | An Azure Files share mounted by API and worker. The write protocol (temporary file, sync, rename, then "ready") runs unchanged. | Azure Blob Storage with a managed identity, which needs a second implementation of the storage class (not written). |
| Model | A deployment in Azure AI Foundry. The assistant signs in with its managed identity; no model key exists in the deployment. | The same. |
| Secrets | Container Apps secrets; each application receives only its own, and the assistant none. | Azure Key Vault references, for rotation and audit. |
| Logs and health | Log Analytics (the applications already log JSON with a correlation id). `/healthz` and `/readyz` are the liveness and readiness probes. | Traces and metrics through OpenTelemetry to Application Insights (not implemented). |
| Delivery | A script run from a workstation: build, migrate, update. | The same three steps in a pipeline, on merge. |

Readiness and shutdown: `/readyz` reports ready only when the database is reachable, the schema is at the revision the build expects and the change listener is connected, so traffic is not routed to an instance on an old schema. On `SIGTERM` the API stops accepting requests and the worker finishes the step in progress within a grace period; anything cut off is recovered through its lease.

Data retention: all state is in PostgreSQL and the documents volume. `make down` keeps both; `make backup` dumps the database; `make clean-data` is the only command that deletes data.
