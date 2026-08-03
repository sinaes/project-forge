param(
    [string]$Destination = ".\backups"
)

$ErrorActionPreference = "Stop"
if (-not $env:DATABASE_URL) {
    throw "Set DATABASE_URL before creating a backup."
}

$backupRoot = New-Item -ItemType Directory -Path $Destination -Force
$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$backupPath = Join-Path $backupRoot.FullName "project-forge-$timestamp.dump"
$databaseUrl = $env:DATABASE_URL -replace "^postgresql\+psycopg://", "postgresql://"

& pg_dump --format=custom --no-owner --file=$backupPath $databaseUrl
if ($LASTEXITCODE -ne 0) {
    throw "pg_dump failed with exit code $LASTEXITCODE"
}

$hash = Get-FileHash -Algorithm SHA256 -LiteralPath $backupPath
[pscustomobject]@{
    Path = $backupPath
    Bytes = (Get-Item -LiteralPath $backupPath).Length
    SHA256 = $hash.Hash
}
