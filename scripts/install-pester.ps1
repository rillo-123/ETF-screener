[CmdletBinding()]
param(
    [version]$MinimumVersion = '5.0.0'
)

$ErrorActionPreference = 'Stop'

$installed = Get-Module Pester -ListAvailable |
    Where-Object { $_.Version -ge $MinimumVersion } |
    Sort-Object Version -Descending |
    Select-Object -First 1

if ($null -ne $installed) {
    Write-Host "Pester $($installed.Version) is already available at $($installed.Path)." -ForegroundColor Green
    exit 0
}

Write-Host "Installing Pester $MinimumVersion or newer for the current user..." -ForegroundColor Cyan
Install-Module Pester -Scope CurrentUser -MinimumVersion $MinimumVersion -Force -AllowClobber

$installed = Get-Module Pester -ListAvailable |
    Where-Object { $_.Version -ge $MinimumVersion } |
    Sort-Object Version -Descending |
    Select-Object -First 1

if ($null -eq $installed) {
    throw "Pester $MinimumVersion or newer was not available after installation."
}

Write-Host "Installed Pester $($installed.Version)." -ForegroundColor Green
