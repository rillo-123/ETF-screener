# Scan recent gainers for a further target touch using Kronos.
param(
    [double]$PastGainPct,
    [int]$PastDays,
    [double]$NextGainPct,
    [int]$NextDays
)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$scan = Join-Path $projectRoot 'scripts\run-kronos-scan.py'
$config = Join-Path $projectRoot 'config\kronos-follow-through.json'
$output = Join-Path $projectRoot 'data\kronos\follow-through-runs'
if (-not (Test-Path -LiteralPath $python)) { throw "Project Python not found: $python" }
if (-not (Test-Path -LiteralPath $scan)) { throw "Kronos scan script not found: $scan" }

$scanArgs = @('--config', $config, '--output-root', $output)
$culture = [Globalization.CultureInfo]::InvariantCulture
if ($PSBoundParameters.ContainsKey('PastGainPct')) {
    $scanArgs += @('--min-recent-gain-pct', $PastGainPct.ToString($culture))
}
if ($PSBoundParameters.ContainsKey('PastDays')) {
    $scanArgs += @('--recent-gain-days', $PastDays.ToString($culture))
}
if ($PSBoundParameters.ContainsKey('NextGainPct')) {
    $scanArgs += @('--profit-pct', $NextGainPct.ToString($culture))
}
if ($PSBoundParameters.ContainsKey('NextDays')) {
    $scanArgs += @('--days', $NextDays.ToString($culture))
}

$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    & $python -u $scan @scanArgs
    if ($LASTEXITCODE -ne 0) { throw "Kronos Follow-Through failed with exit code $LASTEXITCODE." }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
