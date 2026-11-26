# 관리자 PowerShell에서 실행: 윈도우가 켜지면 자비스 자동 시작 + 죽으면 1분 뒤 다시 시작 + 절전 끄기
# 사용법: powershell -ExecutionPolicy Bypass -File deploy\windows\install-task.ps1
$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$run = Join-Path $root "deploy\windows\run.cmd"

$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$run`"" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = "PT1M"   # 부팅 직후 네트워크가 잡힐 때까지 1분 기다림
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName "Jarvis" -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "텔레그램 AI 비서 자비스" -Force | Out-Null

# 전원 연결 시 절전·최대 절전 끄기, 노트북 덮개를 닫아도 아무것도 안 하기
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setactive SCHEME_CURRENT

Write-Host "등록 완료: 작업 스케줄러 'Jarvis'. 지금 시작하려면: Start-ScheduledTask -TaskName Jarvis"
