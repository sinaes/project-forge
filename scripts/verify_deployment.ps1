param(
    [Parameter(Mandatory = $true)]
    [string]$ApiUrl,
    [Parameter(Mandatory = $true)]
    [string]$UiUrl,
    [Parameter(Mandatory = $true)]
    [string]$ApiKey,
    [int]$TimeoutSeconds = 90
)

$ErrorActionPreference = "Stop"
$api = $ApiUrl.TrimEnd("/")
$ui = $UiUrl.TrimEnd("/")
$headers = @{ "X-Forge-API-Key" = $ApiKey }

$health = Invoke-RestMethod -Uri "$api/health"
$ready = Invoke-RestMethod -Uri "$api/ready"
$version = Invoke-RestMethod -Uri "$api/api/v1/version" -Headers $headers
$uiHealth = Invoke-RestMethod -Uri "$ui/_stcore/health"

if ($health.status -ne "ok" -or $ready.status -ne "ready") {
    throw "API health or readiness check failed"
}
if ($uiHealth -ne "ok") {
    throw "Streamlit health check failed"
}

$body = @{
    goal = "Phase 7 production smoke test"
    workflow_type = "runtime_test"
    max_workflow_cost = 1.0
} | ConvertTo-Json
$workflow = Invoke-RestMethod `
    -Method Post `
    -Uri "$api/api/v1/workflows" `
    -Headers $headers `
    -ContentType "application/json" `
    -Body $body

$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
do {
    Start-Sleep -Seconds 2
    $detail = Invoke-RestMethod `
        -Uri "$api/api/v1/workflows/$($workflow.id)" `
        -Headers $headers
} while ($detail.status -in @("pending", "running") -and (Get-Date) -lt $deadline)

if ($detail.status -ne "completed") {
    throw "Production smoke workflow ended with status: $($detail.status)"
}

[pscustomobject]@{
    ApiHealth = $health.status
    Readiness = $ready.status
    UiHealth = $uiHealth
    Version = $version.version
    WorkflowId = $workflow.id
    WorkflowStatus = $detail.status
    TaskCount = $detail.tasks.Count
}
