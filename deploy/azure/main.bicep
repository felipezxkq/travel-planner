// Hosted demo of the travel planner on Azure Container Apps.
//
// The same containers as compose.yaml, with the two stateful pieces moved to managed services:
//   postgres container  -> Azure Database for PostgreSQL, Flexible Server
//   documents volume    -> an Azure Files share mounted by core-api and core-worker
//
// It is deployed in three stages by deploy.sh, because each stage needs what the previous one made:
//   1  platform: registry, identity, logs, environment, database, storage, spending alert
//   2  + the migration job (needs the images in the registry; it runs before the applications)
//   3  + the applications
//
// Sizing is fixed (one replica each, no autoscaling), so the daily cost has a known ceiling.

targetScope = 'resourceGroup'

@allowed([1, 2, 3])
param stage int = 3
param location string = resourceGroup().location
@description('Tag of the four images in the registry (deploy.sh uses the git commit).')
param imageTag string = 'latest'

param postgresVersion string = '18'
param postgresLocation string = location
param postgresAdmin string = 'travel'
@secure()
param postgresPassword string
@secure()
@description('Signs session and assistant tokens. Only the core service receives it.')
param sessionSecret string
@secure()
@description('Bearer token the application presents to the provider (the mock accepts exactly this one).')
param providerToken string
@secure()
@description('Opens /mock-control/ on the web entry point for fault injection. 16+ characters.')
param mockControlKey string

@description('Existing Azure AI Foundry resource that hosts the chat deployment.')
param foundryName string
param foundryResourceGroup string
param foundryEndpoint string
@description('Chat deployment used by the assistant; created in the Foundry resource if createModelDeployment is true.')
param foundryDeployment string = 'travel-assistant'
param createModelDeployment bool = true
param modelName string = 'gpt-6-luna'
param modelVersion string = '2026-09-22'
@description('Thousands of tokens per minute. Also the ceiling of what the public demo can spend on the model.')
param modelCapacity int = 50

@description('Monthly amount of the spending alert on this resource group, in the billing currency.')
param budgetAmount int = 10
@description('First day of the current month, yyyy-MM-01.')
param budgetStart string

var suffix = uniqueString(resourceGroup().id)
var registryName = 'tp${suffix}'
var acrPullRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
var databaseName = 'travel'
var image = {
  core: '${registry.properties.loginServer}/travel-core:${imageTag}'
  assistant: '${registry.properties.loginServer}/travel-assistant:${imageTag}'
  mock: '${registry.properties.loginServer}/provider-mock:${imageTag}'
  web: '${registry.properties.loginServer}/travel-web:${imageTag}'
}
// One replica of each. `core-api` keeps event streams and one change listener per process; adding
// replicas is safe (see docs/architecture.md) but is not needed for a demo.
var one = { minReplicas: 1, maxReplicas: 1 }
var small = { cpu: json('0.25'), memory: '0.5Gi' }
var pullIdentity = { type: 'UserAssigned', userAssignedIdentities: { '${pull.id}': {} } }
var registries = [{ server: registry.properties.loginServer, identity: pull.id }]

// --- Stage 1: platform ---------------------------------------------------------------------------

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'tp-logs-${suffix}'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: json('0.5') } // a runaway log loop cannot run up a bill
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: registryName
  location: location
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false } // no registry password exists; pulls use the identity below
}

resource pull 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'tp-image-pull'
  location: location
}

resource pullAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, pull.id, acrPullRole)
  scope: registry
  properties: { principalId: pull.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: acrPullRole }
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'tp${suffix}st'
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: { minimumTlsVersion: 'TLS1_2', supportsHttpsTrafficOnly: true, allowBlobPublicAccess: false }
}

resource fileService 'Microsoft.Storage/storageAccounts/fileServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource documentsShare 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-05-01' = {
  parent: fileService
  name: 'documents'
  properties: { shareQuota: 5 }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'tp-env'
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: { customerId: logs.properties.customerId, sharedKey: logs.listKeys().primarySharedKey }
    }
  }
}

