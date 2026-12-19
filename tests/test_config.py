"""Tests of the configuration loader: precedence, unknown keys, secret rules, token file."""

from pathlib import Path

import pytest

from ble_sniffer_bridge.config import ConfigFileError, load_settings

TOKEN_ENV = {"BLE_SNIFFER_MCP_TOKEN": "tok"}


def write(tmp_path, text, name="cfg.toml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    s = load_settings(None, TOKEN_ENV)
    assert (s.mcp.host, s.mcp.port, s.mcp.enabled) == ("127.0.0.1", 8765, True)
    assert s.sniffer.autostart and s.sniffer.buffer_frames == 20000 and s.sniffer.usb_ids == ["2FE3:0100"]
    assert not s.mqtt.enabled and s.mqtt.port == 1883 and s.mqtt.prefix == "ble-sniffer"
    assert s.mqtt.client_id == f"ble-sniffer-{s.mqtt.id}" and s.mcp_token == "tok"


def test_precedence_cli_over_env_over_file_over_default(tmp_path):
    path = write(tmp_path, '[mcp]\nport = 9001\n[mqtt]\nusername = "file-user"\nhost = "file-host"\n')
    env = {**TOKEN_ENV, "BLE_SNIFFER_MQTT_USER": "env-user"}
    s = load_settings(path, env, {"mcp.port": 9002, "mqtt.host": None})
    assert s.mcp.port == 9002                              # CLI beats file
    assert s.mqtt.username == "env-user"                   # env beats file
    assert s.mqtt.host == "file-host"                      # None override = not given
    assert load_settings(path, TOKEN_ENV).mcp.port == 9001
    assert load_settings(path, TOKEN_ENV).mqtt.username == "file-user"


def test_full_file(tmp_path):
    path = write(tmp_path, """
[sniffer]
port = "COM7"
buffer_frames = 5000
record_dir = "rec"
[sniffer.initial]
mode = "ble"
dwell_ms = 100
[mqtt]
enabled = true
tls = true
id = "Test PC"
[mqtt.limits]
max_per_topic_per_s = 3
filter = { crc_ok = true }
[log]
level = "debug"
""")
    s = load_settings(path, TOKEN_ENV)
    assert s.sniffer.port == "COM7" and s.sniffer.initial == {"mode": "ble", "dwell_ms": 100}
    assert s.sniffer.record_dir == str(tmp_path / "rec")            # relative to the config file
    assert s.mqtt.port == 8883 and s.mqtt.id == "test-pc" and s.mqtt.max_per_topic_per_s == 3
    assert s.mqtt.filter == {"crc_ok": True}


@pytest.mark.parametrize("text, fragment", [
    ("[mcp]\nprot = 1\n", "unknown key 'prot'"),
    ("[bogus]\nx = 1\n", "unknown section"),
    ("[mcp]\ntoken = \"abc\"\n", "BLE_SNIFFER_MCP_TOKEN"),
    ("[mqtt]\npassword = \"abc\"\n", "BLE_SNIFFER_MQTT_PASSWORD"),
    ("[mcp]\nport = \"x\"\n", "expected int"),
    ("[mcp]\nport = true\n", "expected int"),
    ("[sniffer]\nbuffer_frames = 5\n", "buffer_frames"),
    ("[sniffer.initial]\ndwell_ms = 99999\n", "dwell_ms"),
    ("[sniffer.initial]\nbogus = 1\n", "unknown configuration key"),
    ("[mqtt.limits]\nfilter = { nope = 1 }\n", "unknown filter key"),
    ("[log]\nlevel = \"LOUD\"\n", "level"),
    ("[mqtt]\nkeepalive = 0\n", "keepalive"),
    ("not toml at all [", "cfg.toml"),
])
def test_invalid_files(tmp_path, text, fragment):
    with pytest.raises(ConfigFileError, match=fragment):
        load_settings(write(tmp_path, text), TOKEN_ENV)


def test_missing_file_is_an_error(tmp_path):
    with pytest.raises(ConfigFileError, match="cannot read"):
        load_settings(str(tmp_path / "nope.toml"), TOKEN_ENV)


def test_mqtt_password_only_from_environment(tmp_path):
    s = load_settings(write(tmp_path, "[mqtt]\nenabled = true\n"), {**TOKEN_ENV, "BLE_SNIFFER_MQTT_PASSWORD": "pw"})
    assert s.mqtt.password == "pw"


def test_token_rules(tmp_path):
    path = write(tmp_path, "")
    with pytest.raises(ConfigFileError, match="no MCP token"):
        load_settings(path, {})
    assert load_settings(path, {}, no_auth=True).mcp_token is None            # loopback + --no-auth
    with pytest.raises(ConfigFileError, match="loopback"):
        load_settings(write(tmp_path, '[mcp]\nhost = "0.0.0.0"\n', "lan.toml"), {}, no_auth=True)
    with pytest.raises(ConfigFileError, match="loopback"):
        load_settings(write(tmp_path, '[mcp]\nhost = "0.0.0.0"\n', "lan2.toml"), TOKEN_ENV, no_auth=True)
    assert load_settings(write(tmp_path, "[mcp]\nenabled = false\n", "off.toml"), {}).mcp_token is None


def test_token_file_relative_to_config_and_env_wins(tmp_path):
    (tmp_path / "mcp-token.txt").write_text("  from-file\n", encoding="utf-8")
    path = write(tmp_path, '[mcp]\ntoken_file = "mcp-token.txt"\n')
    assert load_settings(path, {}).mcp_token == "from-file"
    assert load_settings(path, TOKEN_ENV).mcp_token == "tok"
    with pytest.raises(ConfigFileError, match="token_file"):
        load_settings(write(tmp_path, '[mcp]\ntoken_file = "missing.txt"\n', "b.toml"), {})


def test_lookup_chain(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write(tmp_path, "[mcp]\nport = 7777\n", "ble-sniffer-bridge.toml")
    assert load_settings(None, TOKEN_ENV).mcp.port == 7777
    other = write(tmp_path, "[mcp]\nport = 6666\n", "other.toml")
    assert load_settings(None, {**TOKEN_ENV, "BLE_SNIFFER_CONFIG": other}).mcp.port == 6666


def test_example_config_is_valid():
    """The shipped example must always load (with a token from the environment)."""
    s = load_settings(str(Path(__file__).parent.parent / "config.example.toml"), TOKEN_ENV)
    assert s.sniffer.initial["mode"] == "ble" and s.mqtt.enabled is False and s.mqtt.max_per_topic_per_s == 10
