# Origin: bluetooth-protocols/Tools/xn297l-sniffer/extcap/xn297l_sniffer.py (commit f332fc5), same owner, MIT licence.
# Copied unchanged except for the module-level notes; see docs/origin.md.
"""
XN297L helpers: scrambler, CRC, frame decoding, option parsers and the pseudo header.

Only the pure (I/O free) functions of the extcap script are kept here; the
extcap protocol, argparse front end and the serial driver are NOT copied (the
bridge has its own serial link). All byte values are in ON-AIR ORDER, MSB
FIRST, as in Chips/XN297L.md.

Pseudo header in front of every XN297L frame in capture files (12 bytes, little endian):

    offset size  field
    0      1     version (= 1)
    1      1     flags: bit0 = scrambler on, bit1 = promiscuous capture,
                 bit2 = raw capture (bytes start with the sync word, no XN297L decoding)
    2      1     RF channel (MHz - 2400)
    3      1     RSSI in dBm (signed)
    4      1     address length (3..5); raw capture: sync word length
    5      1     payload length (0 = unknown, find it via CRC)
    6      1     data rate: 0 = nrf1m, 1 = nrf2m, 2 = ble1m
    7      1     reserved (0)
    8      4     device timestamp in microseconds
    12     ...   on-air bytes starting with the first address byte
"""

import struct

PREAMBLE = bytes([0x71, 0x0F, 0x55])   # fixed XN297L preamble, never scrambled
MAX_PAYLOAD = 32                       # normal mode payload limit
LINKTYPE_USER0 = 147                   # pcap link type DLT_USER0
PSEUDO_HEADER_LEN = 12

RATES = {"nrf1m": 0, "nrf2m": 1, "ble1m": 2}

RAW_LEN_MAX = 250                      # firmware limit for the bytes after the sync word


def rev8(b: int) -> int:
    """Reverse the bit order of one byte (0b00000001 -> 0b10000000)."""
    return int(f"{b:08b}"[::-1], 2)


def scramble_table(length: int) -> list:
    """XN297L scramble sequence as MSB-first bytes (E3 B1 4B EA 85 BC ...).

    7-bit LFSR, polynomial x^7 + x^4 + 1 (same generator as BLE whitening),
    initialised to all ones. The output bits are collected LSB first and the
    byte is bit-reversed so it can be XORed onto MSB-first on-air bytes.
    """
    lfsr = [1, 1, 1, 1, 1, 1, 1]
    out = []
    for _ in range(length):
        byte = 0
        for bit in range(8):
            v3, v6 = lfsr[3], lfsr[6]
            lfsr[3], lfsr[2], lfsr[1], lfsr[0] = lfsr[2], lfsr[1], lfsr[0], lfsr[6]
            lfsr[6], lfsr[5] = lfsr[5], lfsr[4]
            lfsr[4] = v3 ^ v6
            byte |= lfsr[0] << bit
        out.append(rev8(byte))
    return out


SCRAMBLE = scramble_table(256)         # enough for the maximum capture (sync + 250 bytes)


def crc16_genibus(data) -> int:
    """CRC-16/CCITT, poly 0x1021, init 0xFFFF, MSB first, final XOR 0xFFFF."""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc ^ 0xFFFF


def descramble(data, scrambled: bool = True) -> list:
    """Remove the scrambler from on-air bytes that start at the address."""
    if not scrambled:
        return list(data)
    return [b ^ SCRAMBLE[i] for i, b in enumerate(data)]


def address_to_on_air(tx_addr: bytes, scrambled: bool = True) -> bytes:
    """Convert an address in TX_ADDR (SPI write) order to its on-air form.

    TX_ADDR is written LSByte first and sent MSByte first, so the byte order
    is reversed; then the scrambler is applied (if enabled).
    Example: C1 C2 C3 C4 C5 -> on air C5 C4 C3 C2 C1 -> scrambled 26 75 88 28 44
    """
    on_air = list(reversed(tx_addr))
    if scrambled:
        on_air = [b ^ SCRAMBLE[i] for i, b in enumerate(on_air)]
    return bytes(on_air)


def decode_frame(raw, addr_len: int, payload_len: int = 0, scrambled: bool = True):
    """Decode on-air bytes that start with the first address byte.

    raw          on-air bytes (address first), MSB-first notation
    addr_len     3, 4 or 5
    payload_len  known payload length, or 0 to search the length via CRC
    scrambled    scrambler enabled on the transmitter

    Returns a dict, or None if no payload length with a valid CRC was found
    (in that case 'crc_ok' is False in the returned dict for a known length).
    """
    plain = descramble(raw, scrambled)
    max_len = len(raw) - addr_len - 2

    # Candidate payload lengths: the known one, or all possible ones
    if payload_len > 0:
        candidates = [payload_len] if payload_len <= max_len else []
    else:
        candidates = range(1, min(max_len, 64) + 1)

    for plen in candidates:
        body = plain[:addr_len + plen]                  # address + payload, on-air form
        crc_rx = plain[addr_len + plen] << 8 | plain[addr_len + plen + 1]
        crc_calc = crc16_genibus(body)
        if crc_calc == crc_rx or payload_len > 0:
            address_on_air = plain[:addr_len]
            return {
                "address_tx": bytes(reversed(address_on_air)),     # TX_ADDR order
                # payload bytes are sent LSB first -> bit-reverse to get FIFO values
                "payload": bytes(rev8(b) for b in plain[addr_len:addr_len + plen]),
                "payload_len": plen,
                "crc_rx": crc_rx,
                "crc_calc": crc_calc,
                "crc_ok": crc_calc == crc_rx,
            }
    return None


