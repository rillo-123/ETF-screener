# Quiet ETF database refresh that runs at logon.
# Intended to be launched from the Windows Startup folder.

$ErrorActionPreference = "SilentlyContinue"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $scriptDir ".."))
$logDir = Join-Path $projectRoot "logs"
$logFile = Join-Path $logDir "startup-refresh.log"
$runStamp = Get-Date -Format "yyyyMMdd_HHmmss"
$runLogFile = Join-Path $logDir "startup-refresh_$runStamp.log"
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$config = Join-Path $projectRoot "config\continuous_runner.json"

if (-not (Test-Path $logDir)) {
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
}

try {
    [System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = "BelowNormal"
} catch {
    # If priority adjustment is not available, keep going quietly.
}

$mutexName = "Local\ETF_Screener_Startup_Refresh"
$createdNew = $false
$mutex = New-Object System.Threading.Mutex($true, $mutexName, [ref]$createdNew)
if (-not $createdNew) {
    if ($logFile) {
        try {
            Write-LogLine "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Another startup refresh is already running; exiting"
        } catch {
            # Ignore logging failures during duplicate start-up.
        }
    }
    $mutex.Dispose()
    return
}

function Write-LogLine {
    param([string]$Message)
    $Message | Out-File -FilePath $logFile -Append -Encoding utf8
    $Message | Out-File -FilePath $runLogFile -Append -Encoding utf8
}

try {
    & (Join-Path $scriptDir 'cleanup-logs.ps1')
} catch {
    Write-Warning "Log cleanup failed: $_"
}

function Invoke-LoggedCommand {
    param(
        [scriptblock]$Command
    )

    & $Command 2>&1 | ForEach-Object {
        $line = $_.ToString()
        Write-LogLine $line
    }

    return $LASTEXITCODE
}

$timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"[$timestamp] Starting startup refresh..." | Out-File -FilePath $logFile -Encoding utf8
"[$timestamp] Starting startup refresh..." | Out-File -FilePath $runLogFile -Encoding utf8
$timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
Write-LogLine "[$timestamp] Startup worker launched"
Write-LogLine "[$timestamp] Log file: $runLogFile"

$exitCode = 0
try {
    if (-not (Test-Path -LiteralPath $python)) {
        throw "Virtual-environment Python not found at $python"
    }
    if (-not (Test-Path -LiteralPath $config)) {
        throw "Continuous-runner configuration not found at $config"
    }

    $timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Write-LogLine "[$timestamp] Preparing configured refresh cycle"
    Write-LogLine "[$timestamp] Configuration: $config"

    $refreshExitCode = Invoke-LoggedCommand -Command {
        Set-Location -LiteralPath $projectRoot
        $env:PYTHONPATH = Join-Path $projectRoot "src"
        & $python -m ETF_screener.continuous_runner --config $config --once
    }

    if ($refreshExitCode -eq 0) {
        Write-LogLine "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Market refresh completed successfully"
        Write-LogLine "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] [OK] Startup refresh completed"
        $exitCode = 0
    } else {
        throw "Refresh command failed"
    }
} catch {
    Write-LogLine "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Startup refresh failed"
    Write-LogLine "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] [ERROR] $_"
    $exitCode = 1
} finally {
    try {
        $mutex.ReleaseMutex() | Out-Null
        $mutex.Dispose()
    } catch {
        # Ignore shutdown cleanup issues.
    }
}

Write-LogLine "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Exiting startup refresh process"
exit $exitCode
