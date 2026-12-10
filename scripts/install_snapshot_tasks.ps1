<#
Install footballskill odds snapshot tasks in Windows Task Scheduler.

Usage:
    powershell -ExecutionPolicy Bypass -File scripts\install_snapshot_tasks.ps1

Default times: 10:00, 14:00, 18:00, 22:00, 00:30.
Custom:
    .\scripts\install_snapshot_tasks.ps1 -Times "11:00","17:00","23:30"

Dry run:
    .\scripts\install_snapshot_tasks.ps1 -WhatIf
#>
param(
  [string[]]$Times = @("10:00", "14:00", "18:00", "22:00", "00:30"),
  [switch]$WhatIf
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$bat = Join-Path $root "run_snapshot.bat"
if (-not (Test-Path $bat)) {
  throw "run_snapshot.bat not found: $bat"
}

foreach ($time in $Times) {
  $name = "footballskill-snapshot-" + $time.Replace(":", "")
  if ($WhatIf) {
    Write-Host "[WhatIf] $name -> $bat at $time"
    continue
  }
  $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`"" -WorkingDirectory $root
  $trigger = New-ScheduledTaskTrigger -Daily -At $time
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Description "footballskill odds snapshot $time" -Force | Out-Null
  Write-Host "Registered: $name (daily $time)"
}