# Architecture

```
 serial reader thread ----> Decoder ----> [engine lock] FrameBuffer + DeviceRegistry + counters + Recorder
        ^                    (timebase,        |  notify condition --> wait_for callers
        | lines, OK/E        BLE / XN297L)     +--> MqttPublisher.offer() --> bounded queue --> publisher thread --> paho
 DongleLink  <---- commands ---- Engine <---- MCP HTTP threads (one per connection) <--- Claude
        ^
 supervisor thread: open, handshake, on_connect -> Engine re-applies the desired configuration, reconnect loop
```

## Modules

| Module | Role |
|---|---|
| `serial_link.py` | `DongleLink`: reader thread, command/answer matching (`OK` / `E ...`, one command in flight, 2 s timeout), supervisor with reconnect |
| `protocol.py`, `decoder.py` | line parsers; line -> `Frame`; per-generation decode context; timebase |
| `xn297l.py`, `ble_pdu.py`, `ble_phdr.py` | copied helpers, see [origin.md](origin.md) |
| `sniffer_config.py` | validation, partial merge and firmware command sequences of both modes |
| `ringbuffer.py`, `filters.py`, `devices.py` | storage, query language, per-device statistics |
| `engine.py` | owns all of the above, desired state, `wait_for`, status |
| `pcapwriter.py` | pcapng / pcap writers, live `Recorder`, ring buffer export |
| `tools.py`, `mcp_server.py` | MCP tools (schemas, validation, size cap) and the HTTP / JSON-RPC server |
| `mqtt_publisher.py` | topic / payload builders, token buckets, de-duplication, paho thread |
| `config.py`, `app.py`, `cli.py` | settings, wiring, command line |

## Threads and locks

- The **reader thread** is the only producer: it decodes a line and appends frames under the engine lock `_lock`
  (guarding buffer, devices, counters), notifies the condition `cond`, and offers frames to subscribers without
  blocking. It never waits for MCP or MQTT.
- MCP tools run in their own HTTP threads. `wait_for` waits on `cond`. Control operations (configure, start, stop,
  follow) serialise on a second lock `_ctl` because they talk to the dongle and may block up to the command timeout;
  the reader never takes `_ctl`.
- The **supervisor thread** opens the port, performs the handshake and calls the engine's connect hook.

## Desired state

The engine remembers the configuration and whether capturing is wanted. The firmware forgets everything when a host
opens the port (it starts in XN297L mode), so on every (re)connect the engine sends `stop`, the mode and all
options, and `start`. While the dongle is absent or released the tools only store the new state
(`applied:false, pending:true`).

## Decode context and timebase

Frames carry the configuration generation they were decoded with. The engine switches the decoder context right
after the dongle acknowledged `stop`: every older frame was decoded before that answer and none can arrive before
`start`. Device time is a 32 bit microsecond counter that wraps every 71.6 minutes; the unwrapper keeps it
monotonic and the first packet anchors it to the host clock (re-anchored on `start`, reconnect, or when the mapping
drifts more than 2 s from the arrival time; each re-anchor increments `epoch`).

## Ring buffer

`FrameBuffer` stores up to `buffer_frames` frames in a deque; `seq` is assigned on append, starts at 1 and never
resets, so `since` queries stay valid and overwritten ranges are detected (`gap`). `clear_buffer` keeps numbering.

## Why an own MCP implementation

The official SDK pulls in an async web stack that complicates the threaded serial engine and offline tests. The
subset needed (initialize, ping, tools/list, tools/call over `POST /mcp` with JSON replies) is small and fully
covered by tests over a real socket.

## Startup and shutdown order

`cli.main` parses the arguments, loads and validates the settings (exit 2 on error), sets up logging and builds the
`App` (exit 3 if the MCP port cannot be bound: the HTTP server socket is bound in the constructor). `App.start`:

1. `Engine.open()` starts the link supervisor (the dongle may be absent),
2. `Engine.configure(sniffer.initial, start=autostart)` stores the desired state; it is applied by the supervisor as
   soon as the dongle is connected,
3. the MQTT publisher connects asynchronously and starts its thread,
4. the MCP server starts serving.

`App.stop` (Ctrl+C, SIGTERM, Ctrl+Break) reverses it: MCP server, MQTT publisher (publishes `offline`), then the
engine (finishes a recording, sends `stop` to the dongle, releases the port).

## Dongle protocol

`DongleLink` talks to the firmware with text lines over USB CDC (115200 baud is irrelevant, DTR must be set). Host to
dongle: one command per line; the dongle answers `OK` or `E <text>`; exactly one command is in flight (2 s timeout).
Commands used: `stop`, `info`, `start`, `mode ble|xn297l`, BLE: `bch`, `bdwell`, `brssi`, `badv`, `brsp`, `bfollow`;
XN297L: `sync`, `len`, `ch`, `dwell`, `rate`. Dongle to host: `B ...` (BLE packet), `P ...` (XN297L / raw packet),
`I conn new|upd|lost ...`, `I drop n=...`, `I version=...` (answer of `info`). Unknown lines are counted
(`counters.unknown_lines`) and the last 20 are shown in `status.diag`. The line formats are documented in the
sniffer tool ([ble-sniffer-firmware](https://github.com/J0EK3R/ble-sniffer-firmware#24-serial-protocol), section 2.4) and parsed in `protocol.py`.

The supervisor connects like this: select the port, open it, start the reader, `stop`, `info` (firmware version),
state `connected`, engine hook (`stop`, mode and options, `start`). On a read or write error the reader dies, the state
becomes `disconnected` and the supervisor retries (2 s after a normal disconnect, then 4 s, 8 s, 10 s while the port
cannot be opened).

## MQTT publisher

`Engine._ingest` calls `MqttPublisher.offer(frame)` after releasing the engine lock. `offer` never blocks: it puts the
frame into a bounded `queue.Queue` (drop and count when full or when the broker is not connected). The publisher
thread takes frames, applies filter, de-duplication and the token buckets, and hands them to paho (whose own network
thread does the I/O). The status is compared once per second with the last published one.

## Security model

- Loopback bind by default; `0.0.0.0` is an explicit choice.
- Bearer token, compared with `hmac.compare_digest`; the server refuses to start without a token unless `--no-auth`
  on a loopback host.
- `Origin` must match `Host` when present (DNS rebinding guard); request bodies are limited to 256 KiB; oversized
  bodies are drained (up to 1 MiB) before the 413 is sent so Windows does not reset the connection.
- No secrets in files that are meant to be committed: token and password come from the environment or a git-ignored
  file; the loader rejects them in the TOML.
- Plain HTTP and no TLS on the MCP side. A recording name cannot contain path separators.
- The bridge only receives; it cannot transmit.

## Extending

Adding an MCP tool: write the handler `_name(ctx, args)` in `tools.py` (domain errors as `ToolError`), add the schema
with `_schema`/`_p` and a `Tool(...)` entry in `build_tools()`, add engine methods if state is involved, test it in
`tests/test_tools.py` (and the end-to-end flow in `tests/test_e2e.py` if relevant), then update
[mcp-tools.md](mcp-tools.md) and the changelog. Adding a configuration key: dataclass field in `config.py` (the type of
the default is the validated TOML type), range check in `_validate`, [config.md](config.md) and
`config.example.toml`. Adding a dongle setting: `sniffer_config.py` (key list, `_normalise_checked`,
`build_commands`, `effective`) and the `_CONFIG_PROPS` schema in `tools.py`.
