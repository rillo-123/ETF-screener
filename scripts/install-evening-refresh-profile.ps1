# Prepare market data overnight without starting a refresh at Windows logon.
[CmdletBinding(SupportsShouldProcess = $true)]
param()

$ErrorActionPreference = 'Stop'
$installer = Join-Path $PSScriptRoot 'install-idle-database-refresh.ps1'
$startup = [Environment]::GetFolderPath('Startup')
if (-not $startup) { throw 'Windows Startup folder could not be found.' }
$shortcut = Join-Path $startup 'ETF Screener Database Refresh.lnk'
$idleTask = 'ETF Screener Idle Database Refresh'
$continuousTask = 'ETF Screener Auto-Refresh'
$continuousPath = '\ETF Screener\'

# Register the overnight task before removing earlier automatic triggers.
& $installer -Wake -WhatIf:$WhatIfPreference
if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) {
    throw "Evening refresh task registration failed ($LASTEXITCODE)."
}
& $installer -Probe -WhatIf:$WhatIfPreference
if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) {
    throw "Nasdaq recovery probe registration failed ($LASTEXITCODE)."
}
if (Test-Path -LiteralPath $shortcut -PathType Leaf) {
    if ($PSCmdlet.ShouldProcess($shortcut, 'Remove logon refresh shortcut')) {
        Remove-Item -LiteralPath $shortcut -Force
    }
}
if (Get-ScheduledTask -TaskName $idleTask -ErrorAction SilentlyContinue) {
    if ($PSCmdlet.ShouldProcess($idleTask, 'Disable idle refresh task')) {
        Disable-ScheduledTask -TaskName $idleTask | Out-Null
    }
}
$runnerLookupErrors = @()
$runner = Get-ScheduledTask -TaskPath $continuousPath -TaskName $continuousTask `
    -ErrorAction SilentlyContinue -ErrorVariable runnerLookupErrors
if ($runnerLookupErrors -and $runnerLookupErrors[0].Exception.HResult -ne -2147024894) {
    throw "Cannot inspect the older continuous runner. Run this script in an Administrator PowerShell window. $($runnerLookupErrors[0])"
}
if ($runner -and $runner.State -ne 'Disabled') {
    if ($PSCmdlet.ShouldProcess($continuousTask, 'Disable logon continuous runner')) {
        try {
            Disable-ScheduledTask -TaskPath $continuousPath -TaskName $continuousTask | Out-Null
            if ($runner.State -eq 'Running') {
                Stop-ScheduledTask -TaskPath $continuousPath -TaskName $continuousTask
            }
        } catch {
            throw "Cannot disable the older continuous runner. Run this script in an Administrator PowerShell window. $_"
        }
    }
}
