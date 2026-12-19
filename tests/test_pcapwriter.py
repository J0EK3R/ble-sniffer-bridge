"""Tests of the pcapng / pcap writers, the live recorder and the ring buffer export."""

import io
import os
import struct

import pytest
from helpers import ADV_IND_TEST, b_line, data_hex, decode_one, make_decoder, xn_line
from xn_reference import SAMPLES

from ble_sniffer_bridge import ble_phdr, xn297l
from ble_sniffer_bridge.decoder import Decoder
from ble_sniffer_bridge.pcapwriter import (
    PcapngWriter,
    PcapWriter,
    Recorder,
    RecordingError,
    check_name,
    export_frames,
    packet_payload,
)

RX = 1_700_000_000_123_456


def read_blocks(data: bytes) -> list:
    """Split a pcapng file into ``(type, body)`` and check the length framing."""
    blocks, pos = [], 0
    while pos < len(data):
        block_type, total = struct.unpack_from("<II", data, pos)
        assert total % 4 == 0 and struct.unpack_from("<I", data, pos + total - 4)[0] == total
        blocks.append((block_type, data[pos + 8:pos + total - 4]))
        pos += total
    return blocks


def read_options(data: bytes) -> list:
    """``[(code, value)]`` of an option list (without the end option)."""
    out, pos = [], 0
    while pos < len(data):
        code, length = struct.unpack_from("<HH", data, pos)
        if code == 0:
            break
        out.append((code, data[pos + 4:pos + 4 + length]))
        pos += 4 + (length + 3) // 4 * 4
    return out


