# One incremental refresh of the markets selected in config/logon-refresh.json.
param([switch]$Idle, [switch]$Manual, [switch]$Evening, [switch]$Probe)

$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$worker = Join-Path $PSScriptRoot 'refresh-databases.py'
$logDir = Join-Path $projectRoot 'logs'
$logName = if ($Evening) { 'evening-database-refresh.log' }
    elseif ($Probe) { 'nasdaq-recovery-probe.log' }
    elseif ($Idle) { 'idle-database-refresh.log' }
    else { 'logon-database-refresh.log' }
$logFile = Join-Path $logDir $logName
New-Item -ItemType Directory -Path $logDir -Force | Out-Null

if ($Probe -and ($Idle -or $Manual -or $Evening)) {
    throw 'Probe mode cannot be combined with another refresh mode.'
}

$startedAt = Get-Date
if ($Evening) {
    Set-Content -LiteralPath $logFile -Value "[$($startedAt.ToString('o'))] Evening database refresh task started."
    try {
        & (Join-Path $PSScriptRoot 'get-refresh-wake-evidence.ps1') -StartedAt $startedAt 3>&1 |
            ForEach-Object { Add-Content -LiteralPath $logFile -Value $_.ToString() }
    } catch {
        Add-Content -LiteralPath $logFile -Value "Wake evidence unavailable: $_"
    }
}

$mutex = New-Object Threading.Mutex($false, 'Local\ETF_Screener_Database_Refresh')
if ($Evening) {
    try {
        try {
            $acquired = $mutex.WaitOne(0)
        } catch [System.Threading.AbandonedMutexException] {
            $acquired = $true
            Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format o)] Previous refresh ended unexpectedly. Continuing with its released lock."
        }
        if (-not $acquired) {
            Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format o)] Another refresh is running. Waiting up to 3 hours."
            try {
                $acquired = $mutex.WaitOne([TimeSpan]::FromHours(3))
            } catch [System.Threading.AbandonedMutexException] {
                $acquired = $true
                Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format o)] Previous refresh ended unexpectedly. Continuing with its released lock."
            }
            if (-not $acquired) {
                Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format o)] Timed out waiting for the active refresh. No overlapping refresh was started."
                exit 1
            }
            Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format o)] Active refresh ended. Checking for any remaining market sessions."
        }
    } catch {
        Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format o)] Failed while waiting for the refresh lock: $_"
        exit 1
    } finally {
        if (-not $acquired) { $mutex.Dispose() }
    }
} else {
    $acquired = $mutex.WaitOne(0)
}
if (-not $acquired) {
    Write-Host "Another database refresh is running; skipped."
    $mutex.Dispose()
    exit 0
}

