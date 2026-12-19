"""Tests of the decoder: BLE advertising / data packets, XN297L modes, timebase, events."""

from helpers import ADV_IND_NONAME, ADV_IND_TEST, adv_hex, b_line, data_hex, decode_one, make_decoder, xn_line
from xn_reference import SAMPLES

from ble_sniffer_bridge.decoder import DecodeContext, Decoder
from ble_sniffer_bridge.model import Frame

RX = 1_800_000_000_000_000        # a plausible UTC epoch in microseconds


def test_adv_ind_with_name():
    frame = decode_one(Decoder(), b_line(4126532, 37, -58, 1, ADV_IND_TEST), RX)
    assert frame.kind == "ble" and frame.channel == 37 and frame.rssi == -58 and frame.crc_ok
    d = frame.decoded
    assert (d["pdu"], d["adv"], d["name"], d["tx"], d["conn"], d["aa"]) == \
        ("ADV_IND", "11:22:33:44:55:66", "Test", 1, True, "8E89BED6")
    assert frame.pdu == bytes.fromhex(ADV_IND_TEST)[4:-3]
    assert frame.ts_us == RX                      # first packet defines the anchor


def test_adv_without_name_and_bad_crc():
    frame = decode_one(Decoder(), b_line(10, 38, -70, 0, ADV_IND_NONAME), RX)
    assert not frame.crc_ok and "name" not in frame.decoded and frame.decoded["adv"] == "66:77:88:99:AA:BB"


def test_scan_req_uses_advertiser_address():
    payload = bytes.fromhex("112233445566") + bytes.fromhex("BBAA99887766")
    frame = decode_one(Decoder(), b_line(5, 39, -40, 1, adv_hex(0x03, payload)), RX)
    assert frame.decoded["pdu"] == "SCAN_REQ"
    assert frame.decoded["adv"] == "66:77:88:99:AA:BB" and frame.decoded["target"] == "66:55:44:33:22:11"


def test_data_packet():
    # LL_VERSION_IND (opcode 0x0C), master -> slave, anchor flag
    line = b_line(500, 12, -61, 0x01 | 0x04 | 0x20, data_hex("50655A21", 0x03, bytes([0x0C, 9, 1, 2, 3, 4])), evt=5)
    frame = decode_one(Decoder(), line, RX)
    d = frame.decoded
    assert d["pdu"] == "DATA" and d["dir"] == "M->S" and d["evt"] == 5 and d["aa"] == "50655A21"
    assert d["ll"] == "LL control LL_VERSION_IND" and d["anchor"] is True and "gap" not in d and d["llid"] == 3


def test_data_packet_slave_to_master_gap():
    line = b_line(500, 12, -61, 0x01 | 0x02 | 0x04 | 0x40, data_hex("50655A21", 0x01, b""))
    d = decode_one(Decoder(), line, RX).decoded
    assert d["dir"] == "S->M" and d["gap"] is True and d["ll"].startswith("LL empty PDU")


def test_unparseable_advertising_packet_keeps_aa_only():
    frame = decode_one(Decoder(), b_line(1, 37, -50, 1, "D6BE898E" + "4005" + "00" * 3 + "ABCDEF"), RX)
    assert frame.decoded == {"aa": "8E89BED6"}


def test_xn_promiscuous():
    addr, payload = SAMPLES[0]
    decoder = make_decoder(mode="xn297l", promiscuous=True, addr_len=5, gen=3)
    frame = decode_one(decoder, xn_line(1000, 2, -55, addr, payload), RX)
    assert frame.kind == "xn" and frame.gen == 3 and frame.crc_ok
    assert frame.decoded["addr"] == "C1C2C3C4C5" and frame.decoded["payload"] == payload.hex().upper()
    assert frame.decoded["plen"] == len(payload) and frame.pdu == payload


def test_xn_address_mode_known_length():
    addr, payload = SAMPLES[1]
    decoder = make_decoder(mode="xn297l", addr_len=5, payload_len=len(payload))
    frame = decode_one(decoder, xn_line(1000, 26, -55, addr, payload, promiscuous=False), RX)
    assert frame.crc_ok and frame.decoded["payload"] == payload.hex().upper()


def test_xn_bad_crc_keeps_payload_with_known_length():
    addr, payload = SAMPLES[1]
    decoder = make_decoder(mode="xn297l", addr_len=5, payload_len=len(payload))
    line = xn_line(1000, 26, -55, addr, payload, promiscuous=False)
    flipped = line[:-6] + ("00" if line[-6:-4] != "00" else "11") + line[-4:]
    frame = decode_one(decoder, flipped, RX)
    assert frame.crc_ok is False and "payload" in frame.decoded


