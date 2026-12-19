# Recording and Wireshark

The bridge writes capture files that Wireshark opens directly. There are two ways to get a file:

| Way | Tools | Use for |
|---|---|---|
| **Live recording** | `record_start` ... `record_stop` | a run you plan in advance; packets are appended to the file while they arrive |
| **Retroactive export** | `save_pcap` | "what just happened": exports frames that are still in the ring buffer, e.g. after a test failed |

Both are described in [mcp-tools.md](mcp-tools.md#record_start-and-record_stop).

## Where files go and how they are named

- Directory: `[sniffer] record_dir` (default `recordings`, relative to the config file, so
  `C:\ble-sniffer\recordings`) or `--record-dir`. It is created on first use. Files are never deleted by the bridge.
- File name: `<name>-<UTC yyyymmddThhmmssmmm>.pcapng` (or `.pcap`), e.g. `bench-run1-20261219T102809123.pcapng`
  (the last three digits are milliseconds). `name` is
  the argument of the tool: 1 to 64 characters of `A-Z a-z 0-9 . _ -`, no path separators, no leading dot.
  An existing file is never overwritten: if the same name is used twice within one millisecond the second file gets
  a `-1` suffix (`...123-1.pcapng`). (Before 0.1.1 the stamp had a resolution of one second and files could be
  overwritten.)
- `list_recordings` lists the newest files; the tool answers carry the absolute `path`.

## Formats and link types

| Format | Extension | Notes |
|---|---|---|
| `pcapng` (default) | `.pcapng` | little endian, timestamps in microseconds, **markers as packet comments**, interface name `ble-sniffer-bridge` |
| `pcap` | `.pcap` | classic pcap (magic `a1b2c3d4`, version 2.4, snap length 65535, microseconds); no comments, markers are only counted in the `marks` list of the answer |

A file holds **one link type**, chosen by what is recorded:

| Packets | Link type | Record layout | Opens with |
|---|---|---|---|
| BLE (`k: "ble"`) | `LINKTYPE_BLUETOOTH_LE_LL_WITH_PHDR` (256) | 10 byte pseudo header (RF channel, signal power, flags with CRC checked / valid, PDU type and PHY) + access address + PDU + CRC | Wireshark's built-in Bluetooth LE dissector |
| XN297L (`k: "xn"`) | `DLT_USER0` (147) | 12 byte pseudo header (version, flags: scrambler / promiscuous / raw, RF channel, RSSI, address length, payload length, data rate, device time in us) + on-air bytes from the address on | `xn297l.lua` dissector |

Record timestamps are the host UTC time of each packet (`ts_us`). Connection events (`conn`) are not packets and are
not written. The `crc` result of a BLE packet is stored in the pseudo header, so Wireshark shows failed CRCs.

The live recorder records the kind of the **current mode**: BLE mode records BLE packets, XN297L mode records
XN297L packets. Switching the mode with `configure` stops the recording (the summary is returned as
`recording_stopped`). `save_pcap` refuses a buffer that contains both kinds: add `"filter":{"kind":"ble"}` or
`{"kind":"xn"}`.

## Markers as comments

Every `mark` frame that falls in the recorded range becomes the **packet comment of the next packet** in a pcapng
file (several markers before one packet are joined with ` | `). A marker after the last packet has no packet to
attach to and only appears in the `marks` list of the answer (`record_stop` / `save_pcap`: `t` in ms and `label`, at
most 100). Use this to find the moment of a stimulus in Wireshark:

- Packet list: add the column *Packet comments* (`frame.comment`) or open Statistics, Capture File Properties.
- Display filter: `frame.comment contains "before-cmd"` shows the marked packet; `frame.comment` shows all marked
  packets (Wireshark 4.0 or newer; older versions use `pkt_comment`).

## Opening BLE captures

Open the `.pcapng` in Wireshark. The packets are decoded by the built-in BLE link layer dissector: advertising PDUs,
scan requests / responses, `CONNECT_IND`, and (for a followed connection) the LL data and control PDUs with the
direction taken from the capture (central to peripheral / peripheral to central). Useful display filters:

```
btle.advertising_address == 11:22:33:44:55:66
btle.advertising_header.pdu_type == 0x00        # ADV_IND
btle.data_header.llid == 3                      # LL control
frame.comment contains "before-cmd"
```

Encrypted payloads stay encrypted. The time shown by Wireshark is the host UTC time (View, Time Display Format).

## Opening XN297L captures

1. Copy `xn297l.lua` into Wireshark's personal Lua plugin folder (Help, About Wireshark, Folders, *Personal Lua
   Plugins*). The file is part of
   [bluetooth-protocols / Tools/xn297l-sniffer/wireshark](https://github.com/J0EK3R/bluetooth-protocols/tree/main/Tools/xn297l-sniffer/wireshark).
2. Restart Wireshark and open the file. The dissector registers for `DLT_USER0`; if Wireshark has an entry for
   `DLT_USER0` under Edit, Preferences, Protocols, DLT_USER, remove it.
3. The dissector shows the pseudo header (channel, frequency, RSSI), removes the scrambler, finds the payload length
   via the CRC and shows address, payload and CRC status. Raw captures are shown undecoded as sync word plus bytes.

## Live capture in Wireshark instead of files

Only one program can hold the serial port. To use the Wireshark extcap live capture of the same dongle, call the
tool `disconnect` (state `released`, the bridge keeps the ring buffer and MQTT status), capture in Wireshark, and call
`connect` afterwards. For test automation the file based way is simpler: `record_start` / `save_pcap` and open the
file.

## Related

- Size and frame counts: `record_stop` answers `frames`, `bytes`, `duration_s`; `status.recording` shows the running
  recording (`name`, `frames`, `bytes`); the file is flushed about every 0.5 s, so a recording in progress can already
  be opened.
- `clear_buffer` does not affect files.
