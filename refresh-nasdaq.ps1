# Run a full manual Nasdaq refresh, then the configured Kronos scan on success.
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$configPath = Join-Path $projectRoot 'config\logon-refresh.json'
$launcher = Join-Path $projectRoot 'scripts\logon-database-refresh.ps1'

if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw "Database refresh launcher not found: $launcher"
}
$settings = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
$sources = @($settings.sources)
if ($sources.Count -ne 1 -or $sources[0] -ne 'nasdaq') {
    throw "This wrapper requires config/logon-refresh.json to select Nasdaq only."
}

& $launcher -Manual
$refreshExitCode = $LASTEXITCODE
if ($refreshExitCode -eq 6) {
    Write-Warning "Nasdaq data refreshed, but the Kronos scan or publication did not complete. See logs/logon-database-refresh.log."
} elseif ($refreshExitCode -ne 0) {
    Write-Warning "Nasdaq refresh stopped before completion (exit code $refreshExitCode). Saved ticker updates remain available; see logs/logon-database-refresh.log."
}
exit $refreshExitCode
