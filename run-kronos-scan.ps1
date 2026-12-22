# Run the configured Kronos scan using this repository's virtual environment.
param(
    [string]$PublishRun,
    [switch]$MigrateArchive,
    [switch]$DryRun,
    [switch]$RemoveArchived,
    [bool]$Enabled,
    [ValidateSet('nasdaq', 'sweden', 'xetra')][string]$Universe,
    [int]$MaxStocks,
    [int]$MaxCsvTickers,
    [bool]$RankByRawScore,
    [double]$MinTurnover,
    [double]$MinPrice,
    [double]$MaxPrice,
    [double]$MinVolumeRatio,
    [double]$MaxDrawdownPct,
    [double]$Min20dReturnPct,
    [double]$Max20dReturnPct,
    [double]$MinRangePct,
    [double]$ProfitPct,
    [int]$Days,
    [int]$Paths,
    [double]$MinProbabilityOfProfitPct,
    [int]$Lookback,
    [int]$Seed,
    [ValidateSet('auto', 'cpu', 'cuda:0')][string]$Device,
    [bool]$AutoCalibration,
    [string]$DslxFile
)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$scan = Join-Path $projectRoot 'scripts\run-kronos-scan.py'

if (-not (Test-Path -LiteralPath $python)) {
    throw "Project Python not found: $python"
}
if (-not (Test-Path -LiteralPath $scan)) {
    throw "Kronos scan script not found: $scan"
}

$previousPythonPath = $env:PYTHONPATH
$scanArgs = @()
if ($PublishRun) { $scanArgs += @('--publish-run', $PublishRun) }
if ($MigrateArchive) { $scanArgs += '--migrate-archive' }
if ($DryRun) { $scanArgs += '--dry-run' }
if ($RemoveArchived) { $scanArgs += '--remove-archived' }
$valueFlags = [ordered]@{
    Universe = 'universe'
    MaxStocks = 'max-stocks'
    MaxCsvTickers = 'max-csv-tickers'
    MinTurnover = 'min-turnover'
    MinPrice = 'min-price'
    MaxPrice = 'max-price'
    MinVolumeRatio = 'min-volume-ratio'
    MaxDrawdownPct = 'max-drawdown-pct'
    Min20dReturnPct = 'min-20d-return-pct'
    Max20dReturnPct = 'max-20d-return-pct'
    MinRangePct = 'min-range-pct'
    ProfitPct = 'profit-pct'
    Days = 'days'
    Paths = 'paths'
    MinProbabilityOfProfitPct = 'min-probability-of-profit-pct'
    Lookback = 'lookback'
    Seed = 'seed'
    Device = 'device'
    DslxFile = 'dslx-file'
}
$booleanFlags = [ordered]@{
    Enabled = 'enabled'
    RankByRawScore = 'rank-by-raw-score'
    AutoCalibration = 'auto-calibration'
}
$labelParts = @()
$culture = [Globalization.CultureInfo]::InvariantCulture
foreach ($entry in $valueFlags.GetEnumerator()) {
    if (-not $PSBoundParameters.ContainsKey($entry.Key)) { continue }
    $value = $PSBoundParameters[$entry.Key]
    $text = if ($value -is [double]) { $value.ToString($culture) } else { [string]$value }
    $scanArgs += @("--$($entry.Value)", $text)
    $safeValue = if ($text) { $text.Replace('.', 'p') -replace '[^a-zA-Z0-9]+', '-' } else { 'none' }
    $labelParts += "$($entry.Value)-$($safeValue.Trim('-').ToLowerInvariant())"
}
foreach ($entry in $booleanFlags.GetEnumerator()) {
    if (-not $PSBoundParameters.ContainsKey($entry.Key)) { continue }
    $value = [bool]$PSBoundParameters[$entry.Key]
    $scanArgs += if ($value) { "--$($entry.Value)" } else { "--no-$($entry.Value)" }
    $labelParts += "$($entry.Value)-$($value.ToString().ToLowerInvariant())"
}
if ($labelParts.Count) {
    $label = $labelParts -join '-'
    if ($label.Length -gt 180) {
        $sha = [Security.Cryptography.SHA256]::Create()
        try {
            $bytes = [Text.Encoding]::UTF8.GetBytes($label)
            $digest = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '').Substring(0, 8).ToLowerInvariant()
        } finally {
            $sha.Dispose()
        }
        $label = $label.Substring(0, 170).TrimEnd('-') + '-' + $digest
    }
    $scanArgs += @('--label', $label)
}
try {
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    & $python -u $scan @scanArgs
    $scanExitCode = $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
if ($scanExitCode -eq 7) {
    Write-Warning 'Kronos finished scoring, but a published CSV is open and could not be replaced. Close it and use -PublishRun to retry without rescoring.'
} elseif ($scanExitCode -ne 0) {
    Write-Warning "Kronos scan stopped with exit code $scanExitCode. See the message above for details."
}
exit $scanExitCode
