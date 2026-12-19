# Changelog

## 0.1.1

- Fix: the filter key `where` now matches connection event fields (`{"kind":"conn","where":{"ev":"new"}}`);
  it never matched before.
- Fix: an unreachable MQTT broker is logged (first failure at once, then at most once per minute) and shown in
  `status.mqtt` (`connect_failures`, `last_error`).
- Fix: `scripts/register-autostart.ps1` registers the `pythonw.exe` of the virtual environment (detected, or
  `-Python`) instead of the one on the `PATH`, checks that it has the package and makes `-Config` absolute.
- Fix: `get_frames(since=0)` after `clear_buffer` no longer reports `gap: true`.
- Fix: `status.follow.connected` is `false` after following is switched off or the mode changes.
- Fix: recording / `save_pcap` file names carry milliseconds and never overwrite an existing file (`-1` suffix).
- Removed the unused `integration` pytest marker.
- Documentation rewritten: step by step Windows setup, full configuration, MCP and MQTT references with real
  examples, data model, recording, troubleshooting, development guide.

- Documentation rewritten: step by step Windows setup, full configuration, MCP and MQTT references with real
  examples, data model, recording, troubleshooting, development guide.

## 0.1.0

- First release: serial link to the nRF52840 sniffer dongle, BLE and XN297L decoding, ring buffer,
  MCP server (streamable HTTP) with `wait_for`, pcapng recording, MQTT publisher.