def epb(block_body: bytes) -> dict:
    """Parse an Enhanced Packet Block body."""
    iface, hi, lo, cap, orig = struct.unpack_from("<IIIII", block_body, 0)
    return {"ts": hi << 32 | lo, "data": block_body[20:20 + cap], "orig": orig,
            "opts": read_options(block_body[20 + (cap + 3) // 4 * 4:])}


def test_pcapng_golden_packet_block():
    buf = io.BytesIO()
    PcapngWriter(buf, 256).write_packet(1700000000123456, b"\x01\x02\x03\x04\x05", "x")
    blocks = read_blocks(buf.getvalue())
    assert [t for t, _ in blocks] == [0x0A0D0D0A, 1, 6]
    expected = bytes.fromhex(
        "06000000" "34000000" "00000000" "240a0600" "40222018" "05000000" "05000000"
        "0102030405000000" "01000100" "78000000" "00000000" "34000000")
    assert buf.getvalue()[-52:] == expected


def test_pcapng_section_and_interface_blocks():
    buf = io.BytesIO()
    PcapngWriter(buf, 147)
    (shb_type, shb), (idb_type, idb) = read_blocks(buf.getvalue())
    magic, major, minor, section_len = struct.unpack_from("<IHHq", shb)
    assert (magic, major, minor, section_len) == (0x1A2B3C4D, 1, 0, -1)
    linktype, _, snaplen = struct.unpack_from("<HHI", idb)
    assert linktype == 147 and snaplen == 65535
    assert (9, bytes([6])) in read_options(idb[8:])             # microsecond resolution


def test_pcapng_padding_and_comment_roundtrip():
    buf = io.BytesIO()
    writer = PcapngWriter(buf, 256)
    for size in range(1, 6):
        writer.write_packet(RX, bytes(range(size)), "mark ü" if size == 3 else None)
    packets = [epb(body) for kind, body in read_blocks(buf.getvalue()) if kind == 6]
    assert [p["data"] for p in packets] == [bytes(range(n)) for n in range(1, 6)]
    assert packets[2]["opts"] == [(1, "mark ü".encode())] and packets[0]["opts"] == []
    assert packets[0]["ts"] == RX


def test_classic_pcap_layout():
    buf = io.BytesIO()
    PcapWriter(buf, 256).write_packet(1_700_000_001_500_000, b"\xAA\xBB", "ignored")
    magic, major, minor, _, _, snap, link = struct.unpack_from("<IHHiIII", buf.getvalue())
    assert (magic, major, minor, snap, link) == (0xA1B2C3D4, 2, 4, 65535, 256)
    assert struct.unpack_from("<IIII", buf.getvalue(), 24) == (1_700_000_001, 500_000, 2, 2)
    assert buf.getvalue()[40:] == b"\xAA\xBB"


def test_ble_payload_matches_extcap_record_body():
    frame = decode_one(Decoder(), b_line(10, 37, -58, 1, ADV_IND_TEST), RX)
    expected = ble_phdr.build_phdr(37, -58, 0x8E89BED6, True) + bytes.fromhex(ADV_IND_TEST)
    assert packet_payload(frame) == expected
    data = decode_one(Decoder(), b_line(10, 12, -61, 0x07, data_hex("50655A21", 0x03, bytes([2, 0x13]))), RX)
    phdr = packet_payload(data)[:10]
    assert (struct.unpack_from("<H", phdr, 8)[0] >> 7) & 7 == ble_phdr.PDU_DATA_S2M
    assert struct.unpack_from("<I", phdr, 4)[0] == 0x50655A21


def test_xn_payload_has_pseudo_header():
    addr, payload = SAMPLES[0]
    decoder = make_decoder(mode="xn297l", promiscuous=True, addr_len=5, gen=2)
    frame = decode_one(decoder, xn_line(0x12345678, 2, -60, addr, payload), RX)
    body = packet_payload(frame)
    params = {"scrambled": True, "promiscuous": True, "raw": False, "addr_len": 5, "payload_len": 0, "rate": 0}
    assert body == xn297l.pseudo_header(params, 2, -60, 0x12345678) + frame.data
    assert body[:2] == bytes([1, 0x03]) and len(body) == 12 + len(frame.data)


def test_check_name():
    assert check_name("bench-1_a.b") == "bench-1_a.b"
    for bad in ("", "../x", "a/b", "a\\b", ".hidden", "x" * 65, "sp ace", None):
        with pytest.raises(RecordingError):
            check_name(bad)


def make_frames(n=3):
    decoder = Decoder()
    frames = []
    for i in range(n):
        frames.append(decode_one(decoder, b_line(100 * i, 37, -50, 1, ADV_IND_TEST), RX + 100 * i))
        frames[-1].seq = len(frames)
    return decoder, frames


def test_recorder_live_with_marks(tmp_path):
    recorder = Recorder(str(tmp_path / "out"))
    decoder, frames = make_frames()
    started = recorder.start("run", "ble")
    assert recorder.active and started["file"].startswith("run-") and started["file"].endswith(".pcapng")
    mark = decoder.host_frame("mark", RX)
    mark.label = "before-cmd"
    recorder.write(frames[0])
    recorder.write(mark)
    recorder.write(frames[1])
    xn = decode_one(make_decoder(mode="xn297l", addr_len=3), "P 1 2 -50 AAAAAA0380", RX)
    recorder.write(xn)                                  # other link type: skipped
    assert recorder.status()["frames"] == 2
    result = recorder.stop()
    assert result["frames"] == 2 and result["marks"] == [{"t": RX // 1000, "label": "before-cmd"}]
    blocks = [epb(b) for t, b in read_blocks(open(result["path"], "rb").read()) if t == 6]
    assert [p["opts"] for p in blocks] == [[], [(1, b"before-cmd")]]
    assert not recorder.active and result["bytes"] == os.path.getsize(result["path"])
    assert [e["file"] for e in recorder.list()] == [result["file"]]


def test_recorder_errors(tmp_path):
    recorder = Recorder(str(tmp_path))
    with pytest.raises(RecordingError, match="no recording"):
        recorder.stop()
    with pytest.raises(RecordingError, match="format"):
        recorder.start("x", "ble", "txt")
    recorder.start("x", "ble")
    with pytest.raises(RecordingError, match="already recording"):
        recorder.start("y", "ble")
    recorder.stop()
    assert Recorder(str(tmp_path / "missing")).list() == []


def test_export_frames_and_errors(tmp_path):
    decoder, frames = make_frames(3)
    mark = decoder.host_frame("mark", RX)
    mark.label = "m"
    result = export_frames(str(tmp_path), "last", [frames[0], mark, frames[1]], "pcap")
    assert result["frames"] == 2 and result["file"].endswith(".pcap")
    data = open(result["path"], "rb").read()
    assert struct.unpack_from("<I", data)[0] == 0xA1B2C3D4
    with pytest.raises(RecordingError, match="no packets"):
        export_frames(str(tmp_path), "none", [mark])
    xn = decode_one(make_decoder(mode="xn297l", addr_len=3), "P 1 2 -50 AAAAAA0380", RX)
    with pytest.raises(RecordingError, match="'kind'"):
        export_frames(str(tmp_path), "mixed", [frames[0], xn])
    with pytest.raises(RecordingError, match="format"):
        export_frames(str(tmp_path), "bad", frames, "zip")


def test_file_names_never_overwrite_each_other(tmp_path, monkeypatch):
    """Two saves of the same name within one clock tick get distinct files (ms stamp + suffix)."""
    from ble_sniffer_bridge import pcapwriter
    monkeypatch.setattr(pcapwriter.time, "time", lambda: 1_800_000_000.123)    # frozen clock
    _, frames = make_frames(2)
    first = export_frames(str(tmp_path), "run", frames[:1], "pcap")
    second = export_frames(str(tmp_path), "run", frames, "pcap")
    assert first["file"] == "run-20270115T080000123.pcap" and second["file"] == "run-20270115T080000123-1.pcap"
    assert first["bytes"] < second["bytes"] and len(list(tmp_path.iterdir())) == 2
    recorder = Recorder(str(tmp_path))
    live = recorder.start("run", "ble", "pcap")                                # same stamp again
    recorder.stop()
    assert live["file"] == "run-20270115T080000123-2.pcap"
