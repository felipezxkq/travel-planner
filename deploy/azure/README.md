# Hosted demo on Azure Container Apps

The same containers as `compose.yaml`, deployed to Azure. Nothing in the application knows it runs on Azure except configuration; the one piece of code written for it is the assistant's managed-identity sign-in to the model.

| Piece | Local (`compose.yaml`) | Azure |
| --- | --- | --- |
| `web` | nginx container, port 8080 | Container App, the only public entry point (HTTPS) |
| `core-api` | container | Container App, internal ingress |
| `core-worker` | container | Container App, no ingress |
| `migrate` | one-shot container | Container Apps job, run on every release before the applications |
| `assistant` | container | Container App, internal ingress, system-assigned managed identity |
| `provider-mock` | container | Container App, internal ingress |
| PostgreSQL | `postgres:18` container | Azure Database for PostgreSQL, Flexible Server (B1ms) |
| Documents | named volume | Azure Files share mounted by `core-api` and `core-worker` |
| Model | Foundry deployment, API key | The same Foundry resource, managed identity, no key |
| Images | built locally | Azure Container Registry, pulled with a managed identity |
| Logs | `docker compose logs` | Log Analytics (JSON lines with the correlation id) |

Everything is declared in [`main.bicep`](main.bicep); [`deploy.sh`](deploy.sh) applies it.

## Deploy

Needs the Azure CLI (signed in), Docker, and an existing Azure AI Foundry resource.

```bash
FOUNDRY_NAME=<foundry-resource> FOUNDRY_RESOURCE_GROUP=<its-resource-group> ./deploy/azure/deploy.sh
```

`LOCATION` (default `eastus`) and `RESOURCE_GROUP` (default `rg-travel-planner`) are environment variables too. Not every subscription can create PostgreSQL Flexible Server in every region, even when Azure's capability listing says it can; if the database step fails with `SkuNotAvailable`, choose another region. The demo for this submission runs in `centralus` for that reason.

The script is safe to re-run, and a release is the same command:

1. **Platform**: registry, database, storage, environment, spending alert.
2. **Images**: built locally and pushed, tagged with the git commit.
3. **Migration**: the job is updated to the new image and run. If it fails, the script stops and the applications keep running the previous version.
4. **Applications**: updated to the new image.

Secrets (database password, signing secret, provider token, mock control key) are generated on the first run into `secrets.parameters.json`, which is git-ignored and readable only by its owner. They reach Azure as secure parameters and live there as Container Apps secrets. Each application receives only its own: the assistant receives none.

## Remove

```bash
FOUNDRY_NAME=<foundry-resource> FOUNDRY_RESOURCE_GROUP=<its-resource-group> ./deploy/azure/down.sh --yes
```

Deletes the resource group and the two things added to the Foundry resource (the chat deployment and the assistant's role assignment).

## Decisions worth questioning

**Who can reach what.** Only `web` has a public address. The other applications have internal ingress, so they are reachable only from inside the environment; `core-worker` has none. The MCP endpoint is not proxied by `web`, exactly as locally. Traffic between applications is plain HTTP inside the environment, as on the compose network.

**No model key.** The assistant's identity holds the role "Cognitive Services OpenAI User" on the Foundry resource: it can call models and nothing else. Tokens are short-lived and renewed by the identity library; a test proves each request carries the current one.

**The database is reachable from Azure addresses**, protected by TLS and a generated password. The environment has no virtual network, which keeps the demo cheap and simple. A production deployment would put both in one virtual network and close public access; it would also sign in to PostgreSQL with a managed identity instead of a password.

**Documents on a file share.** The storage class writes a temporary file, syncs it, renames it and only then marks the document ready. An SMB share supports that sequence, so no code changed. Blob storage with a managed identity is the better long-term choice (no account key in the platform) and needs a second implementation of the storage class, which is not written.

**The provider mock forgets on a new replica.** Its SQLite file is on the replica's local disk. That is a property of the test double, not of the application: the application's own records are in PostgreSQL.

**One replica of each, no autoscaling.** Enough for a demo, and it makes the cost a known ceiling. What changes with more replicas is described in the architecture document.

**Fault injection.** The mock's control API has no public address. For a hosted demo `web` proxies it under `/mock-control/`, and only for requests that carry the control key:

```bash
KEY=$(python3 -c "import json; print(json.load(open('deploy/azure/secrets.parameters.json'))['parameters']['mockControlKey']['value'])")
curl -H "X-Mock-Control-Key: $KEY" https://<web-address>/mock-control/control/state
```

Every `curl http://localhost:4011/control/...` command in [`docs/demo.md`](../../docs/demo.md) works the same way against `https://<web-address>/mock-control/control/...` with that header. Without the key, or with the key unset (the default everywhere else), the path answers 404. The key guards a test double only.

**Anyone with the address can use the demo**, because sign-in uses the assignment's test identities. The data is fictional. The one thing a visitor can spend is model tokens, which the deployment's tokens-per-minute quota caps.

## What was verified on the hosted demo

- `uv run python run_evals.py --suite hosted --api-url <web-address> --web-url <web-address> --mock-control <web-address>/mock-control`, with `MOCK_CONTROL_KEY` set: 21 of 21 checks. This covers search through the internal provider address, a booking carried out by the worker, and a document written by the worker to the file share and downloaded through the API.
- The assistant answered two questions using its managed identity and the MCP endpoint over the internal ingress.
- Live updates reach an open browser through the platform's ingress.
- From outside, `/mcp` and `/mock-control/` (without the key) answer 404, and plain HTTP redirects to HTTPS.
- A second run of `deploy.sh` (a release) completed and the applications came back healthy.

Not verified there: the resilience suite (it kills local containers), the model-backed evaluation suite, and behavior under load.

## Cost

Fixed sizing: five applications at 0.25 vCPU and 0.5 GiB, one burstable database, one basic registry. At public list prices on 2026-11-28 that is about 3 to 4 USD per day before the monthly free grant of Container Apps. The budget in the template only sends alerts; Azure budgets do not stop resources. Remove the demo when it is no longer needed.
