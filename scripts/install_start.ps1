# Registers the task that starts TradeVex at sign-in and restarts it when it stopped. Run again after moving the folder.
# Remove it with: Unregister-ScheduledTask -TaskName "TradeVex paper"
$root = Split-Path $PSScriptRoot -Parent
$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute "$root\.venv\Scripts\pythonw.exe" -Argument "`"$root\scripts\start_tradevex.py`"" -WorkingDirectory $root
$signIn = New-ScheduledTaskTrigger -AtLogOn -User $user
$again = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Priority 5  # the default, 7, makes the start about six times slower
$who = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "TradeVex paper" -Description "Starts TradeVex (paper only) and restarts it if it stopped" -Action $action -Trigger $signIn, $again -Settings $settings -Principal $who -Force -ErrorAction Stop | Out-Null
"Registered"
