# Test the external price drive before starting a refresh.
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "Project Python not found: $python" }
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    & $python -m ETF_screener.storage_probe
    if ($LASTEXITCODE -ne 0) { throw "USB storage check failed with exit code $LASTEXITCODE." }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