resource documentsMount 'Microsoft.App/managedEnvironments/storages@2024-03-01' = {
  parent: environment
  name: 'documents'
  properties: {
    azureFile: {
      accountName: storage.name
      accountKey: storage.listKeys().keys[0].value
      shareName: documentsShare.name
      accessMode: 'ReadWrite'
    }
  }
}

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: 'tp-pg-${suffix}'
  location: postgresLocation
  sku: { name: 'Standard_B1ms', tier: 'Burstable' }
  properties: {
    version: postgresVersion
    administratorLogin: postgresAdmin
    administratorLoginPassword: postgresPassword
    storage: { storageSizeGB: 32, autoGrow: 'Disabled' }
    backup: { backupRetentionDays: 7, geoRedundantBackup: 'Disabled' }
    highAvailability: { mode: 'Disabled' }
    network: { publicNetworkAccess: 'Enabled' }
  }
}

resource database 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: postgres
  name: databaseName
  properties: { charset: 'UTF8', collation: 'en_US.utf8' }
}

// The demo environment has no virtual network, so the database accepts connections from Azure
// addresses (this rule) and relies on TLS and the password. A production deployment would put the
// environment and the database in one virtual network and close public access instead.
resource allowAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = {
  parent: postgres
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

// An alert, not a brake: Azure budgets notify, they do not stop resources. What bounds the cost is
// the fixed sizing above; what ends it is deleting the resource group (down.sh).
resource budget 'Microsoft.Consumption/budgets@2023-11-01' = {
  name: 'travel-planner-demo'
  properties: {
    category: 'Cost'
    amount: budgetAmount
    timeGrain: 'Monthly'
    timePeriod: { startDate: budgetStart }
    notifications: {
      half: { enabled: true, operator: 'GreaterThanOrEqualTo', threshold: 50, thresholdType: 'Actual', contactRoles: ['Owner'], contactEmails: [] }
      most: { enabled: true, operator: 'GreaterThanOrEqualTo', threshold: 80, thresholdType: 'Actual', contactRoles: ['Owner'], contactEmails: [] }
      all: { enabled: true, operator: 'GreaterThanOrEqualTo', threshold: 100, thresholdType: 'Actual', contactRoles: ['Owner'], contactEmails: [] }
    }
  }
}

// --- Configuration shared by the three roles of the core image ----------------------------------

var coreSecrets = [
  {
    name: 'database-url'
    value: 'postgresql+psycopg://${postgresAdmin}:${postgresPassword}@${postgres.properties.fullyQualifiedDomainName}:5432/${databaseName}?sslmode=require'
  }
  { name: 'session-secret', value: sessionSecret }
  { name: 'provider-token', value: providerToken }
]
var coreEnv = [
  { name: 'TP_DATABASE_URL', secretRef: 'database-url' }
  { name: 'TP_SESSION_SECRET', secretRef: 'session-secret' }
  { name: 'TP_PROVIDER_TOKEN', secretRef: 'provider-token' }
  // The provider is reached only through its public contract, by the name of its internal ingress.
  { name: 'TP_PROVIDER_BASE_URL', value: 'http://provider-mock/v1' }
  // Host names under which the assistant may call the MCP endpoint.
  { name: 'TP_MCP_ALLOWED_HOSTS', value: 'core-api,core-api:*,core-api.internal.${environment.properties.defaultDomain}' }
  { name: 'TP_COOKIE_SECURE', value: 'true' }
  // The B1ms database allows about 35 client connections; two processes share them.
  { name: 'TP_DB_POOL_SIZE', value: '5' }
]
var documentsVolume = [
  {
    name: 'documents'
    storageType: 'AzureFile'
    storageName: documentsMount.name
    // The containers run as uid 10001, not root.
    mountOptions: 'uid=10001,gid=10001,dir_mode=0750,file_mode=0640'
  }
]
var documentsVolumeMount = [{ volumeName: 'documents', mountPath: '/data/documents' }]

// --- Stage 2: migrations as a one-shot job, run before the applications on every release --------

resource migrate 'Microsoft.App/jobs@2024-03-01' = if (stage >= 2) {
  name: 'migrate'
  location: location
  identity: pullIdentity
  dependsOn: [pullAccess, database, allowAzure]
  properties: {
    environmentId: environment.id
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 300
      replicaRetryLimit: 1
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: registries
      secrets: coreSecrets
    }
    template: {
      containers: [
        {
          name: 'migrate'
          image: image.core
          command: ['python', '-m', 'travel_core.migrate']
          env: concat(coreEnv, [{ name: 'TP_SEED_DEMO', value: 'true' }])
          resources: small
        }
      ]
    }
  }
}

