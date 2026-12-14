param([DateTime]$StartedAt = (Get-Date))

$taskName = 'ETF Screener Evening Database Refresh'
$sources = @(
    @{ ProviderName = 'Microsoft-Windows-Power-Troubleshooter'; Id = 1 }
    @{ ProviderName = 'Microsoft-Windows-Kernel-Power'; Id = 507 }
)
$records = @(
    foreach ($source in $sources) {
        $filter = @{
            LogName = 'System'
            ProviderName = $source.ProviderName
            Id = $source.Id
            StartTime = $StartedAt.AddMinutes(-5)
            EndTime = $StartedAt.AddMinutes(1)
        }
        try {
            Get-WinEvent -FilterHashtable $filter -MaxEvents 3 -ErrorAction Stop
        } catch {
            if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') {
                Write-Warning "Wake event query failed for $($source.ProviderName): $_"
            }
        }
    }
)

if ($records.Count -eq 0) {
    Write-Output 'Wake evidence: no recent Windows resume event found. This run does not confirm a wake from sleep.'
    return
}

$namedTask = $false
foreach ($event in ($records | Sort-Object TimeCreated)) {
    $message = ([string]$event.Message -replace '\s+', ' ').Trim()
    Write-Output ("[{0:yyyy-MM-ddTHH:mm:sszzz}] Windows event {1}/{2} (record {3}): {4}" -f
        $event.TimeCreated, $event.ProviderName, $event.Id, $event.RecordId, $message)
    if ($event.Id -eq 1 -and $message -like "*$taskName*") {
        $namedTask = $true
    }
}
if ($namedTask) {
    Write-Output 'Wake evidence: Windows identified the evening refresh task as the wake source.'
} else {
    Write-Output 'Wake evidence: Windows recorded a recent resume, but did not identify the evening refresh task as its source.'
}
