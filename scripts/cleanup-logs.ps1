# Remove old timestamped logs while retaining the five most recent per family.
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$LogsDirectory = (Join-Path ([IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))) 'logs')
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $LogsDirectory -PathType Container)) {
    return
}

$policies = @(
    @{ Pattern = '^startup-refresh_\d{8}_\d{6}\.log$'; Days = 30 }
    @{ Pattern = '^workflow_milestone_\d{8}_\d{6}\.log$'; Days = 30 }
    @{ Pattern = '^workflow_update_plan_progress_\d{8}_\d{6}\.log$'; Days = 30 }
    @{ Pattern = '^debug_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.log$'; Days = 7 }
)

$files = @(Get-ChildItem -LiteralPath $LogsDirectory -File -Filter '*.log')
foreach ($policy in $policies) {
    $cutoff = (Get-Date).AddDays(-$policy.Days)
    $policyFiles = @($files | Where-Object { $_.Name -match $policy.Pattern } |
        Sort-Object -Property LastWriteTime, Name -Descending)

    foreach ($file in @($policyFiles | Select-Object -Skip 5 | Where-Object { $_.LastWriteTime -lt $cutoff })) {
        if ($PSCmdlet.ShouldProcess($file.FullName, 'Remove expired log')) {
            try {
                Remove-Item -LiteralPath $file.FullName -Force -ErrorAction Stop
            } catch {
                Write-Warning "Could not remove old log $($file.FullName): $_"
            }
        }
    }
}
