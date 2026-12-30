# Collect read-only Windows evidence for overnight refresh and USB drive interruptions.
[CmdletBinding()]
param(
    [ValidateRange(1, 14)][int]$Days = 3,
    [ValidatePattern('^[A-Za-z]$')][string]$DriveLetter = 'F'
)

$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Open PowerShell as Administrator, then run this script again.'
}

$diagnosticsRoot = Join-Path $PSScriptRoot 'logs\usb-refresh-diagnostics'
$output = Join-Path $diagnosticsRoot (Get-Date -Format 'yyyyMMdd-HHmmss')
New-Item -ItemType Directory -Path $output -Force | Out-Null
$report = Join-Path $output 'summary.txt'
$since = (Get-Date).AddDays(-$Days)

function Add-Report([string]$title, [object]$value) {
    Add-Content -LiteralPath $report -Value "`r`n=== $title ==="
    Add-Content -LiteralPath $report -Value ([string]$value)
}

function Save-Events([string]$logName, [string]$fileName, [int[]]$ids) {
    try {
        $filter = @{ LogName = $logName; StartTime = $since }
        if ($ids.Count) { $filter.Id = $ids }
        $events = @(Get-WinEvent -FilterHashtable $filter -ErrorAction Stop |
            Select-Object TimeCreated, ProviderName, Id, LevelDisplayName,
                @{ Name = 'Message'; Expression = { [string]$_.Message -replace '\s+', ' ' } })
        if ($events.Count) {
            $events | Export-Csv -LiteralPath (Join-Path $output $fileName) -NoTypeInformation -Encoding UTF8
        }
        Add-Report $logName "$($events.Count) matching events; file: $fileName"
    } catch {
        if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') {
            Add-Report $logName 'No matching events.'
        } else {
            Add-Report $logName "Could not read log: $_"
        }
    }
}

Set-Content -LiteralPath $report -Value "Collected: $(Get-Date -Format o)`r`nSince: $($since.ToString('o'))`r`nDrive: $DriveLetter`:"
try {
    $partition = Get-Partition -DriveLetter $DriveLetter
    $disk = $partition | Get-Disk | Select-Object Number, FriendlyName, BusType, OperationalStatus, HealthStatus
    Add-Report 'External disk' ($disk | Format-List | Out-String)
    Add-Report 'Volume' (Get-Volume -DriveLetter $DriveLetter | Select-Object DriveLetter, FileSystem, HealthStatus, OperationalStatus | Format-List | Out-String)
} catch {
    Add-Report 'External disk' "Could not identify $DriveLetter`: $_"
}

foreach ($name in @('lastwake', 'waketimers', 'requests')) {
    $result = & powercfg.exe "/$name" 2>&1 | Out-String
    Add-Report "powercfg /$name (exit $LASTEXITCODE)" $result
}
$power = & powercfg.exe /query SCHEME_CURRENT 2>&1 | Out-String
$usb = [regex]::Match($power, '(?s)Subgroup GUID: [^\r\n]+\(USB settings\).*?(?=\r?\n\s*Subgroup GUID:|\z)')
Add-Report 'Active USB power settings' $(if ($usb.Success) { $usb.Value } else { 'USB settings not found in powercfg output.' })

$sleepStudy = Join-Path $output 'sleepstudy.html'
$sleepOutput = & powercfg.exe /sleepstudy /output $sleepStudy /duration $Days 2>&1 | Out-String
Add-Report "powercfg /sleepstudy (exit $LASTEXITCODE)" $sleepOutput

try {
    $task = & schtasks.exe /Query /TN 'Stock Screener Evening Database Refresh' /V /FO LIST 2>&1 | Out-String
    Add-Report "Scheduled refresh task (exit $LASTEXITCODE)" $task
} catch {
    Add-Report 'Scheduled refresh task' "Could not query task: $_"
}

$providers = @(
    'disk', 'Microsoft-Windows-Kernel-Power', 'Microsoft-Windows-Power-Troubleshooter',
    'Microsoft-Windows-Kernel-PnP', 'Microsoft-Windows-HAL', 'Ntfs', 'volmgr',
    'storahci', 'stornvme', 'googledrivefs32452'
)
try {
    $systemEvents = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; StartTime = $since } -ErrorAction Stop |
        Where-Object { $_.ProviderName -in $providers -or $_.ProviderName -like '*USB*' } |
        Select-Object TimeCreated, ProviderName, Id, LevelDisplayName,
            @{ Name = 'Message'; Expression = { [string]$_.Message -replace '\s+', ' ' } })
    $systemEvents | Export-Csv -LiteralPath (Join-Path $output 'system-events.csv') -NoTypeInformation -Encoding UTF8
    Add-Report 'System events' "$($systemEvents.Count) matching events; file: system-events.csv"
} catch {
    Add-Report 'System events' "Could not read log: $_"
}
Save-Events 'Microsoft-Windows-StorageVolume/Operational' 'volume-events.csv' @(1001, 1002)
Save-Events 'Microsoft-Windows-Storage-ClassPnP/Operational' 'storage-errors.csv' @(501, 502, 503, 504, 505, 506)

Copy-Item -LiteralPath $report -Destination (Join-Path $diagnosticsRoot 'latest-report.txt') -Force
Set-Content -LiteralPath (Join-Path $diagnosticsRoot 'latest-run.txt') -Value $output
Write-Host "Diagnostics saved to: $output"
Write-Host "Latest report: $(Join-Path $diagnosticsRoot 'latest-report.txt')"
