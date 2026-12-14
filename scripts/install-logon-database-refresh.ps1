# Install the quiet PowerShell worker in the current user's Startup folder.
[CmdletBinding(SupportsShouldProcess = $true)]
param()

$ErrorActionPreference = 'Stop'
$launcher = Join-Path $PSScriptRoot 'logon-database-refresh.ps1'
if (-not (Test-Path -LiteralPath $launcher)) { throw "Launcher not found: $launcher" }
$startup = [Environment]::GetFolderPath('Startup')
if (-not $startup) { throw 'Windows Startup folder could not be found.' }
$shortcutPath = Join-Path $startup 'ETF Screener Database Refresh.lnk'
if ($PSCmdlet.ShouldProcess($shortcutPath, 'Install logon database refresh')) {
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $shortcut.Arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $launcher
    $shortcut.WorkingDirectory = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    $shortcut.Save()
    Write-Host "Installed: $shortcutPath"
}
