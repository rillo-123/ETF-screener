# Install the Issue-023 continuous runner at logon.
# Run this script with admin privileges: powershell -ExecutionPolicy Bypass -File setup-auto-refresh-task.ps1

$ErrorActionPreference = "Stop"

# Check if running as admin
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Error "This script must run as Administrator. Please right-click PowerShell and select 'Run as administrator'"
    exit 1
}

# Get project root
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $scriptDir "..\..\.."))
$refreshScript = Join-Path $scriptDir "auto-refresh.ps1"

if (-not (Test-Path $refreshScript)) {
    Write-Error "auto-refresh.ps1 not found at $refreshScript"
    exit 1
}

Write-Host "Setting up auto-refresh scheduled task..." -ForegroundColor Cyan

# Task details
$taskName = "ETF Screener Auto-Refresh"
$taskDescription = "Continuously refresh ETF universes and publish configured DSLX matches"
$taskPath = '\ETF Screener\'
$fullTaskPath = "{0}{1}" -f $taskPath, $taskName

# Get current user
$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

# Remove existing task if it exists
$existingTask = Get-ScheduledTask -TaskName $taskName -TaskPath $taskPath -ErrorAction SilentlyContinue
if ($existingTask) {
    Write-Host "Removing existing task: $fullTaskPath" -ForegroundColor Yellow
    Unregister-ScheduledTask -TaskName $taskName -TaskPath $taskPath -Confirm:$false | Out-Null
}

# Create the Task Scheduler folder when it does not already exist.
# The ScheduledTasks module has no Get-ScheduledTaskFolder cmdlet, so use the
# supported Task Scheduler COM API for folder management.
$scheduleService = New-Object -ComObject "Schedule.Service"
$scheduleService.Connect()
$rootTaskFolder = $scheduleService.GetFolder('\')
try {
    $null = $scheduleService.GetFolder($taskPath)
} catch {
    $null = $rootTaskFolder.CreateFolder($taskPath.Trim([char]92))
    Write-Host "[OK] Created task folder: $taskPath" -ForegroundColor Green
}

# Create task trigger (at logon)
$trigger = New-ScheduledTaskTrigger -AtLogOn

# Create task action (run PowerShell script)
$psArgs = "-ExecutionPolicy Bypass -NoProfile -WindowStyle Hidden -File `"{0}`"" -f $refreshScript
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $psArgs

# Create task settings
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -RunOnlyIfNetworkAvailable -ExecutionTimeLimit ([TimeSpan]::Zero)

# Register the task
try {
    Register-ScheduledTask `
        -TaskName $taskName `
        -TaskPath $taskPath `
        -Trigger $trigger `
        -Action $action `
        -Settings $settings `
        -Description $taskDescription `
        -User $currentUser `
        -RunLevel Highest `
        -Force | Out-Null
    
    Write-Host "[OK] Task created successfully" -ForegroundColor Green
    Write-Host "  Task Name: $fullTaskPath" -ForegroundColor White
    Write-Host "  Trigger: At logon for user $currentUser" -ForegroundColor White
    Write-Host "  Action: Run the continuous runner" -ForegroundColor White
    
} catch {
    Write-Error "Failed to create scheduled task: $_"
    exit 1
}

Write-Host ""
Write-Host "Auto-refresh is now enabled!" -ForegroundColor Green
Write-Host ""
Write-Host "Details:" -ForegroundColor Cyan
Write-Host "  [OK] Starts once at logon and prevents overlapping instances"
Write-Host "  [OK] Uses config\continuous_runner.json"
Write-Host "  [OK] Logs to: logs\continuous-runner.log"
Write-Host ""
Write-Host "To view the log:" -ForegroundColor Cyan
Write-Host "  Get-Content .\logs\continuous-runner.log -Tail 20"
Write-Host ""
Write-Host "To disable:" -ForegroundColor Cyan
Write-Host "  Unregister-ScheduledTask -TaskPath '\ETF Screener\' -TaskName 'ETF Screener Auto-Refresh' -Confirm:`$false"
Write-Host ""
