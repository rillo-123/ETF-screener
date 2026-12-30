$ErrorActionPreference = 'Stop'

BeforeAll {
    $repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $pwsh = (Get-Command pwsh -ErrorAction Stop).Source

    function Invoke-RepoScript {
        param(
            [Parameter(Mandatory = $true)][string]$RelativePath,
            [string[]]$Arguments = @(),
            [string]$WorkingDirectory = $TestDrive
        )

        $path = Join-Path $repoRoot $RelativePath
        $stdoutFile = [System.IO.Path]::GetTempFileName()
        $stderrFile = [System.IO.Path]::GetTempFileName()
        try {
            $processArgs = @('-NoProfile', '-File', $path) + $Arguments
            $process = Start-Process -FilePath $pwsh -ArgumentList $processArgs `
                -WorkingDirectory $WorkingDirectory -Wait -PassThru -NoNewWindow `
                -RedirectStandardOutput $stdoutFile -RedirectStandardError $stderrFile
            return [pscustomobject]@{
                ExitCode = $process.ExitCode
                Output = ((Get-Content -LiteralPath $stdoutFile -Raw -ErrorAction SilentlyContinue) +
                    (Get-Content -LiteralPath $stderrFile -Raw -ErrorAction SilentlyContinue))
            }
        }
        finally {
            Remove-Item -LiteralPath $stdoutFile, $stderrFile -Force -ErrorAction SilentlyContinue
        }
    }
}

Describe 'dedicated Pester runner' {
    It 'provides help without loading or running the suite' {
        $result = Invoke-RepoScript -RelativePath 'scripts\run_pester.ps1' -Arguments @('-Help')

        $result.ExitCode | Should -Be 0
        $result.Output | Should -Match 'Pester 5 or newer'
        $result.Output | Should -Match 'install-pester\.ps1'
    }

    It 'reports a missing test path with a nonzero exit code' {
        $missingPath = Join-Path $TestDrive 'missing.Tests.ps1'
        $result = Invoke-RepoScript -RelativePath 'scripts\run_pester.ps1' `
            -Arguments @('-TestPath', $missingPath)

        $result.ExitCode | Should -Be 2
        $result.Output | Should -Match 'Pester test path not found'
    }

    It 'reports an unavailable required Pester version with an install command' {
        $result = Invoke-RepoScript -RelativePath 'scripts\run_pester.ps1' `
            -Arguments @('-MinimumVersion', '99.0.0')

        $result.ExitCode | Should -Be 2
        $result.Output | Should -Match 'Pester 99\.0\.0 or newer is required'
        $result.Output | Should -Match 'install-pester\.ps1'
    }

    It 'propagates a failing test and names it in the output' {
        $failingTest = Join-Path $TestDrive 'intentional_failure.Tests.ps1'
        Set-Content -LiteralPath $failingTest -Encoding utf8 -Value @'
Describe 'failure propagation fixture' {
    It 'intentional Pester failure' {
        $true | Should -BeFalse
    }
}
'@

        $result = Invoke-RepoScript -RelativePath 'scripts\run_pester.ps1' `
            -Arguments @('-TestPath', $failingTest, '-Verbosity', 'Normal')

        $result.ExitCode | Should -Be 1
        $result.Output | Should -Match 'intentional Pester failure'
    }
}

Describe 'safe script entry-point contracts' {
    It 'parses the scheduled-task setup script and reaches its elevation guard' {
        $setupPath = Join-Path $repoRoot 'src\ETF_screener\scripts\setup-auto-refresh-task.ps1'
        { [scriptblock]::Create((Get-Content -LiteralPath $setupPath -Raw)) } | Should -Not -Throw

        $windowsPowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $stdoutFile = [System.IO.Path]::GetTempFileName()
        $stderrFile = [System.IO.Path]::GetTempFileName()
        try {
            $process = Start-Process -FilePath $windowsPowerShell `
                -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $setupPath) `
                -WorkingDirectory $TestDrive -Wait -PassThru -NoNewWindow `
                -RedirectStandardOutput $stdoutFile -RedirectStandardError $stderrFile
            $result = [pscustomobject]@{
                ExitCode = $process.ExitCode
                Output = ((Get-Content -LiteralPath $stdoutFile -Raw -ErrorAction SilentlyContinue) +
                    (Get-Content -LiteralPath $stderrFile -Raw -ErrorAction SilentlyContinue))
            }
        }
        finally {
            Remove-Item -LiteralPath $stdoutFile, $stderrFile -Force -ErrorAction SilentlyContinue
        }

        $result.ExitCode | Should -Be 1
        $result.Output | Should -Match 'must run as Administrator'
        $result.Output | Should -Not -Match 'ParserError|Unexpected token|missing the terminator'
    }

    It 'shows workflow milestone help without running tests or publishing changes' {
        $result = Invoke-RepoScript -RelativePath 'scripts\workflow_milestone.ps1' -Arguments @('-Help')

        $result.ExitCode | Should -Be 0
        $result.Output | Should -Match 'Any extra arguments are forwarded'
    }

    It 'shows plan-progress help without changing repository documents' {
        $result = Invoke-RepoScript -RelativePath 'scripts\workflow_update_plan_progress.ps1' -Arguments @('-Help')

        $result.ExitCode | Should -Be 0
        $result.Output | Should -Match 'Updates the.*plan\.md'
    }

    It 'supports a no-side-effect WhatIf path for Startup-folder installation' {
        $startupFolder = [Environment]::GetFolderPath('Startup')
        $shortcutPath = Join-Path $startupFolder 'Stock Screener - Refresh.lnk'
        $before = if (Test-Path -LiteralPath $shortcutPath) {
            (Get-Item -LiteralPath $shortcutPath).LastWriteTimeUtc
        } else {
            $null
        }

        $result = Invoke-RepoScript -RelativePath 'scripts\setup-startup-refresh.ps1' -Arguments @('-WhatIf')

        $after = if (Test-Path -LiteralPath $shortcutPath) {
            (Get-Item -LiteralPath $shortcutPath).LastWriteTimeUtc
        } else {
            $null
        }
        $result.ExitCode | Should -Be 0
        $result.Output | Should -Match 'What if:'
        $after | Should -Be $before
    }
}
