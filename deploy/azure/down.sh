#!/usr/bin/env bash
# Remove the hosted demo: everything in its resource group, plus the two things it added to the
# Azure AI Foundry resource (the chat deployment and the assistant's permission). Irreversible.
#
#   FOUNDRY_NAME=my-foundry FOUNDRY_RESOURCE_GROUP=my-rg ./deploy/azure/down.sh --yes

set -euo pipefail

RESOURCE_GROUP="${RESOURCE_GROUP:-rg-travel-planner}"
FOUNDRY_DEPLOYMENT="${FOUNDRY_DEPLOYMENT:-travel-assistant}"
[ "${1:-}" = "--yes" ] || { echo "This deletes resource group $RESOURCE_GROUP and its data. Re-run with --yes." >&2; exit 1; }

echo "Account: $(az account show --query '[name, tenantId]' -o tsv | tr '\t' ' ')"

if [ -n "${FOUNDRY_NAME:-}" ] && [ -n "${FOUNDRY_RESOURCE_GROUP:-}" ]; then
  FOUNDRY_ID="$(az cognitiveservices account show -n "$FOUNDRY_NAME" -g "$FOUNDRY_RESOURCE_GROUP" --query id -o tsv)"
  PRINCIPAL="$(az containerapp show -n assistant -g "$RESOURCE_GROUP" --query identity.principalId -o tsv 2>/dev/null || true)"
  if [ -n "$PRINCIPAL" ]; then
    az role assignment delete --assignee "$PRINCIPAL" --scope "$FOUNDRY_ID" \
      --role "Cognitive Services OpenAI User" -o none && echo "Removed the assistant's access to $FOUNDRY_NAME"
  fi
  az cognitiveservices account deployment delete -n "$FOUNDRY_NAME" -g "$FOUNDRY_RESOURCE_GROUP" \
    --deployment-name "$FOUNDRY_DEPLOYMENT" -o none && echo "Deleted model deployment $FOUNDRY_DEPLOYMENT"
fi

az group delete --name "$RESOURCE_GROUP" --yes
echo "Deleted $RESOURCE_GROUP"