def test_xn_unknown_length_without_valid_crc():
    decoder = make_decoder(mode="xn297l", promiscuous=True, addr_len=5)
    frame = decode_one(decoder, "P 1 2 -50 " + "710F55" + "12" * 20, RX)
    assert frame.crc_ok is False and frame.decoded == {} and len(frame.data) == 20


def test_xn_raw_mode():
    decoder = make_decoder(mode="xn297l", raw=True, addr_len=3)
    frame = decode_one(decoder, "P 1000 40 -55 AAAAAA0380A5C3", RX)
    assert frame.decoded == {"sync": "AAAAAA", "raw": "0380A5C3"}
    assert frame.data.hex().upper() == "AAAAAA0380A5C3"


def test_conn_events():
    decoder = Decoder()
    new = decode_one(decoder, "I conn new aa=50655A21 crcinit=123456 int=24 lat=0 to=200 "
                              "map=FFFFFFFF1F hop=7 chsel=2 sca=5 t=4126532", RX)
    assert new.kind == "conn"
    assert new.info == {"ev": "new", "aa": "50655A21", "int_ms": 30, "to_ms": 2000, "lat": 0,
                        "hop": 7, "chsel": 2, "sca": 5, "map": "FFFFFFFF1F"}
    lost = decode_one(decoder, "I conn lost reason=timeout evt=123 t=9126532", RX + 5_000_000)
    assert lost.info == {"ev": "lost", "evt": 123, "reason": "timeout"}


def test_drop_line_and_ignored_lines():
    decoder = Decoder()
    assert decode_one(decoder, "I drop n=12", RX).info == {"ev": "drop", "n": 12}
    assert decoder.decode_line("I version=2.1.0 mode=ble", RX) == []
    for garbage in ("", "hello", "B 1 2", "P x", "E nope", "OK"):
        assert decoder.decode_line(garbage, RX) is None


def test_timebase_maps_device_time_to_host_time():
    decoder = Decoder()
    first = decode_one(decoder, b_line(1_000_000, 37, -50, 1, ADV_IND_TEST), RX)
    second = decode_one(decoder, b_line(1_000_250, 38, -50, 1, ADV_IND_TEST), RX + 300)
    assert second.ts_us - first.ts_us == 250                 # exact device spacing
    assert second.dev_us - first.dev_us == 250 and second.epoch == first.epoch == 0


def test_timebase_survives_wrap():
    decoder = Decoder()
    decode_one(decoder, b_line(0xFFFFFF00, 37, -50, 1, ADV_IND_TEST), RX)
    after = decode_one(decoder, b_line(0x100, 37, -50, 1, ADV_IND_TEST), RX + 512)
    assert after.dev_us == 0x100000100 and after.ts_us == RX + 512


def test_drift_reanchors_and_bumps_epoch():
    decoder = Decoder()
    decode_one(decoder, b_line(1_000_000, 37, -50, 1, ADV_IND_TEST), RX)
    late = decode_one(decoder, b_line(1_000_100, 37, -50, 1, ADV_IND_TEST), RX + 10_000_000)
    assert late.epoch == 1 and late.ts_us == RX + 10_000_000


def test_reset_timebase_and_host_frames():
    decoder = Decoder()
    decode_one(decoder, b_line(1_000_000, 37, -50, 1, ADV_IND_TEST), RX)
    decoder.reset_timebase()
    assert decoder.epoch == 1
    mark = decoder.host_frame("mark", RX + 10)
    assert isinstance(mark, Frame) and mark.ts_us == RX + 10 and mark.dev_us == 0
    again = decode_one(decoder, b_line(5, 37, -50, 1, ADV_IND_TEST), RX + 1000)
    assert again.ts_us == RX + 1000 and again.epoch == 1


def test_frames_keep_the_context_generation():
    decoder = Decoder()
    decoder.set_context(DecodeContext(gen=1))
    first = decode_one(decoder, b_line(1, 37, -50, 1, ADV_IND_TEST), RX)
    decoder.set_context(DecodeContext(gen=2))
    second = decode_one(decoder, b_line(2, 37, -50, 1, ADV_IND_TEST), RX)
    assert (first.gen, second.gen) == (1, 2) and first.ctx.gen == 1
