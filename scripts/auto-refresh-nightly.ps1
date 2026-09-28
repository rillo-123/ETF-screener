# Run exactly one configured Issue-023 refresh-and-screen cycle.
$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $scriptDir ".."))
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$config = Join-Path $projectRoot "config\continuous_runner.json"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtual-environment Python not found at $python"
}

Set-Location -LiteralPath $projectRoot
$env:PYTHONPATH = Join-Path $projectRoot "src"
& $python -m ETF_screener.continuous_runner --config $config --once
exit $LASTEXITCODE
