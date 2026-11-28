// What the hosted demo needs from an existing Azure AI Foundry resource (which lives in another
// resource group): permission for the assistant's identity to call models, and a chat deployment.

param foundryName string
@description('Principal of the assistant application\'s managed identity.')
param principalId string
param createDeployment bool
param deploymentName string
param modelName string
param modelVersion string
param capacity int

// "Cognitive Services OpenAI User": may call deployed models; cannot read keys or change the resource.
var openAiUser = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd')

resource foundry 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = {
  name: foundryName
}

resource access 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry.id, principalId, openAiUser)
  scope: foundry
  properties: { principalId: principalId, principalType: 'ServicePrincipal', roleDefinitionId: openAiUser }
}

resource deployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = if (createDeployment) {
  parent: foundry
  name: deploymentName
  sku: { name: 'GlobalStandard', capacity: capacity }
  properties: {
    model: { format: 'OpenAI', name: modelName, version: modelVersion }
  }
}
