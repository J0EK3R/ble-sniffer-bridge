# Development

## Setup

```
python3 -m venv .venv
. .venv/bin/activate              (Windows: .venv\Scripts\activate)
pip install -e .[dev]             # pyserial, paho-mqtt, pytest, ruff
```

The code needs Python 3.11 or newer (`tomllib`, `X | Y` annotations). Layout:

| Path | Content |
|---|---|
| `src/ble_sniffer_bridge/` | the package, one module per concern ([architecture.md](architecture.md)) |
| `tests/` | pytest suite, `tests/fakes/` the simulated dongle and MQTT client |
| `docs/` | documentation |
| `scripts/register-autostart.ps1` | Windows Task Scheduler registration |
| `config.example.toml` | commented example configuration |
| `.github/workflows/ci.yml` | CI |

## Tests

```
python -m pytest -q               # 273 tests, about 20 s, no hardware, no network needed
python -m pytest tests/test_tools.py -q -k wait_for
ruff check .                      # style (line length 120, rules E F W I B)
```

The tests never open a serial port or connect to a broker. Everything is injected:

| Fake | File | Use |
|---|---|---|
| `FakeDongle` | `tests/fakes/fake_dongle.py` | simulated firmware 2.1.0: `open(port)` is the `opener` of `DongleLink`; answers `OK` / `E ...` like the firmware; `emit_ble(t_us, ch, rssi, flags, evt, hex)`, `emit_xn(t_us, ch, rssi, addr, payload)` and `emit(line)` put lines into the stream; `unplug()` / `replug()`; `sent` is the list of received commands; `silent = True` never answers (timeout tests); `FakeDongle("2.0.0")` simulates an old firmware |
| `FakeMqttClient` | `tests/fakes/fake_mqtt.py` | paho client stand-in: records `messages` (topic, payload, qos, retain) and the last will, `broker_connected()` simulates the CONNACK |
| helpers | `tests/helpers.py`, `tests/conftest.py` | `adv_hex`, `b_line`, `data_hex`, `xn_line` build firmware lines; `wait_until(predicate)`; fixtures `dongle`, `engine`, `make_engine` |
| XN297L reference | `tests/xn_reference.py` | independent frame builder (scrambler, CRC) used for golden vectors |

Test files by area: `test_protocol`, `test_decoder`, `test_ble_pdu`, `test_ble_phdr`, `test_xn297l` (line and frame
decoding), `test_ringbuffer`, `test_filters`, `test_devices`, `test_engine`, `test_serial_link`, `test_ports`,
`test_sniffer_config`, `test_pcapwriter`, `test_tools`, `test_mcp_server` (JSON-RPC and HTTP over a real socket),
`test_mqtt_payloads`, `test_mqtt_publisher`, `test_config`, `test_cli`, `test_e2e` (whole application: configure,
frames, MCP, MQTT, pcapng, unplug / replug).

To run the whole bridge by hand without hardware, wire the same fakes as `tests/test_e2e.py`: `App(settings,
opener=FakeDongle().open, port_selector=lambda: "COM7", mqtt_client=FakeMqttClient())` and feed lines with
`dongle.emit_ble(...)`. That is also how the examples in the reference documents were produced.

The pytest marker `integration` (for tests against a real broker via `BLE_SNIFFER_TEST_MQTT=host:port`) is declared in
`pyproject.toml`, but the suite does not contain such tests yet.

## CI

`.github/workflows/ci.yml` runs on every push and pull request on Ubuntu and Windows with Python 3.11 and 3.13:
`pip install -e .[dev]`, `ruff check .`, `python -m pytest -q`.

## Conventions

- Code, comments and documentation in English. Every file has a header comment, every function and class a docstring.
- Small functions, no dead code, no secrets in code or in committed files (`ble-sniffer-bridge.toml`,
  `mcp-token.txt`, `recordings/` are git-ignored).
- The copied helper modules (`xn297l.py`, `ble_pdu.py`, `ble_phdr.py`, `protocol.py`) keep their origin headers, see
  [origin.md](origin.md).
- Documentation examples are real output of the bridge; when a tool answer changes, regenerate the affected examples.

## Release

1. Update `CHANGELOG.md`.
2. Raise the version in **both** `pyproject.toml` (`version`) and `src/ble_sniffer_bridge/__init__.py`
   (`__version__`; it is reported by `--version`, the MCP `serverInfo`, `status.version` and the MQTT status).
3. `ruff check .` and `python -m pytest -q` (CI must be green on both operating systems).
4. Merge to `main`, tag `vX.Y.Z`, and let the test PC update ([install.md](install.md#12-update)).

The firmware has its own version and release cycle in `bluetooth-protocols`; the bridge only requires 2.1.0 or newer
(`FW_MIN_VERSION` in `serial_link.py`).
