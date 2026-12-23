# Origin of copied modules

Some modules are copied from the sniffer host tools in
`bluetooth-protocols/Tools/xn297l-sniffer/extcap` (same owner, MIT licence). They are
copies, not imports, so the bridge has no dependency on that repository. Each file starts
with an `Origin:` header naming the source file and commit.

Source commit: `f332fc5` of `bluetooth-protocols`.
That folder has since moved to [ble-sniffer-firmware](https://github.com/J0EK3R/ble-sniffer-firmware).

| Module | Source file | Change |
|---|---|---|
| `ble_pdu.py` | `extcap/ble_pdu.py` | none |
| `ble_phdr.py` | `extcap/ble_phdr.py` | none |
| `xn297l.py` | `extcap/xn297l_sniffer.py` | only the pure functions (scrambler, CRC, frame decoder, option parsers, pseudo header); no extcap / argparse / serial code, Wireshark validation regexes dropped |
| `protocol.py` | `extcap/ble_session.py`, `extcap/xn297l_sniffer.py` | line parsers and `TimeUnwrapper` adapted (`BlePacket` is a dataclass) |

The golden test vectors in `tests/` are adapted from `Tools/xn297l-sniffer/tests`.
The firmware itself (`Tools/xn297l-sniffer/firmware`, prebuilt `2.1.0`) is unchanged and is
not part of this repository.