// --- Stage 3: applications -----------------------------------------------------------------------

resource providerMock 'Microsoft.App/containerApps@2024-03-01' = if (stage >= 3) {
  name: 'provider-mock'
  location: location
  identity: pullIdentity
  dependsOn: [pullAccess]
  properties: {
    environmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      registries: registries
      secrets: [{ name: 'provider-tokens', value: providerToken }]
      ingress: {
        external: false // reachable only from inside the environment
        targetPort: 4010
        allowInsecure: true
        // The control API (fault injection). Also internal; the web proxy guards the only way in.
        additionalPortMappings: [{ external: false, targetPort: 4011, exposedPort: 4011 }]
      }
    }
    template: {
      containers: [
        {
          name: 'provider-mock'
          image: image.mock
          env: [{ name: 'PROVIDER_TOKENS', secretRef: 'provider-tokens' }]
          resources: small
          volumeMounts: [{ volumeName: 'data', mountPath: '/data' }]
          probes: [
            { type: 'Startup', httpGet: { path: '/healthz', port: 4010 }, periodSeconds: 3, failureThreshold: 20 }
            { type: 'Liveness', httpGet: { path: '/healthz', port: 4010 }, periodSeconds: 10 }
          ]
        }
      ]
      // The mock's own records (SQLite). They survive a container restart but not a new replica:
      // a provider that forgets is acceptable for a test double, and never for the application.
      volumes: [{ name: 'data', storageType: 'EmptyDir' }]
      scale: one
    }
  }
}

resource coreApi 'Microsoft.App/containerApps@2024-03-01' = if (stage >= 3) {
  name: 'core-api'
  location: location
  identity: pullIdentity
  dependsOn: [pullAccess, migrate, providerMock]
  properties: {
    environmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      registries: registries
      secrets: coreSecrets
      // Plain HTTP between applications stays inside the environment, as in the compose network.
      ingress: { external: false, targetPort: 8000, allowInsecure: true }
    }
    template: {
      terminationGracePeriodSeconds: 20
      containers: [
        {
          name: 'core-api'
          image: image.core
          env: coreEnv
          resources: small
          volumeMounts: documentsVolumeMount
          probes: [
            { type: 'Startup', httpGet: { path: '/healthz', port: 8000 }, periodSeconds: 3, failureThreshold: 30 }
            { type: 'Liveness', httpGet: { path: '/healthz', port: 8000 }, periodSeconds: 10 }
            // Ready = database reachable, schema at the expected revision, change listener connected.
            { type: 'Readiness', httpGet: { path: '/readyz', port: 8000 }, periodSeconds: 5 }
          ]
        }
      ]
      volumes: documentsVolume
      scale: one
    }
  }
}

resource coreWorker 'Microsoft.App/containerApps@2024-03-01' = if (stage >= 3) {
  name: 'core-worker'
  location: location
  identity: pullIdentity
  dependsOn: [pullAccess, migrate, providerMock]
  properties: {
    environmentId: environment.id
    configuration: { activeRevisionsMode: 'Single', registries: registries, secrets: coreSecrets } // no ingress
    template: {
      // Longer than TP_SHUTDOWN_GRACE_S, so a step in progress can finish before the kill.
      terminationGracePeriodSeconds: 30
      containers: [
        {
          name: 'core-worker'
          image: image.core
          command: ['python', '-m', 'travel_core.worker']
          env: coreEnv
          resources: small
          volumeMounts: documentsVolumeMount
        }
      ]
      volumes: documentsVolume
      scale: one
    }
  }
}

