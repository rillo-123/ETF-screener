$ErrorActionPreference = 'Stop'

BeforeAll {
    $repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $rootRunner = Join-Path $repoRoot 'run_all_tests.ps1'
    $suiteRunner = Join-Path $repoRoot 'scripts\run_all_tests.ps1'
    $pwsh = (Get-Command pwsh -ErrorAction Stop).Source

    function Invoke-PowerShellScript {
        param(
            [Parameter(Mandatory = $true)][string]$Path,
            [string[]]$Arguments = @(),
            [string]$WorkingDirectory = $repoRoot
        )

        $stdoutFile = [System.IO.Path]::GetTempFileName()
        $stderrFile = [System.IO.Path]::GetTempFileName()
        try {
            $processArgs = @('-NoProfile', '-File', $Path) + $Arguments
            $process = Start-Process -FilePath $pwsh -ArgumentList $processArgs `
                -WorkingDirectory $WorkingDirectory -Wait -PassThru -NoNewWindow `
                -RedirectStandardOutput $stdoutFile -RedirectStandardError $stderrFile
            return [pscustomobject]@{
                ExitCode = $process.ExitCode
                StdOut = Get-Content -LiteralPath $stdoutFile -Raw -ErrorAction SilentlyContinue
                StdErr = Get-Content -LiteralPath $stderrFile -Raw -ErrorAction SilentlyContinue
            }
        }
        finally {
            Remove-Item -LiteralPath $stdoutFile, $stderrFile -Force -ErrorAction SilentlyContinue
        }
    }
}

Describe 'PowerShell test runner options' {
    It 'advertises the Pester option from an unrelated working directory' {
        $result = Invoke-PowerShellScript -Path $suiteRunner -Arguments @('-Help') -WorkingDirectory $TestDrive

        $result.ExitCode | Should -Be 0
        $result.StdOut | Should -Match '\-Pester'
        $result.StdOut | Should -Match 'PowerShell Pester tests'
    }

    It 'includes Pester in the full quality gate without a recursive full-run test' {
        $source = Get-Content -LiteralPath $suiteRunner -Raw
        $source | Should -Match 'if \(\$Full -or \$Pester\)'
        $source | Should -Match "scripts\\run_pester\.ps1"

        $pesterTests = Get-ChildItem -LiteralPath (Join-Path $repoRoot 'tests\powershell') -Filter '*.Tests.ps1' -File |
            ForEach-Object { Get-Content -LiteralPath $_.FullName -Raw }
        ($pesterTests -join "`n") | Should -Not -Match "Arguments @\('\-Full'\)"
    }
}

Describe 'root test-runner launcher contract' {
    BeforeEach {
        $sandbox = Join-Path $TestDrive ([guid]::NewGuid().ToString('N'))
        $scriptsDirectory = Join-Path $sandbox 'scripts'
        New-Item -ItemType Directory -Path $scriptsDirectory -Force | Out-Null
        Copy-Item -LiteralPath $rootRunner -Destination (Join-Path $sandbox 'run_all_tests.ps1')

        $stub = @'
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$RemainingArgs)
$RemainingArgs | ConvertTo-Json -Compress | Set-Content -LiteralPath $env:PESTER_FORWARD_LOG
exit ([int]$env:PESTER_CHILD_EXIT_CODE)
'@
        Set-Content -LiteralPath (Join-Path $scriptsDirectory 'run_all_tests.ps1') -Value $stub -Encoding utf8
        $forwardLog = Join-Path $sandbox 'forwarded.json'
    }

    It 'forwards arguments and propagates the child exit code outside the repository directory' {
        $oldLog = $env:PESTER_FORWARD_LOG
        $oldExitCode = $env:PESTER_CHILD_EXIT_CODE
        try {
            $env:PESTER_FORWARD_LOG = $forwardLog
            $env:PESTER_CHILD_EXIT_CODE = '23'
            $result = Invoke-PowerShellScript -Path (Join-Path $sandbox 'run_all_tests.ps1') `
                -Arguments @('-Pester', '-TimeoutSec', '17') -WorkingDirectory $TestDrive
        }
        finally {
            $env:PESTER_FORWARD_LOG = $oldLog
            $env:PESTER_CHILD_EXIT_CODE = $oldExitCode
        }

        $result.ExitCode | Should -Be 23
        $forwarded = @(Get-Content -LiteralPath $forwardLog -Raw | ConvertFrom-Json)
        $forwarded | Should -Be @('-Pester', '-TimeoutSec', '17')
    }
}
