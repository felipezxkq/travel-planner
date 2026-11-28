#!/usr/bin/env bash
# Deploy (or update) the hosted demo on Azure Container Apps. See README.md in this directory.
#
#   FOUNDRY_NAME=my-foundry FOUNDRY_RESOURCE_GROUP=my-rg ./deploy/azure/deploy.sh
#
# Uses whatever account `az` is signed in to (AZURE_CONFIG_DIR selects a profile). Safe to re-run:
# every step converges, and a release is: build images, run the migration job, update the apps.

set -euo pipefail
cd "$(dirname "$0")/../.."

RESOURCE_GROUP="${RESOURCE_GROUP:-rg-travel-planner}"
LOCATION="${LOCATION:-eastus}"
POSTGRES_LOCATION="${POSTGRES_LOCATION:-$LOCATION}"
POSTGRES_VERSION="${POSTGRES_VERSION:-18}"
: "${FOUNDRY_NAME:?set FOUNDRY_NAME to an existing Azure AI Foundry resource}"
: "${FOUNDRY_RESOURCE_GROUP:?set FOUNDRY_RESOURCE_GROUP to its resource group}"
FOUNDRY_ENDPOINT="${FOUNDRY_ENDPOINT:-https://${FOUNDRY_NAME}.openai.azure.com}"
FOUNDRY_DEPLOYMENT="${FOUNDRY_DEPLOYMENT:-travel-assistant}"
CREATE_MODEL_DEPLOYMENT="${CREATE_MODEL_DEPLOYMENT:-true}"
SECRETS="deploy/azure/secrets.parameters.json"

TAG="${IMAGE_TAG:-$(git rev-parse --short HEAD)}"
if [ -z "${IMAGE_TAG:-}" ] && [ -n "$(git status --porcelain)" ]; then
  TAG="${TAG}-dirty-$(date +%H%M%S)" # uncommitted changes: never reuse a commit's tag for them
fi

echo "Account: $(az account show --query '[name, tenantId]' -o tsv | tr '\t' ' ')"
echo "Resource group: $RESOURCE_GROUP ($LOCATION)   image tag: $TAG"

# Secrets are generated once, kept in a git-ignored file readable only by you, and passed to Azure
# as secure parameters. They are never printed.
if [ ! -f "$SECRETS" ]; then
  (umask 077 && python3 - "$SECRETS" <<'PY'
import json, secrets, sys
values = {
    # Letters and digits only (safe inside a connection URL), with the character classes Azure requires.
    "postgresPassword": "Tp9" + secrets.token_hex(20) + "Qz",
    "sessionSecret": secrets.token_urlsafe(48),
    "providerToken": "tp-" + secrets.token_hex(24),
    "mockControlKey": secrets.token_hex(24),
}
json.dump(
    {
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
        "contentVersion": "1.0.0.0",
        "parameters": {name: {"value": value} for name, value in values.items()},
    },
    open(sys.argv[1], "w"),
    indent=2,
)
PY
  )
  echo "Generated $SECRETS"
fi

stage() {
  az deployment group create \
    --resource-group "$RESOURCE_GROUP" --name "travel-planner-stage-$1" \
    --template-file deploy/azure/main.bicep \
    --parameters "@$SECRETS" \
    --parameters stage="$1" imageTag="$TAG" location="$LOCATION" \
      postgresLocation="$POSTGRES_LOCATION" postgresVersion="$POSTGRES_VERSION" \
      foundryName="$FOUNDRY_NAME" foundryResourceGroup="$FOUNDRY_RESOURCE_GROUP" \
      foundryEndpoint="$FOUNDRY_ENDPOINT" foundryDeployment="$FOUNDRY_DEPLOYMENT" \
      createModelDeployment="$CREATE_MODEL_DEPLOYMENT" budgetStart="$(date +%Y-%m-01)" \
    --query "properties.outputs.$2.value" -o tsv
}

az group create --name "$RESOURCE_GROUP" --location "$LOCATION" --tags purpose=travel-planner-demo -o none

echo "== 1/4 Platform (registry, database, storage, environment, spending alert)"
REGISTRY="$(stage 1 registryName)"
SERVER="$(az acr show --name "$REGISTRY" --query loginServer -o tsv)"

echo "== 2/4 Images -> $SERVER"
az acr login --name "$REGISTRY"
build() { # name, context
  docker build --quiet --tag "$SERVER/$1:$TAG" "$2" >/dev/null
  docker push --quiet "$SERVER/$1:$TAG" >/dev/null
  echo "   pushed $1:$TAG"
}
build travel-core services/core
build travel-assistant services/assistant
build provider-mock services/provider-mock
build travel-web web

echo "== 3/4 Database migration (one-shot job; the applications start only after it succeeds)"
stage 2 registryName >/dev/null
EXECUTION="$(az containerapp job start --name migrate --resource-group "$RESOURCE_GROUP" --query name -o tsv)"
for _ in $(seq 60); do
  STATUS="$(az containerapp job execution show --name migrate --resource-group "$RESOURCE_GROUP" \
    --job-execution-name "$EXECUTION" --query properties.status -o tsv)"
  [ "$STATUS" = "Running" ] || [ "$STATUS" = "Processing" ] || break
  sleep 5
done
echo "   migration: $STATUS"
[ "$STATUS" = "Succeeded" ] || { echo "Migration did not succeed; applications were not updated." >&2; exit 1; }

echo "== 4/4 Applications"
URL="$(stage 3 webUrl)"

echo "Waiting for $URL"
for _ in $(seq 60); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$URL/api/users")" = "200" ] && break
  sleep 5
done
echo "web:       $(curl -s -o /dev/null -w '%{http_code}' "$URL/healthz")"
echo "api:       $(curl -s -o /dev/null -w '%{http_code}' "$URL/api/users")"
echo "assistant: $(curl -s "$URL/assistant/status")"
echo "Open $URL"
