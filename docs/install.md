# Installation and operation

Step by step setup of the bridge on the Windows 11 test PC, from zero to an autostarting service. A short Linux
section is at the end. All commands are PowerShell commands unless stated otherwise.

> Verification status: the bridge itself (console output, exit codes, error texts, `--list-ports`) was run and
> checked on Linux with a simulated dongle. The Windows specific steps (installers, `COMx` naming, firewall rule,
> Task Scheduler) follow the standard Windows tools and the shipped script; they have not been executed on the
> Windows 11 test PC by the author of this document. If a step differs on your PC, see
> [troubleshooting.md](troubleshooting.md).

Contents: [Requirements](#1-requirements) | [Python and Git](#2-install-python-and-git) |
[Get the bridge](#3-get-the-bridge-and-install-it) | [Dongle firmware](#4-flash-the-dongle) |
[COM port](#5-find-the-com-port) | [Token](#6-create-the-token) | [Config](#7-write-the-configuration) |
[First start](#8-first-start) | [Smoke test](#9-smoke-test) | [LAN access](#10-access-from-another-machine) |
[Autostart](#11-autostart-at-logon-task-scheduler) | [Update](#12-update) | [Uninstall](#13-uninstall) |
[Linux](#14-linux)

## 1. Requirements

| What | Detail |
|---|---|
| PC | Windows 11 (Windows 10 works the same), a free USB port, network access to the broker (optional) |
| Python | 3.11 or newer (CI runs 3.11 and 3.13) |
| Dongle | nRF52840 MDK USB Dongle (makerdiary) with the sniffer firmware **2.1.0** or newer |
| Python packages | `pyserial >= 3.5` and `paho-mqtt >= 2.0` (installed automatically) |
| Git | optional, makes updating easy |

Firmware older than 2.1.0 has no BLE mode and cannot follow connections: the bridge then answers
`The dongle firmware does not support the BLE sniffer ... Flash firmware 2.1.0 or newer`.

## 2. Install Python and Git

1. Python: download the installer from <https://www.python.org/downloads/windows/>, tick **Add python.exe to PATH**
   on the first page and choose *Install Now*. Or: `winget install Python.Python.3.12`.
2. Git (optional): `winget install Git.Git`.
3. Open a **new** PowerShell window and check:

   ```
   python --version        # Python 3.12.x (3.11 or newer)
   git --version
   ```

If `python` opens the Microsoft Store, switch off the app execution alias *python.exe* under
Settings, Apps, Advanced app settings, App execution aliases, or use `py -3` instead of `python`.

## 3. Get the bridge and install it

All files live in `C:\ble-sniffer` in this guide (any folder works):

```
mkdir C:\ble-sniffer
cd C:\ble-sniffer
git clone https://github.com/J0EK3R/ble-sniffer-bridge.git repo
python -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install .\repo
.\venv\Scripts\ble-sniffer-bridge.exe --version
```

The last command prints `ble-sniffer-bridge 0.1.1`. Without Git: download the repository as ZIP from GitHub, unpack
it to `C:\ble-sniffer\repo` and continue with the `python -m venv` line.

`pip install .\repo` installs the package non-editable: later changes in `repo` need a new `pip install`
(see [Update](#12-update)). The command `ble-sniffer-bridge` is `venv\Scripts\ble-sniffer-bridge.exe`; the
equivalent form is `venv\Scripts\python.exe -m ble_sniffer_bridge`.

## 4. Flash the dongle

The firmware is not part of this repository: it lives in
[bluetooth-protocols / Tools/xn297l-sniffer](https://github.com/J0EK3R/bluetooth-protocols/tree/main/Tools/xn297l-sniffer)
(`firmware/prebuilt/xn297l_sniffer_nrf52840_mdk_usb_dongle.uf2`, version 2.1.0). It is used unchanged.

1. Plug the dongle into the USB port.
2. Press the button on the dongle **once**. The LED turns green and a drive **UF2BOOT** appears in the Explorer.
3. Copy `xn297l_sniffer_nrf52840_mdk_usb_dongle.uf2` onto that drive. The dongle restarts by itself.
4. The dongle is now a serial port named **XN297L Sniffer** (red LED = receiver stopped, blue = running,
   short green flash = frame received).

Flashing replaces the previous firmware (for example the Nordic nRF Sniffer). The dongle needs no driver on
Windows 10/11 (built-in USB CDC serial driver).

The firmware forgets all settings whenever a program opens the port; it starts in XN297L mode and stopped. The
bridge therefore sends the complete configuration on every connect.

## 5. Find the COM port

```
.\venv\Scripts\ble-sniffer-bridge.exe --list-ports
```

Output, one line per serial port (`device`, `VID:PID`, `manufacturer / product`):

```
COM7  2FE3:0100  bluetooth-protocols / XN297L Sniffer
```

(On a machine without serial ports the command prints `no serial ports found`.) The bridge picks the dongle in
this order:

1. `--port` / `[sniffer] port` if set,
2. a port whose product string contains `XN297L Sniffer`,
3. a port whose `VID:PID` is in `usb_ids` (default `2FE3:0100`, the Zephyr default),
4. the only serial port of the machine.

If two ports match in one step the bridge refuses to guess and lists them: set `port = "COM7"` in the config. Auto
detection is fine for a single dongle; set `port` explicitly if the PC has other serial devices or several dongles.
The COM number can change when the dongle is plugged into another USB port.

## 6. Create the token

The MCP endpoint requires a bearer token (the bridge refuses to start without one, see
[configuration](config.md#mcp-token-and-authentication)). Generate one and store it as a user level environment
variable, so the console and the autostart task both see it:

```
python -c "import secrets; print(secrets.token_urlsafe(32))"
setx BLE_SNIFFER_MCP_TOKEN "<paste the token>"
```

`setx` only affects **new** processes: open a new PowerShell window afterwards, or set it for the current window
too: `$env:BLE_SNIFFER_MCP_TOKEN = "<paste the token>"`. Alternative: put the token alone into a file
(`mcp-token.txt`) and set `token_file = "mcp-token.txt"` in `[mcp]`. The token must never be written into the TOML
file (the bridge rejects a `token` key).

If the MQTT broker needs a login: `setx BLE_SNIFFER_MQTT_USER "sniffer"` and `setx BLE_SNIFFER_MQTT_PASSWORD "..."`
(the password can only come from the environment).

## 7. Write the configuration

```
copy .\repo\config.example.toml .\ble-sniffer-bridge.toml
notepad .\ble-sniffer-bridge.toml
```

Minimal useful edits (everything else has working defaults, see [config.md](config.md)):

```toml
[sniffer]
port = "COM7"                  # optional, see section 5

[mqtt]
enabled = true
host = "homeassistant.local"   # the Mosquitto broker
username = "sniffer"
id = "testpc"                  # becomes part of the topics: ble-sniffer/testpc/...
```

Relative paths in the file (`record_dir`, `token_file`, `[log] file`) are relative to the **config file**, so
recordings end up in `C:\ble-sniffer\recordings`.

## 8. First start

```
cd C:\ble-sniffer
.\venv\Scripts\ble-sniffer-bridge.exe --config .\ble-sniffer-bridge.toml
```

Expected console output with the dongle plugged in and MQTT enabled (timestamps shortened):

```
INFO  ble_sniffer_bridge.app: ble-sniffer-bridge 0.1.1 starting
INFO  ble_sniffer_bridge.app: MCP endpoint: http://127.0.0.1:8765/mcp
INFO  ble_sniffer_bridge.mqtt_publisher: MQTT connected to homeassistant.local:1883
```

Every executed tool call adds a line `INFO ble_sniffer_bridge.mcp_server: tool wait_for ok in 12 ms` (or `failed`).
Without a dongle the bridge keeps running and logs, about every 4 to 10 seconds:

```
WARNING ble_sniffer_bridge.serial_link: dongle link: sniffer dongle not found; set 'port' in the config or use --port. Ports:
no serial ports found
```

and connects as soon as the dongle shows up. If the MQTT broker is unreachable it logs `WARNING MQTT cannot connect to ...` (see
[troubleshooting](troubleshooting.md#mqtt-broker-down-or-unreachable)). The LED of the dongle turns blue while
capturing (`autostart = true`).

Stop the bridge with Ctrl+C (or Ctrl+Break, or SIGTERM on Linux): it finishes a running recording, sends `stop` to
the dongle, publishes `offline` to MQTT and logs `stopped`.

Exit codes:

| Code | Meaning | Console text |
|---|---|---|
| 0 | normal end | |
| 2 | configuration error (nothing was started) | `configuration error: <reason>` |
| 3 | the MCP port cannot be bound | `ERROR ble_sniffer_bridge.cli: cannot bind MCP port 127.0.0.1:8765: [Errno 98] Address already in use` (the text after the colon is the operating system's message and differs on Windows) |

## 9. Smoke test

In a second PowerShell window (the token variable must be set there):

```
curl.exe http://127.0.0.1:8765/healthz
# {"ok":true}

$body = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"status","arguments":{}}}'
Invoke-RestMethod -Uri http://127.0.0.1:8765/mcp -Method Post -ContentType "application/json" `
  -Headers @{ Authorization = "Bearer $env:BLE_SNIFFER_MCP_TOKEN" } -Body $body
```

The `status` answer shows `link: connected`, the firmware version (`fw: "2.1.0"`) and `running: true`. Then register
the server in Claude Code ([claude-code.md](claude-code.md)). `/healthz` needs no token and is meant for
monitoring.

## 10. Access from another machine

By default the server listens on `127.0.0.1` only. To reach it from the machine that runs Claude Code:

1. Set `host = "0.0.0.0"` in `[mcp]` (or `--mcp-host 0.0.0.0`). The token is mandatory then (`--no-auth` is refused
   for a non-loopback host).
2. Allow the port in the Windows firewall, restricted to the local subnet (PowerShell **as administrator**):

   ```
   New-NetFirewallRule -DisplayName "ble-sniffer-bridge MCP" -Direction Inbound -Protocol TCP -LocalPort 8765 `
     -RemoteAddress LocalSubnet -Action Allow -Profile Private
   ```

   Remove it again with `Remove-NetFirewallRule -DisplayName "ble-sniffer-bridge MCP"`. If the network profile of
   the PC is *Public*, either change it to *Private* or use `-Profile Any` (only on trusted networks).
3. Register `http://<name or IP of the test PC>:8765/mcp` in Claude Code.

The endpoint speaks **plain HTTP** and the token travels in clear text: use it in a trusted LAN only, or put a TLS
reverse proxy in front.

## 11. Autostart at logon (Task Scheduler)

`scripts/register-autostart.ps1` registers a task that starts the bridge when the current user logs on and restarts
it after a failure (every minute, up to 999 times, no run time limit). The dongle is a USB device, so the task runs
only while that user is logged on (use Windows auto-logon for an unattended PC).

The script finds the interpreter that has the package (the active virtual environment, `venv` / `.venv` next to or
inside the repository, then `python` on the `PATH`; the first one that can import `ble_sniffer_bridge` wins) and
registers the windowless `pythonw.exe` next to it. A relative `-Config` is turned into an absolute path. Activate the
venv first (or pass `-Python`):

```
cd C:\ble-sniffer
.\venv\Scripts\Activate.ps1
.\repo\scripts\register-autostart.ps1 -Config C:\ble-sniffer\ble-sniffer-bridge.toml
Start-ScheduledTask -TaskName ble-sniffer-bridge
```

The script prints the command line it registered; check that it names the venv. If no interpreter with the package
is found it stops with an error instead of registering a task that cannot work.

| Parameter | Default | Meaning |
|---|---|---|
| `-Config` | required | config file (relative or absolute); its folder becomes the working directory of the task |
| `-Python` | detected (see above) | interpreter, e.g. `C:\ble-sniffer\venv\Scripts\pythonw.exe`; `pythonw.exe` has no console window, `python.exe` shows one (use it for a first test) |
| `-TaskName` | `ble-sniffer-bridge` | name of the task |

The task runs `<Python> -m ble_sniffer_bridge --config "<Config>"`. It needs `BLE_SNIFFER_MCP_TOKEN` as a **user
level** variable (`setx`, section 6) or a `token_file`. Because `pythonw.exe` has no console, set `[log] file =
"bridge.log"` (rotating, 5 files of 1 MB) to be able to read the log; see [troubleshooting](troubleshooting.md#logs).

Control the task:

```
Get-ScheduledTask -TaskName ble-sniffer-bridge | Get-ScheduledTaskInfo
Stop-ScheduledTask  -TaskName ble-sniffer-bridge
Start-ScheduledTask -TaskName ble-sniffer-bridge
Unregister-ScheduledTask -TaskName ble-sniffer-bridge -Confirm:$false
```

Note: `Stop-ScheduledTask` ends the process hard (no orderly `offline` publication; the MQTT last-will then marks
the bridge offline after the keepalive timeout). Check with `curl.exe http://127.0.0.1:8765/healthz`.

## 12. Update

```
Stop-ScheduledTask -TaskName ble-sniffer-bridge        # or Ctrl+C in the console
cd C:\ble-sniffer\repo
git pull
cd ..
.\venv\Scripts\python.exe -m pip install --upgrade .\repo
.\venv\Scripts\ble-sniffer-bridge.exe --version
Start-ScheduledTask -TaskName ble-sniffer-bridge
```

The configuration file is not touched. Read [CHANGELOG.md](../CHANGELOG.md) for changes of keys or tools. The MCP
server is stateless: clients need no re-registration after a restart.

## 13. Uninstall

```
Unregister-ScheduledTask -TaskName ble-sniffer-bridge -Confirm:$false
Remove-NetFirewallRule -DisplayName "ble-sniffer-bridge MCP"          # as administrator, if created
[Environment]::SetEnvironmentVariable("BLE_SNIFFER_MCP_TOKEN", $null, "User")
[Environment]::SetEnvironmentVariable("BLE_SNIFFER_MQTT_PASSWORD", $null, "User")
Remove-Item -Recurse -Force C:\ble-sniffer
```

Remove the MCP server from Claude Code with `claude mcp remove ble-sniffer`. The dongle keeps its firmware; copy
another `.uf2` onto the UF2BOOT drive to change it.

## 14. Linux

```
python3 -m venv .venv && . .venv/bin/activate
pip install .
sudo usermod -aG dialout $USER          # serial port access, log in again afterwards
export BLE_SNIFFER_MCP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
ble-sniffer-bridge --list-ports         # e.g. /dev/ttyACM0  2FE3:0100  bluetooth-protocols / XN297L Sniffer
ble-sniffer-bridge --config ble-sniffer-bridge.toml
```

For an autostart use a systemd user or system unit that runs
`<venv>/bin/ble-sniffer-bridge --config <file>` with `Restart=always` and the token in an `EnvironmentFile`. There
is no shipped unit file.