$exitCode = 1
$logStarted = $Evening.IsPresent
$previousYahooDiagnostics = $env:STOCK_SCREENER_YAHOO_DIAGNOSTICS
try {
    if ($Probe) {
        Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] Checking Nasdaq provider recovery."
        $logStarted = $true
    } elseif (-not ($Idle -or $Evening)) {
        try {
            & (Join-Path $PSScriptRoot 'cleanup-logs.ps1')
        } catch {
            Write-Warning "Log cleanup failed: $_"
        }
        Set-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] Starting database refresh."
        $logStarted = $true
    }
    if (-not (Test-Path -LiteralPath $python)) { throw "Python not found: $python" }
    if (-not (Test-Path -LiteralPath $worker)) { throw "Worker not found: $worker" }
    Set-Location -LiteralPath $projectRoot
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    $env:STOCK_SCREENER_YAHOO_REQUEST_INTERVAL = '2.0'
    $env:STOCK_SCREENER_YAHOO_DIAGNOSTICS = '1'
    if ($logStarted) {
        try {
            $networkAvailable = [System.Net.NetworkInformation.NetworkInterface]::GetIsNetworkAvailable()
            Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format o)] Network interface available at start: $networkAvailable"
        } catch {
            Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format o)] Network state check failed: $_"
        }
    }
    # Native tools may write progress to stderr without failing the run.
    $workerArgs = @()
    if ($Idle) { $workerArgs += '--idle' }
    if ($Manual) { $workerArgs += '--manual' }
    if ($Manual) {
        $workerArgs += '--progress-events'
        Write-Host 'Starting full Nasdaq refresh. Progress will appear below.'
        Write-Progress -Id 1 -Activity 'Nasdaq refresh' -Status 'Preparing ticker queue' -PercentComplete 0
    }
    if ($Evening) { $workerArgs += '--complete' }
    if ($Evening) { $workerArgs += '--wait-ready' }
    if ($Probe) { $workerArgs += '--probe' }
    $script:nasdaqRefreshed = $false
    $ErrorActionPreference = 'Continue'
    $storageRecoveryLimit = if ($Evening -or $Probe -or $Manual) {
        [TimeSpan]::FromHours(2)
    } else {
        [TimeSpan]::Zero
    }
    $storageRecoveryStartedAt = $null
    $storageRetry = 0
    do {
        & $python -u $worker @workerArgs 2>&1 | ForEach-Object {
        $line = $_.ToString()
        if ($line -match '^Refreshing nasdaq from yfinance ') {
            $script:nasdaqRefreshed = $true
        }
        if ($Manual -and $line.StartsWith('REFRESH_PROGRESS ')) {
            $snapshot = $line.Substring('REFRESH_PROGRESS '.Length) | ConvertFrom-Json
            $percent = [Math]::Min(100, [Math]::Max(0, [int][Math]::Round($snapshot.pct)))
            $status = if ($null -ne $snapshot.completed) {
                '{0}/{1} tickers processed; {2} failed' -f $snapshot.completed, $snapshot.total, $snapshot.failed
            } else {
                '{0}: {1}' -f $snapshot.phase, $snapshot.detail
            }
            Write-Progress -Id 1 -Activity 'Nasdaq refresh' -Status $status -PercentComplete $percent
            if ($null -ne $snapshot.completed) {
                Write-Host $status
            }
        } elseif ($Manual -and $line -match '^Refreshing nasdaq from yfinance ') {
            Write-Host $line
        } elseif ($Manual -and $line.StartsWith('{"source":')) {
            $summary = $line | ConvertFrom-Json
            Write-Host ('Nasdaq refresh: {0} updated, {1} failed, {2} remaining, {3} deferred missing data.' -f `
                $summary.result.refreshed, $summary.result.failed, `
                $summary.result.remaining_tickers, $summary.result.deferred_missing)
        } elseif ($Manual -and $line -match 'refresh failed:|Provider returned no data for') {
            Write-Warning $line
        }
        if (-not $logStarted) {
            Set-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] Starting idle database refresh."
            $logStarted = $true
        }
        Add-Content -LiteralPath $logFile -Value $line
        }
        $workerExitCode = $LASTEXITCODE
        if ($workerExitCode -ne 5 -or $storageRecoveryLimit -eq [TimeSpan]::Zero) { break }
        if ($null -eq $storageRecoveryStartedAt) { $storageRecoveryStartedAt = Get-Date }
        $remaining = $storageRecoveryLimit - ((Get-Date) - $storageRecoveryStartedAt)
        if ($remaining.TotalSeconds -le 0) {
            Add-Content -LiteralPath $logFile -Value `
                "[$(Get-Date -Format s)] External storage recovery timed out after $storageRetry retries."
            break
        }
        $delay = [int][Math]::Min(
            $remaining.TotalSeconds,
            [Math]::Min(300, 10 * [Math]::Pow(2, [Math]::Min($storageRetry, 5)))
        )
        $storageRetry++
        $retryMessage = "External storage interrupted the refresh; retry $storageRetry in $delay seconds (2-hour recovery window)."
        Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] $retryMessage"
        if ($Manual) { Write-Host $retryMessage }
        Start-Sleep -Seconds $delay
    } while ($true)
    if ($storageRetry -gt 0 -and $workerExitCode -eq 0) {
        Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] External storage recovered after $storageRetry retries."
    }
    if ($Manual) { Write-Progress -Id 1 -Activity 'Nasdaq refresh' -Completed }
    $partialBatch = $workerExitCode -eq 3
    $probeDeferred = $Probe -and $workerExitCode -eq 4
    $exitCode = if ($partialBatch -or $probeDeferred) { 0 } else { $workerExitCode }
    if ($partialBatch) {
        Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] Request budget reached; remaining Nasdaq tickers will be checked in a later run."
    }
    if ($Evening -and $workerExitCode -eq 4) {
        Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] Yahoo was not ready after wake; full refresh and Kronos scan were deferred."
    }
    if ($nasdaqRefreshed -and $exitCode -eq 0 -and -not ($partialBatch -or $probeDeferred)) {
        $scanConfig = Join-Path $projectRoot 'config\kronos-scan.json'
        if (Test-Path -LiteralPath $scanConfig) {
            $scanSettings = Get-Content -LiteralPath $scanConfig -Raw | ConvertFrom-Json
            if ($scanSettings.enabled -and $scanSettings.universe -eq 'nasdaq') {
                Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] Starting configured Kronos Nasdaq scan."
                if ($Manual) {
                    Write-Host 'Nasdaq refresh complete. Starting Kronos scan.'
                    Write-Progress -Id 2 -Activity 'Kronos scan' -Status 'Starting' -PercentComplete 0
                }
                & $python -u (Join-Path $PSScriptRoot 'run-kronos-scan.py') --config $scanConfig 2>&1 |
                    ForEach-Object {
                        $line = $_.ToString()
                        Add-Content -LiteralPath $logFile -Value $line
                        if ($Manual -and $line -match '^KRONOS_PROGRESS (screening|scoring) (\d+)/(\d+)$') {
                            $phase = $Matches[1]
                            $done = [int]$Matches[2]
                            $total = [int]$Matches[3]
                            $base = if ($phase -eq 'scoring') { 50 } else { 0 }
                            $percent = $base + [int](50 * $done / [Math]::Max(1, $total))
                            Write-Progress -Id 2 -Activity 'Kronos scan' `
                                -Status ("{0}: {1}/{2}" -f $phase, $done, $total) `
                                -PercentComplete $percent
                        } elseif ($Manual -and $line -match '^Published \d+ rows') {
                            Write-Host $line
                        }
                    }
                $scanExitCode = $LASTEXITCODE
                $exitCode = if ($scanExitCode -eq 0) { 0 } else { 6 }
                if ($scanExitCode -ne 0) {
                    Add-Content -LiteralPath $logFile -Value `
                        "[$(Get-Date -Format s)] Nasdaq refresh completed; Kronos scan or publication failed with exit code $scanExitCode."
                }
                if ($Manual) {
                    Write-Progress -Id 2 -Activity 'Kronos scan' -Completed
                    if ($scanExitCode -ne 0) { Write-Warning "Kronos scan or publication failed with exit code $scanExitCode." }
                }
            }
        }
    }
    if (($Evening -or $Probe) -and $exitCode -eq 0 -and -not ($partialBatch -or $probeDeferred)) {
        Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] Running the configured Nasdaq screen and publishing current matches."
        & $python -u -m ETF_screener.continuous_runner --config (Join-Path $projectRoot 'config\continuous_runner.json') --once --skip-refresh 2>&1 |
            ForEach-Object { Add-Content -LiteralPath $logFile -Value $_.ToString() }
        $exitCode = $LASTEXITCODE
    }
    if ($logStarted -or $exitCode -ne 0) {
        Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] Finished with exit code $exitCode."
    }
} catch {
    $exitCode = 1
    Add-Content -LiteralPath $logFile -Value "[$(Get-Date -Format s)] Failed: $_"
    if ($Manual) { Write-Warning "Refresh failed: $_" }
} finally {
    $env:STOCK_SCREENER_YAHOO_DIAGNOSTICS = $previousYahooDiagnostics
    if ($Manual) {
        Write-Progress -Id 1 -Activity 'Nasdaq refresh' -Completed
        Write-Progress -Id 2 -Activity 'Kronos scan' -Completed
    }
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
exit $exitCode
