# Run the four-position Kronos portfolio study from local historical prices.
param(
    [datetime]$Start = [datetime]'2026-01-01',
    [datetime]$End = (Get-Date).Date,
    [double]$Capital = 10000,
    [string]$Output,
    [ValidateSet('auto', 'cpu', 'cuda:0')][string]$Device = 'auto'
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$engine = Join-Path $root 'scripts\kronos_portfolio_backtest.py'
if (-not (Test-Path -LiteralPath $python)) { throw "Project Python not found: $python" }
if (-not (Test-Path -LiteralPath $engine)) { throw "Backtest engine not found: $engine" }
if ($Capital -le 0) { throw 'Capital must be positive.' }
if ($End -lt $Start) { throw 'End must be on or after Start.' }

$arguments = @($engine, '--start', $Start.ToString('yyyy-MM-dd'), '--end', $End.ToString('yyyy-MM-dd'), '--capital', $Capital.ToString([Globalization.CultureInfo]::InvariantCulture), '--device', $Device)
if ($Output) { $arguments += @('--output', $Output) }
$oldPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $root 'src'
    & $python -u @arguments
    $result = $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $oldPythonPath
}
exit $result
