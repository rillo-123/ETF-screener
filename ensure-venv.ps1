[CmdletBinding(PositionalBinding = $false)]
param(
    [switch]$ForceUpdate
)

# Idempotent venv activation and requirements check
# This script safely activates the virtual environment and ensures dependencies match requirements.txt
# 
# USAGE: Either of these two methods:
#   1. ensure-venv        (function from profile.ps1 - requires terminal restart to load)
#   2. . .\ensure-venv.ps1 (dot-source - works immediately)

$ErrorActionPreference = "Stop"

# Get the script directory and project root
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$projectRoot = $scriptDir
$venvDir = Join-Path $projectRoot ".venv"
$activateScript = Join-Path $venvDir "Scripts\Activate.ps1"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$requirementsFile = Join-Path $projectRoot "requirements.txt"
$profileScript = Join-Path $projectRoot "profile.ps1"
$pwshCheckFile = Join-Path $venvDir ".last_pwsh_check"
$pwshCheckWindowMinutes = 1440
$pwshWingetId = "Microsoft.PowerShell"

function Test-IsAdministrator {
    try {
        $currentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($currentIdentity)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

function Get-PwshInfo {
    $pwshCommand = Get-Command pwsh -ErrorAction SilentlyContinue
    if (-not $pwshCommand) {
        return [pscustomobject]@{
            IsInstalled = $false
            Path = $null
            Version = $null
            InstallType = "missing"
        }
    }

    $pwshPath = $pwshCommand.Source
    $pwshVersion = $null
    try {
        $versionText = (& $pwshPath -NoLogo -NoProfile -Command '$PSVersionTable.PSVersion.ToString()' 2>$null |
            Select-Object -First 1).Trim()
        if ($versionText) {
            $pwshVersion = [version]$versionText
        }
    } catch {
        $pwshVersion = $null
    }

    $installType = "other"
    $programFilesPath = [System.IO.Path]::GetFullPath($Env:ProgramFiles)
    $machinePwshRoot = Join-Path $programFilesPath "PowerShell"
    $windowsAppsRoot = Join-Path $programFilesPath "WindowsApps"
    $dotnetToolsRoot = [System.IO.Path]::GetFullPath((Join-Path $HOME ".dotnet\tools"))

    if ($pwshPath.StartsWith($dotnetToolsRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        $installType = "dotnet-tool"
    } elseif ($pwshPath.StartsWith($windowsAppsRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        $installType = "msix"
    } elseif ($pwshPath.StartsWith($machinePwshRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        $installType = "msi"
    }

    return [pscustomobject]@{
        IsInstalled = $true
        Path = $pwshPath
        Version = $pwshVersion
        InstallType = $installType
    }
}

function Get-LatestPwshVersionFromWinget {
    try {
        $searchOutput = winget search --id $pwshWingetId --exact --source winget --accept-source-agreements 2>&1
        foreach ($line in $searchOutput) {
            if ($line -match 'Microsoft\.PowerShell\s+([0-9][0-9A-Za-z\.\-]+)\s*$') {
                return [version]$matches[1]
            }
        }
    } catch {
        return $null
    }

    return $null
}

function Invoke-ExternalTool {
    param(
        [Parameter(Mandatory = $true)][string]$CommandPath,
        [string[]]$Arguments = @()
    )

    $output = @(& $CommandPath @Arguments 2>&1)
    $exitCode = if ($null -eq $LASTEXITCODE) { 0 } else { [int]$LASTEXITCODE }

    return [pscustomobject]@{
        ExitCode = $exitCode
        Output = $output
    }
}

function Invoke-WingetCli {
    param(
        [string[]]$Arguments = @(),
        [switch]$Elevate
    )

    $wingetCommand = Get-Command winget -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $wingetCommand) {
        return [pscustomobject]@{
            ExitCode = 127
            Output = @("winget is not available")
        }
    }

    if ($Elevate -and -not (Test-IsAdministrator)) {
        $stdoutFile = [System.IO.Path]::GetTempFileName()
        $stderrFile = [System.IO.Path]::GetTempFileName()
        try {
            $process = Start-Process -FilePath $wingetCommand.Source `
                -ArgumentList $Arguments `
                -Verb RunAs `
                -Wait `
                -PassThru `
                -WindowStyle Hidden `
                -RedirectStandardOutput $stdoutFile `
                -RedirectStandardError $stderrFile

            $output = @()
            if (Test-Path $stdoutFile) {
                $output += @(Get-Content $stdoutFile)
            }
            if (Test-Path $stderrFile) {
                $output += @(Get-Content $stderrFile)
            }

            return [pscustomobject]@{
                ExitCode = [int]$process.ExitCode
                Output = $output
            }
        } catch {
            return [pscustomobject]@{
                ExitCode = 1
                Output = @($_.Exception.Message)
            }
        } finally {
            Remove-Item -LiteralPath @($stdoutFile, $stderrFile) -Force -ErrorAction SilentlyContinue
        }
    }

    return Invoke-ExternalTool -CommandPath $wingetCommand.Source -Arguments $Arguments
}

function Update-PwshCheckStamp {
    New-Item -Path $pwshCheckFile -ItemType File -Force | Out-Null
}

function Ensure-PwshVersion {
    param([switch]$ForceUpdate)

    $skipPwshCheck = $false
    if (Test-Path $pwshCheckFile) {
        $lastPwshCheck = Get-Item $pwshCheckFile
        if (((Get-Date) - $lastPwshCheck.LastWriteTime).TotalMinutes -lt $pwshCheckWindowMinutes) {
            $skipPwshCheck = $true
        }
    }

    if ($skipPwshCheck -and -not $ForceUpdate) {
        Write-Host "OK: Skipping PowerShell version check (last check was < 24h ago)" -ForegroundColor Gray
        return
    }

    $pwshInfo = Get-PwshInfo

    try {
        if ($pwshInfo.InstallType -eq "dotnet-tool") {
            if (-not $ForceUpdate) {
                Write-Host "WARN: pwsh is installed as a .NET global tool; update it with: dotnet tool update --global PowerShell" -ForegroundColor Yellow
                return
            }

            $dotnetCommand = Get-Command dotnet -ErrorAction SilentlyContinue | Select-Object -First 1
            if (-not $dotnetCommand) {
                Write-Host "WARN: dotnet is not available; cannot update the pwsh global tool" -ForegroundColor Yellow
                return
            }

            Write-Host "Updating pwsh .NET global tool via dotnet..." -ForegroundColor Cyan
            $dotnetResult = Invoke-ExternalTool -CommandPath $dotnetCommand.Source -Arguments @(
                "tool",
                "update",
                "--global",
                "PowerShell"
            )
            if ($dotnetResult.Output.Count -gt 0) {
                $dotnetResult.Output | ForEach-Object { if ("$_".Trim()) { Write-Host "  $_" } }
            }

            if ($dotnetResult.ExitCode -eq 0) {
                Write-Host "OK: PowerShell update complete via dotnet global tool." -ForegroundColor Green
            } else {
                Write-Host "WARN: PowerShell update did not complete (dotnet exit code $($dotnetResult.ExitCode)); continuing with the current shell" -ForegroundColor Yellow
            }

            return
        }

        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Host "WARN: winget is not available; skipping PowerShell version check" -ForegroundColor Yellow
            return
        }

        $latestVersion = Get-LatestPwshVersionFromWinget
        if ($null -eq $latestVersion) {
            Write-Host "WARN: Could not determine the latest PowerShell version from winget" -ForegroundColor Yellow
            return
        }

        if (-not $ForceUpdate -and $pwshInfo.Version -and $pwshInfo.Version -ge $latestVersion) {
            Write-Host "OK: PowerShell $($pwshInfo.Version) is up to date" -ForegroundColor Green
            return
        }

        if ($pwshInfo.IsInstalled) {
            $detectedVersion = if ($pwshInfo.Version) { $pwshInfo.Version.ToString() } else { "unknown" }
            Write-Host "PowerShell $detectedVersion detected at $($pwshInfo.Path); latest is $latestVersion" -ForegroundColor Cyan
        } else {
            Write-Host "PowerShell (pwsh) is not installed; latest is $latestVersion" -ForegroundColor Cyan
        }

        switch ($pwshInfo.InstallType) {
            "other" {
                if ($pwshInfo.IsInstalled -and -not $ForceUpdate) {
                    Write-Host "WARN: pwsh is not in a standard winget-managed location; continuing without auto-update" -ForegroundColor Yellow
                    return
                }
            }
        }

        $wingetElevate = $false
        if ($pwshInfo.IsInstalled -and $pwshInfo.InstallType -eq "msi" -and -not (Test-IsAdministrator)) {
            if ($ForceUpdate) {
                Write-Host "ForceUpdate requested; prompting for elevation to update the machine-wide MSI install." -ForegroundColor Cyan
                $wingetElevate = $true
            } else {
                Write-Host "WARN: This pwsh install uses a machine-wide MSI path. Re-run an elevated shell to update it automatically." -ForegroundColor Yellow
                return
            }
        }

        $wingetArgs = @(
            if ($pwshInfo.IsInstalled) { "upgrade" } else { "install" }
            "--id", $pwshWingetId
            "--exact"
            "--source", "winget"
            "--accept-source-agreements"
            "--accept-package-agreements"
            if ($ForceUpdate) { "--force" }
            "--silent"
            "--disable-interactivity"
        )

        if (-not $pwshInfo.IsInstalled) {
            $wingetArgs += @("--scope", "user")
        }

        Write-Host "$(if ($pwshInfo.IsInstalled) { 'Updating' } else { 'Installing' }) PowerShell via winget..." -ForegroundColor Cyan
        $wingetResult = Invoke-WingetCli -Arguments $wingetArgs -Elevate:$wingetElevate
        if ($wingetResult.Output.Count -gt 0) {
            $wingetResult.Output | ForEach-Object { if ("$_".Trim()) { Write-Host "  $_" } }
        }
        if ($wingetResult.ExitCode -eq 0) {
            Write-Host "OK: PowerShell update complete. Start a new shell to use version $latestVersion." -ForegroundColor Green
        } else {
            Write-Host "WARN: PowerShell update did not complete (winget exit code $($wingetResult.ExitCode)); continuing with the current shell" -ForegroundColor Yellow
        }
    } finally {
        Update-PwshCheckStamp
    }
}

# Load profile if not already loaded (check for git prompt functions)
if (-not (Get-Command Get-GitBranch -ErrorAction SilentlyContinue)) {
    if (Test-Path $profileScript) {
        . $profileScript 2>$null | Out-Null
    }
}

# Check if venv exists, create if not
if (-not (Test-Path $venvDir)) {
    Write-Host "Creating virtual environment at $venvDir..." -ForegroundColor Cyan
    python -m venv $venvDir
    if (-not $?) {
        Write-Error "Failed to create virtual environment"
        exit 1
    }
    Write-Host "OK: Virtual environment created" -ForegroundColor Green
}

# Check if requirements.txt exists
if (-not (Test-Path $requirementsFile)) {
    Write-Error "requirements.txt not found at $requirementsFile"
    exit 1
}

Ensure-PwshVersion -ForceUpdate:$ForceUpdate

# Activate venv if not already activated
if (-not $env:VIRTUAL_ENV) {
    # Disable prompt modification from Activate.ps1 (profile.ps1 handles it)
    $env:VIRTUAL_ENV_DISABLE_PROMPT = $true
    & $activateScript
}
else {
    # If already active, ensure we don't let Activate.ps1 mangle the prompt 
    # if it's called again for some reason
    $env:VIRTUAL_ENV_DISABLE_PROMPT = $true
}

# Ensure prompt idempotency: if Activate.ps1 already hijacked the prompt,
# we need to restore the custom prompt from our profile.
if (Get-Command _OLD_VIRTUAL_PROMPT -ErrorAction SilentlyContinue) {
    # Activate.ps1 saves the old prompt in _OLD_VIRTUAL_PROMPT.
    # If we find this, it means Activate.ps1 modified the prompt 
    # despite our DISABLE_PROMPT attempts or in a previous run.
    Remove-Item Function:prompt -ErrorAction SilentlyContinue
    Remove-Item Function:_OLD_VIRTUAL_PROMPT -ErrorAction SilentlyContinue
    # Re-source profile to restore our clean prompt
    if (Test-Path $profileScript) { . $profileScript 2>$null | Out-Null }
}

# Clear the git prompt cache so it updates on next prompt
if (Get-Variable -Name GitPromptCache -Scope Global -ErrorAction SilentlyContinue) {
    Set-Variable -Name GitPromptCache -Value @{ 
        Path = $null
        Branch = $null
        Dirty = $null
        Timestamp = [datetime]::MinValue 
    } -Scope Global -Force
}

# Time-based skip for package checking: skip if checked in the last 60 minutes
$checkFile = Join-Path $venvDir ".last_pip_check"
$skipCheck = $false
if (Test-Path $checkFile) {
    $lastCheck = Get-Item $checkFile
    if (((Get-Date) - $lastCheck.LastWriteTime).TotalMinutes -lt 60) {
        $skipCheck = $true
    }
}

if ($skipCheck) {
    Write-Host "OK: Skipping package check (last check was < 60m ago)" -ForegroundColor Gray
    # Ensure profile is always re-sourced during activation to keep it idempotent
    if (Test-Path $profileScript) {
        . $profileScript 2>$null | Out-Null
    }
    return
}

# Check if pip is available
try {
    $pipVersion = & $venvPython -m pip --version 2>$null
    if (-not $?) {
        Write-Error "pip not found in virtual environment"
        exit 1
    }
} catch {
    Write-Error "Failed to run pip"
    exit 1
}

# Get current installed packages and their versions
$currentPackages = @{}
& $venvPython -m pip freeze | ForEach-Object {
    $parts = $_ -split '=='
    if ($parts.Count -eq 2) {
        $currentPackages[$parts[0].ToLower()] = $parts[1]
    }
}

# Parse requirements.txt
$requiredPackages = @{}
Get-Content $requirementsFile | Where-Object { $_ -match '^\w' -and $_ -notmatch '^\s*#' } | ForEach-Object {
    $line = $_.Trim()
    if ($line -match '([a-zA-Z0-9\-_.]+)\s*==\s*(.+)') {
        $requiredPackages[$matches[1].ToLower()] = $matches[2]
    }
}

# Check for mismatches
$mismatches = @()
$requiredPackages.GetEnumerator() | ForEach-Object {
    $pkgName = $_.Key
    $requiredVersion = $_.Value
    $currentVersion = $currentPackages[$pkgName]
    
    if ($null -eq $currentVersion) {
        $mismatches += "$pkgName==$requiredVersion (not installed)"
    } elseif ($currentVersion -ne $requiredVersion) {
        $mismatches += "$pkgName (installed: $currentVersion, required: $requiredVersion)"
    }
}

# Install/upgrade if needed
if ($mismatches.Count -gt 0) {
    Write-Host "Installing/updating packages..." -ForegroundColor Cyan
    & $venvPython -m pip install -r $requirementsFile
    
    if (-not $?) {
        Write-Error "Failed to install packages from requirements.txt"
        exit 1
    }
    Write-Host "OK: Packages updated" -ForegroundColor Green
} else {
    Write-Host "OK: All packages up to date" -ForegroundColor Green
}

# Install the package in editable mode (activates entry points)
Write-Host "Installing package in editable mode..." -ForegroundColor Cyan
Push-Location $projectRoot
try {
    $output = & $venvPython -m pip install -e . 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Host "OK: Package entry points registered" -ForegroundColor Green
    } else {
        # Don't fail - editable install is optional, user can still run commands
        Write-Host "WARN: Package install had warnings (non-critical)" -ForegroundColor Yellow
    }
} finally {
    Pop-Location
}

# Update the timestamp for the next check
New-Item -Path $checkFile -ItemType File -Force | Out-Null
Write-Host "OK: Package check complete (next check in 60m)" -ForegroundColor Green
