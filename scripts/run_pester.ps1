[CmdletBinding()]
param(
    [string]$TestPath,
    [version]$MinimumVersion = '5.0.0',
    [ValidateSet('None', 'Normal', 'Detailed', 'Diagnostic')]
    [string]$Verbosity = 'Detailed',
    [switch]$Help
)

$ErrorActionPreference = 'Stop'

if ($Help) {
    Write-Host @"
run_pester.ps1

Runs the repository's PowerShell tests with Pester 5 or newer.

Usage:
  .\scripts\run_pester.ps1
  .\scripts\run_pester.ps1 -Verbosity Normal
  .\scripts\run_pester.ps1 -TestPath tests\powershell\example.Tests.ps1

Install the prerequisite with: .\scripts\install-pester.ps1
"@
    exit 0
}

$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if ([string]::IsNullOrWhiteSpace($TestPath)) {
    $TestPath = Join-Path $repoRoot 'tests\powershell'
} elseif (-not [System.IO.Path]::IsPathRooted($TestPath)) {
    $TestPath = Join-Path $repoRoot $TestPath
}

if (-not (Test-Path -LiteralPath $TestPath)) {
    [Console]::Error.WriteLine("Pester test path not found: $TestPath")
    exit 2
}

$pesterModule = Get-Module Pester -ListAvailable |
    Where-Object { $_.Version -ge $MinimumVersion } |
    Sort-Object Version -Descending |
    Select-Object -First 1

if ($null -eq $pesterModule) {
    [Console]::Error.WriteLine("Pester $MinimumVersion or newer is required. Run: .\scripts\install-pester.ps1")
    exit 2
}

Import-Module $pesterModule.Path -Force

$configuration = New-PesterConfiguration
$configuration.Run.Path = $TestPath
$configuration.Run.PassThru = $true
$configuration.Output.Verbosity = $Verbosity
$result = Invoke-Pester -Configuration $configuration

if ($result.FailedCount -gt 0 -or $result.ErrorRecord.Count -gt 0) {
    exit 1
}

exit 0
