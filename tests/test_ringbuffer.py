"""Tests of the frame ring buffer: wrap-around, since/gap, sequence continuity after clear."""

import pytest

from ble_sniffer_bridge.model import Frame
from ble_sniffer_bridge.ringbuffer import FrameBuffer


def make(n: int, capacity: int = 100) -> FrameBuffer:
    buf = FrameBuffer(capacity)
    for _ in range(n):
        buf.append(Frame(kind="mark", ts_us=0))
    return buf


def test_sequence_numbers_start_at_one():
    buf = make(3)
    assert [f.seq for f in buf.since(0)] == [1, 2, 3]
    assert (buf.oldest_seq, buf.last_seq, len(buf)) == (1, 3, 3)


def test_since_and_limit():
    buf = make(10)
    assert [f.seq for f in buf.since(7)] == [8, 9, 10]
    assert [f.seq for f in buf.since(2, limit=3)] == [3, 4, 5]
    assert buf.since(10) == [] and buf.since(99) == []


def test_wrap_around_and_gap_detection():
    buf = make(250, capacity=100)
    assert (buf.oldest_seq, buf.last_seq, len(buf)) == (151, 250, 100)
    assert [f.seq for f in buf.since(0, limit=2)] == [151, 152]
    assert buf.has_gap(0) and buf.has_gap(149)
    assert not buf.has_gap(150) and not buf.has_gap(250)
    assert [f.seq for f in buf.since(248)] == [249, 250]


def test_clear_keeps_numbering():
    buf = make(5)
    buf.clear()
    assert len(buf) == 0 and buf.last_seq == 5 and buf.oldest_seq == 6
    assert not buf.has_gap(5) and buf.since(0) == []
    assert buf.append(Frame(kind="mark", ts_us=0)) == 6


def test_latest():
    buf = make(10)
    assert [f.seq for f in buf.latest(3)] == [8, 9, 10]
    assert len(buf.latest(50)) == 10


@pytest.mark.parametrize("capacity", [0, 99, 1_000_001])
def test_capacity_limits(capacity):
    with pytest.raises(ValueError):
        FrameBuffer(capacity)


def test_clear_is_not_a_gap_but_overwriting_after_it_is():
    buf = make(150, capacity=100)
    buf.clear()
    assert not buf.has_gap(0) and not buf.has_gap(100)      # cleared on purpose
    for _ in range(50):
        buf.append(Frame(kind="mark", ts_us=0))
    assert buf.oldest_seq == 151 and not buf.has_gap(0)     # nothing after the clear was lost
    for _ in range(100):
        buf.append(Frame(kind="mark", ts_us=0))
    assert buf.oldest_seq == 201
    assert buf.has_gap(0) and buf.has_gap(150)              # 151..200 were overwritten
    assert not buf.has_gap(200)