# ---------------------------------------------------------------------------
# Channel lists, sync words and the pseudo header
# ---------------------------------------------------------------------------


CHANNEL_MAX = 100                      # highest RF channel (2500 MHz), firmware limit
CHANNEL_LIST_MAX = 84                  # max. entries in the expanded channel list (firmware)

def parse_channels(text: str) -> list:
    """Parse and validate an RF channel list, mirroring the firmware 'ch' command.

    Syntax: single channels and ranges n-m, comma separated, e.g. "2,26,80",
    "0-83" or "1,20,30,40-83". Channel = MHz - 2400, allowed 0..100. The
    expanded list may have at most 84 entries (duplicates count).

    Returns the expanded list of channel numbers; raises ValueError with a
    clear message if the list is invalid.
    """
    channels = []
    for entry in text.split(","):
        entry = entry.strip()           # spaces around an entry are tolerated
        if not entry:
            raise ValueError(f"channel list '{text}' has an empty entry "
                             "(example: 2,26,80 or 0-83)")
        first_s, sep, last_s = (part.strip() for part in entry.partition("-"))
        # isdigit() also rejects signs, so "-5" or "1--3" end up here
        if not first_s.isdigit() or (sep and not last_s.isdigit()):
            raise ValueError(f"'{entry}' is not a channel or range n-m "
                             "(example: 2,26,80 or 0-83)")
        first = int(first_s)
        last = int(last_s) if sep else first
        if first > CHANNEL_MAX or last > CHANNEL_MAX:
            raise ValueError(f"'{entry}': channels must be 0..{CHANNEL_MAX} (MHz - 2400)")
        if last < first:
            raise ValueError(f"'{entry}': range must be n-m with n <= m")
        channels.extend(range(first, last + 1))
        if len(channels) > CHANNEL_LIST_MAX:
            raise ValueError(f"channel list has more than {CHANNEL_LIST_MAX} entries "
                             "(firmware limit)")
    return channels



def parse_sync(text: str) -> bytes:
    """Parse a raw sync word (3..5 hex bytes, on-air order, MSB first)."""
    sync = bytes.fromhex(text.replace(":", "").replace(" ", ""))
    if len(sync) not in (3, 4, 5):
        raise ValueError("sync word must be 3, 4 or 5 bytes")
    return sync


def frame_bytes(data: bytes, params: dict) -> bytes:
    """Strip the preamble in promiscuous mode so the frame starts at the address.

    Raw captures are passed on unchanged (sync word + captured bytes).
    """
    if params.get("raw"):
        return data
    if params["promiscuous"] and data.startswith(PREAMBLE):
        return data[len(PREAMBLE):]
    return data


def pseudo_header(params: dict, ch: int, rssi: int, t_us: int) -> bytes:
    """Build the 12 byte pseudo header described in the module docstring."""
    flags = ((1 if params["scrambled"] else 0) | (2 if params["promiscuous"] else 0)
             | (4 if params.get("raw") else 0))
    return struct.pack("<BBBbBBBBI", 1, flags, ch, max(-128, min(127, rssi)),
                       params["addr_len"], params["payload_len"], params["rate"],
                       0, t_us & 0xFFFFFFFF)


# ---------------------------------------------------------------------------
# BLE sniffer option parsers (same validation as the extcap)
# ---------------------------------------------------------------------------

ADV_CHANNELS = (37, 38, 39)
RSSI_OFF = -127                         # "no RSSI filter" (also the firmware default)


def parse_adv_hop(text: str) -> list:
    """Parse the advertising channel hop list, e.g. "37,38,39" or "39,37".

    Only the channel indices 37, 38 and 39 are allowed, each at most once;
    the order is the hop order. Raises ValueError with a clear message.
    """
    channels = []
    for entry in text.split(","):
        entry = entry.strip()
        if not (entry.isascii() and entry.isdigit()) or int(entry) not in ADV_CHANNELS:
            raise ValueError(f"'{entry}' is not an advertising channel; use 37, 38 and 39, "
                             "e.g. 37,38,39")
        if int(entry) in channels:
            raise ValueError(f"advertising channel {entry} is listed twice")
        channels.append(int(entry))
    return channels


def parse_follow(text: str) -> str:
    """Validate a device to follow and return the argument of the firmware command 'bfollow'.

    Accepted: 'AA:BB:CC:DD:EE:FF' (display order, as shown by Wireshark), the same
    without colons, optionally followed by ',0' (public) or ',1' (random address).
    'off', '' and 'all' mean "follow nobody" and give 'off'.
    """
    text = str(text).strip()
    if text.lower() in ("", "off", "all"):
        return "off"
    address, _, addr_type = text.partition(",")
    digits = address.strip().replace(":", "")
    if len(digits) != 12 or not all(c in "0123456789abcdefABCDEF" for c in digits) \
            or addr_type.strip() not in ("", "0", "1"):
        raise ValueError(f"'{text}' is not a device address; use AA:BB:CC:DD:EE:FF "
                         "optionally followed by ,0 (public) or ,1 (random)")
    suffix = f",{addr_type.strip()}" if addr_type.strip() else ""
    return digits.upper() + suffix


def parse_rssi(text) -> int:
    """Parse an RSSI threshold in dBm (-127 ... 0, -127 = filter off)."""
    try:
        value = int(str(text).strip())
    except ValueError:
        raise ValueError(f"RSSI filter '{text}' is not a number (-127 ... 0 dBm)") from None
    if not RSSI_OFF <= value <= 0:
        raise ValueError(f"RSSI filter {value} out of range (-127 ... 0 dBm)")
    return value

