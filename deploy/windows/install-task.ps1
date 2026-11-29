# Run in an elevated PowerShell:
#   powershell -ExecutionPolicy Bypass -File deploy\windows\install-task.ps1
# Registers the "Ratel_bot" scheduled task: starts 1 min after boot (no login needed),
# restarts 1 min after a crash, and disables sleep / lid-close sleep while on AC power.
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 reads BOM-less UTF-8 as the
# system code page (CP949 on Korean Windows), so Korean text here breaks parsing.
$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$run = Join-Path $root "deploy\windows\run.cmd"

$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$run`"" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = "PT1M"   # wait for the network after boot
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName "Ratel_bot" -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "RatelBot Telegram assistant" -Force | Out-Null

# On AC power: never sleep / hibernate, and do nothing when the laptop lid is closed
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setactive SCHEME_CURRENT

Write-Host "Registered scheduled task 'Ratel_bot'. Start now with: Start-ScheduledTask -TaskName Ratel_bot"
