# Starts run-all.ps1 hidden whenever you log on to Windows. No admin needed.
# Remove again with:  Unregister-ScheduledTask -TaskName "Deutsch-Lehrer" -Confirm:$false
$script = Join-Path $PSScriptRoot "run-all.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "Deutsch-Lehrer" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Deutsch-Lehrer bot, Mini App API and Caddy" -Force | Out-Null
Write-Host "Autostart registered. It runs at your next logon; start it now with:"
Write-Host "  Start-ScheduledTask -TaskName Deutsch-Lehrer"
