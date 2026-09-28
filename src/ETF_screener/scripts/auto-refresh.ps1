# Launch the approved Issue-023 continuous refresh and DSLX runner.
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $scriptDir "..\..\.."))
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$config = Join-Path $projectRoot "config\continuous_runner.json"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtual-environment Python not found at $python"
}
if (-not (Test-Path -LiteralPath $config)) {
    throw "Continuous-runner configuration not found at $config"
}
Set-Location -LiteralPath $projectRoot
$env:PYTHONPATH = Join-Path $projectRoot "src"
& $python -m ETF_screener.continuous_runner --config $config --continuous
exit $LASTEXITCODE
