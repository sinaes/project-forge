param(
    [Parameter(Mandatory = $true)]
    [string]$BackupPath,
    [switch]$ConfirmRestore
)

$ErrorActionPreference = "Stop"
if (-not $ConfirmRestore) {
    throw "Restore replaces database objects. Re-run with -ConfirmRestore."
}
if (-not $env:DATABASE_URL) {
    throw "Set DATABASE_URL before restoring a backup."
}
if (-not (Test-Path -LiteralPath $BackupPath -PathType Leaf)) {
    throw "Backup file does not exist: $BackupPath"
}

$databaseUrl = $env:DATABASE_URL -replace "^postgresql\+psycopg://", "postgresql://"
& pg_restore `
    --clean `
    --if-exists `
    --no-owner `
    --exit-on-error `
    --dbname=$databaseUrl `
    $BackupPath
if ($LASTEXITCODE -ne 0) {
    throw "pg_restore failed with exit code $LASTEXITCODE"
}