resource assistant 'Microsoft.App/containerApps@2024-03-01' = if (stage >= 3) {
  name: 'assistant'
  location: location
  // Its own identity is how it reaches the model: there is no model key anywhere in this deployment.
  identity: { type: 'SystemAssigned, UserAssigned', userAssignedIdentities: { '${pull.id}': {} } }
  dependsOn: [pullAccess, coreApi]
  properties: {
    environmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      registries: registries
      ingress: { external: false, targetPort: 8100, allowInsecure: true }
    }
    template: {
      containers: [
        {
          name: 'assistant'
          image: image.assistant
          // No database URL, no provider token, no signing secret, no stored model credential.
          env: [
            { name: 'TA_PROVIDER', value: 'azure_openai' }
            { name: 'TA_AZURE_AUTH', value: 'managed_identity' }
            { name: 'AZURE_FOUNDRY_ENDPOINT', value: foundryEndpoint }
            { name: 'AZURE_FOUNDRY_CHAT_DEPLOYMENT', value: foundryDeployment }
            { name: 'TA_MCP_URL', value: 'http://core-api/mcp' }
          ]
          resources: small
          probes: [
            { type: 'Startup', httpGet: { path: '/assistant/healthz', port: 8100 }, periodSeconds: 3, failureThreshold: 20 }
            { type: 'Liveness', httpGet: { path: '/assistant/healthz', port: 8100 }, periodSeconds: 10 }
          ]
        }
      ]
      scale: one
    }
  }
}

module modelAccess 'foundry-access.bicep' = if (stage >= 3) {
  name: 'travel-planner-model-access'
  scope: resourceGroup(foundryResourceGroup)
  params: {
    foundryName: foundryName
    principalId: assistant!.identity.principalId
    createDeployment: createModelDeployment
    deploymentName: foundryDeployment
    modelName: modelName
    modelVersion: modelVersion
    capacity: modelCapacity
  }
}

resource web 'Microsoft.App/containerApps@2024-03-01' = if (stage >= 3) {
  name: 'web'
  location: location
  identity: pullIdentity
  // The proxy resolves every backend name when it starts, so the backends come first.
  dependsOn: [pullAccess, coreApi, assistant, providerMock]
  properties: {
    environmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      registries: registries
      secrets: [{ name: 'mock-control-key', value: mockControlKey }]
      ingress: { external: true, targetPort: 8080, allowInsecure: false } // the only public entry point, HTTPS only
    }
    template: {
      containers: [
        {
          name: 'web'
          image: image.web
          env: [
            { name: 'CORE_API_UPSTREAM', value: 'http://core-api' }
            { name: 'ASSISTANT_UPSTREAM', value: 'http://assistant' }
            // The internal ingress routes by host name, so the proxy sends the backend's own name.
            { name: 'UPSTREAM_HOST_HEADER', value: '$proxy_host' }
            { name: 'MOCK_CONTROL_UPSTREAM', value: 'http://provider-mock:4011/' }
            { name: 'MOCK_CONTROL_KEY', secretRef: 'mock-control-key' }
          ]
          resources: small
          probes: [
            { type: 'Startup', httpGet: { path: '/healthz', port: 8080 }, periodSeconds: 3, failureThreshold: 20 }
            { type: 'Liveness', httpGet: { path: '/healthz', port: 8080 }, periodSeconds: 10 }
          ]
        }
      ]
      scale: one
    }
  }
}

output registryName string = registry.name
output registryServer string = registry.properties.loginServer
output webUrl string = stage >= 3 ? 'https://${web!.properties.configuration.ingress.fqdn}' : ''
