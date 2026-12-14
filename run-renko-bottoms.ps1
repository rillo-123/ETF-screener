[CmdletBinding()]
param(
    [string[]]$Tickers,
    [double]$BrickPct = 2.0,
    [int]$RecentBars = 5,
    [int]$MaxBottomAgeDays = 10,
    [int]$MinUpBricks = 3,
    [int]$MaxBricksSinceBottom = 4,
    [int]$MinBounce = 2,
    [int]$Tolerance = 1,
    [switch]$Breakout,
    [string]$Output = 'data/renko-bottoms.csv'
)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$scan = Join-Path $projectRoot 'scripts\scan-renko-bottoms.py'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Project Python not found: $python"
}

$scanArgs = @($scan, '--brick-pct', $BrickPct.ToString([Globalization.CultureInfo]::InvariantCulture),
    '--recent-bars', $RecentBars, '--max-bottom-age-days', $MaxBottomAgeDays,
    '--min-up-bricks', $MinUpBricks, '--max-bricks-since-bottom', $MaxBricksSinceBottom,
    '--min-bounce', $MinBounce, '--tolerance', $Tolerance,
    '--output', $Output)
if ($Breakout) { $scanArgs += '--breakout' }
if ($Tickers) { $scanArgs += '--tickers'; $scanArgs += $Tickers }

Push-Location $projectRoot
try {
    & $python -u @scanArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Renko scan failed with exit code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}
