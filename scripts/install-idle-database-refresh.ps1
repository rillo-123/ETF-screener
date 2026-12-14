# Register the idle check, weekday wake, or Nasdaq recovery probe.
[CmdletBinding(SupportsShouldProcess = $true)]
param([switch]$Wake, [switch]$Probe)

$ErrorActionPreference = 'Stop'
if ($Wake -and $Probe) { throw 'Wake and Probe modes cannot be combined.' }
$launcher = Join-Path $PSScriptRoot 'logon-database-refresh.ps1'
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "Launcher not found: $launcher" }

$userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$now = Get-Date
if ($Probe) {
    $taskName = 'ETF Screener Nasdaq Recovery Probe'
    $description = 'Every two hours while idle and on AC, probe Nasdaq and refresh only after provider recovery.'
    $start = $now.AddMinutes(5).ToString('yyyy-MM-ddTHH:mm:sszzz')
    $trigger = @"
    <TimeTrigger>
      <Repetition><Interval>PT2H</Interval></Repetition>
      <StartBoundary>$start</StartBoundary>
    </TimeTrigger>
"@
} elseif ($Wake) {
    $taskName = 'ETF Screener Evening Database Refresh'
    $description = 'Wake on AC power at 23:00 local time on weekdays to prepare ETF market data for the next evening.'
    # Use local wall time so the schedule follows daylight saving time.
    $start = $now.Date.AddHours(23).ToString('yyyy-MM-ddTHH:mm:ss')
    $trigger = @"
    <CalendarTrigger>
      <StartBoundary>$start</StartBoundary>
      <ScheduleByWeek>
        <WeeksInterval>1</WeeksInterval>
        <DaysOfWeek><Monday/><Tuesday/><Wednesday/><Thursday/><Friday/></DaysOfWeek>
      </ScheduleByWeek>
    </CalendarTrigger>
"@
} else {
    $taskName = 'ETF Screener Idle Database Refresh'
    $description = 'Refresh ETF market data when Windows is idle.'
    $start = $now.AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:sszzz')
    $trigger = @"
    <TimeTrigger>
      <Repetition><Interval>PT30M</Interval></Repetition>
      <StartBoundary>$start</StartBoundary>
    </TimeTrigger>
"@
}
$wakeSetting = $Wake.IsPresent.ToString().ToLowerInvariant()
$idleSetting = (-not $Wake).ToString().ToLowerInvariant()
$batterySetting = ($Wake -or $Probe).ToString().ToLowerInvariant()
$startWhenAvailable = (-not $Probe).ToString().ToLowerInvariant()
$root = [Security.SecurityElement]::Escape((Split-Path -Parent $PSScriptRoot))
$command = [Security.SecurityElement]::Escape(
    (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'))
$mode = if ($Probe) { '-Probe' } elseif ($Wake) { '-Evening' } else { '-Idle' }
$arguments = [Security.SecurityElement]::Escape(
    ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" {1}' -f $launcher, $mode))

$taskXml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>$description</Description>
  </RegistrationInfo>
  <Triggers>
$trigger
  </Triggers>
  <Principals>
    <Principal id="CurrentUser">
      <UserId>$userSid</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>$batterySetting</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>$startWhenAvailable</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd></IdleSettings>
    <RunOnlyIfIdle>$idleSetting</RunOnlyIfIdle>
    <WakeToRun>$wakeSetting</WakeToRun>
  </Settings>
  <Actions Context="CurrentUser">
    <Exec>
      <Command>$command</Command>
      <Arguments>$arguments</Arguments>
      <WorkingDirectory>$root</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

if ($PSCmdlet.ShouldProcess($taskName, 'Register database refresh task')) {
    $xmlPath = [IO.Path]::GetTempFileName()
    try {
        Set-Content -LiteralPath $xmlPath -Value $taskXml -Encoding Unicode
        & schtasks.exe /Create /TN $taskName /XML $xmlPath /F
        if ($LASTEXITCODE -ne 0) { throw "Task Scheduler registration failed ($LASTEXITCODE)." }
    } finally {
        Remove-Item -LiteralPath $xmlPath -Force
    }
}
