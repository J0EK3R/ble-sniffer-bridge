<#
.SYNOPSIS
    Registers ble-sniffer-bridge as a Task Scheduler task that starts at logon and restarts on failure.

.DESCRIPTION
    Run once in PowerShell as the user who is logged in at the test PC (the dongle is a USB device, so the task
    runs only while that user is logged on). The MCP token is read from the user-level environment variable
    BLE_SNIFFER_MCP_TOKEN (set it with: setx BLE_SNIFFER_MCP_TOKEN "<token>") or from the token_file of the config.

.EXAMPLE
    .\register-autostart.ps1 -Config C:\ble-sniffer\ble-sniffer-bridge.toml
#>
param(
    [Parameter(Mandatory = $true)][string]$Config,
    [string]$Python = "pythonw.exe",         # pythonw = no console window; use python.exe to see the log
    [string]$TaskName = "ble-sniffer-bridge"
)

$workDir = Split-Path -Parent (Resolve-Path $Config)
$action = New-ScheduledTaskAction -Execute $Python `
    -Argument "-m ble_sniffer_bridge --config `"$Config`"" -WorkingDirectory $workDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
# restart every minute after a failure, up to 999 times; never stop because of the run time
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Force | Out-Null
Write-Host "Task '$TaskName' registered. Start it now with: Start-ScheduledTask -TaskName $TaskName"
