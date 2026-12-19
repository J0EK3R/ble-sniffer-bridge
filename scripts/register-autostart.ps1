<#
.SYNOPSIS
    Registers ble-sniffer-bridge as a Task Scheduler task that starts at logon and restarts on failure.

.DESCRIPTION
    Run once in PowerShell as the user who is logged in at the test PC (the dongle is a USB device, so the task
    runs only while that user is logged on). The MCP token is read from the user-level environment variable
    BLE_SNIFFER_MCP_TOKEN (set it with: setx BLE_SNIFFER_MCP_TOKEN "<token>") or from the token_file of the config.

    The interpreter must be the one that has the package installed (normally the virtual environment). Without
    -Python the script looks, in this order, at: the active virtual environment ($env:VIRTUAL_ENV), the folders
    "venv" and ".venv" next to the repository and inside it, and finally "python" on the PATH. The first
    interpreter that can import ble_sniffer_bridge wins; the windowless pythonw.exe next to it is registered.
    The config path may be relative: it is turned into an absolute path before it goes into the task.

.PARAMETER Config
    Path of the configuration file (TOML). Its folder becomes the working directory of the task.

.PARAMETER Python
    Interpreter to use (python.exe or pythonw.exe). Default: detected as described above.

.PARAMETER TaskName
    Name of the scheduled task.

.EXAMPLE
    .\register-autostart.ps1 -Config C:\ble-sniffer\ble-sniffer-bridge.toml

.EXAMPLE
    .\register-autostart.ps1 -Config .\ble-sniffer-bridge.toml -Python C:\ble-sniffer\venv\Scripts\pythonw.exe
#>
param(
    [Parameter(Mandatory = $true)][string]$Config,
    [string]$Python = "",
    [string]$TaskName = "ble-sniffer-bridge"
)

$ErrorActionPreference = "Stop"

<# True if the given python.exe can import the bridge package. #>
function Test-BridgePython([string]$PythonExe) {
    # Windows PowerShell 5.1 turns native stderr output into a terminating error under
    # $ErrorActionPreference = "Stop"; a failing import writes to stderr, so relax it locally
    # and decide only by the exit code.
    $ErrorActionPreference = "Continue"
    try {
        & $PythonExe -c "import ble_sniffer_bridge" 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

<# Candidate interpreters, most specific first (python.exe paths; may not exist). #>
function Get-PythonCandidates([string]$RepoRoot) {
    $list = @()
    if ($env:VIRTUAL_ENV) { $list += (Join-Path $env:VIRTUAL_ENV "Scripts\python.exe") }
    foreach ($base in @((Split-Path -Parent $RepoRoot), $RepoRoot)) {
        foreach ($folder in @("venv", ".venv")) { $list += (Join-Path $base "$folder\Scripts\python.exe") }
    }
    $onPath = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($onPath) { $list += $onPath.Source }
    return $list
}

# the config must be absolute: the task starts in another working directory
$Config = (Resolve-Path -LiteralPath $Config).Path
$workDir = Split-Path -Parent $Config

# find the interpreter that has the package (explicit -Python wins)
$repoRoot = Split-Path -Parent $PSScriptRoot
$candidates = if ($Python) { @((Resolve-Path -LiteralPath $Python).Path) } else { Get-PythonCandidates $repoRoot }
$pythonExe = $null
foreach ($candidate in $candidates) {
    $console = Join-Path (Split-Path -Parent $candidate) "python.exe"      # the console twin is used for the check
    if ((Test-Path -LiteralPath $console) -and (Test-BridgePython $console)) { $pythonExe = $candidate; break }
}
if (-not $pythonExe) {
    throw "No Python with the package 'ble_sniffer_bridge' found. Activate the virtual environment or pass -Python <venv>\Scripts\pythonw.exe."
}
# register the windowless interpreter (no console window) unless -Python named a specific file
if (-not $Python) { $pythonExe = Join-Path (Split-Path -Parent $pythonExe) "pythonw.exe" }
if (-not (Test-Path -LiteralPath $pythonExe)) { throw "Interpreter not found: $pythonExe" }

$action = New-ScheduledTaskAction -Execute $pythonExe `
    -Argument "-m ble_sniffer_bridge --config `"$Config`"" -WorkingDirectory $workDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
# restart every minute after a failure, up to 999 times; never stop because of the run time
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Force | Out-Null
Write-Host "Task '$TaskName' registered: $pythonExe -m ble_sniffer_bridge --config `"$Config`""
Write-Host "Start it now with: Start-ScheduledTask -TaskName $TaskName"
