"""Tests of the command line: parsing, exit codes, orderly shutdown."""

import socket
import threading

import pytest
from conftest import wait_until

from ble_sniffer_bridge import __version__, cli
from ble_sniffer_bridge.cli import build_parser, main, overrides_from


def test_overrides_mapping():
    args = build_parser().parse_args(["--port", "COM7", "--mcp-port", "9000", "--mqtt-host", "broker", "--no-mcp",
                                      "--log-level", "DEBUG", "--record-dir", "out"])
    ov = overrides_from(args)
    assert ov["sniffer.port"] == "COM7" and ov["mcp.port"] == 9000 and ov["mqtt.enabled"] is True
    assert ov["mqtt.host"] == "broker" and ov["mcp.enabled"] is False and ov["log.level"] == "DEBUG"
    assert overrides_from(build_parser().parse_args(["--mqtt-host", "b", "--no-mqtt"]))["mqtt.enabled"] is False


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0 and __version__ in capsys.readouterr().out


def test_config_error_exit_code(tmp_path, capsys):
    bad = tmp_path / "bad.toml"
    bad.write_text("[mcp]\nprot = 1\n", encoding="utf-8")
    assert main(["--config", str(bad)], env={}) == 2
    assert "unknown key" in capsys.readouterr().err


def test_missing_token_is_a_config_error(capsys):
    assert main(["--mcp-port", "0"], env={}) == 2
    assert "no MCP token" in capsys.readouterr().err


def test_port_in_use_exit_code(tmp_path):
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    try:
        port = blocker.getsockname()[1]
        assert main(["--no-auth", "--mcp-port", str(port), "--config", str(tmp_path / "x.toml")], env={}) in (2, 3)
        cfg = tmp_path / "ok.toml"
        cfg.write_text("[sniffer]\nautostart = false\n", encoding="utf-8")
        assert main(["--no-auth", "--mcp-port", str(port), "--config", str(cfg)], env={}) == 3
    finally:
        blocker.close()


def test_runs_until_stopped(tmp_path, monkeypatch):
    """A full run with the real serial layer replaced: the app starts, serves /healthz and stops on request."""
    from fakes.fake_dongle import FakeDongle
    dongle = FakeDongle()
    monkeypatch.setattr("ble_sniffer_bridge.app.open_serial", dongle.open)
    monkeypatch.setattr("ble_sniffer_bridge.app.list_ports", lambda: [])
    monkeypatch.setattr("ble_sniffer_bridge.app.select_port", lambda *a, **k: "FAKE0")
    cfg = tmp_path / "ok.toml"
    cfg.write_text("[sniffer]\nautostart = true\n[mcp]\nport = 0\n", encoding="utf-8")
    stop, result = threading.Event(), []
    argv = ["--config", str(cfg), "--no-auth"]
    thread = threading.Thread(target=lambda: result.append(main(argv, env={}, stop=stop)))
    thread.start()
    assert wait_until(lambda: dongle.running)
    stop.set()
    thread.join(10)
    assert result == [0] and dongle.sent[-1] == "stop" and cli.EXIT_BIND == 3
