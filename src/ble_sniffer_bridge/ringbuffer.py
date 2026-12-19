"""
Bounded frame store with monotonic sequence numbers.

``seq`` starts at 1 and never decreases or resets while the process lives (not even on
``clear``), so a client can remember ``last_seq`` and later ask for everything newer. Not thread
safe on its own: the engine guards it with its lock.
"""

from collections import deque
from itertools import islice

CAPACITY_MIN = 100
CAPACITY_MAX = 1_000_000


class FrameBuffer:
    """Ring buffer of frames; the oldest frames are overwritten when it is full."""

    def __init__(self, capacity: int = 20000):
        if not CAPACITY_MIN <= capacity <= CAPACITY_MAX:
            raise ValueError(f"buffer capacity must be {CAPACITY_MIN}..{CAPACITY_MAX} frames")
        self.capacity = capacity
        self._frames = deque()
        self.last_seq = 0           # sequence number of the newest frame ever appended
        self._cleared_upto = 0      # frames up to this seq were dropped on purpose by ``clear``

    def __len__(self) -> int:
        return len(self._frames)

    @property
    def oldest_seq(self) -> int:
        """Sequence number of the oldest stored frame (``last_seq + 1`` when empty)."""
        return self._frames[0].seq if self._frames else self.last_seq + 1

    def append(self, frame) -> int:
        """Store ``frame``, assign and return its sequence number."""
        self.last_seq += 1
        frame.seq = self.last_seq
        self._frames.append(frame)
        if len(self._frames) > self.capacity:
            self._frames.popleft()
        return frame.seq

    def since(self, seq: int, limit: int | None = None) -> list:
        """Frames with a sequence number greater than ``seq`` (at most ``limit``), oldest first."""
        if not self._frames:
            return []
        # sequence numbers are contiguous, so the position follows from the oldest one
        start = max(0, seq + 1 - self._frames[0].seq)
        stop = None if limit is None else start + limit
        return list(islice(self._frames, start, stop))

    def has_gap(self, since_seq: int) -> bool:
        """True if frames after ``since_seq`` were lost by being overwritten.

        Frames removed on purpose by :meth:`clear` are not a gap: a client that asks again from
        ``since = 0`` after a clear did not miss anything it could still have read.
        """
        return max(since_seq, self._cleared_upto) + 1 < self.oldest_seq

    def latest(self, limit: int) -> list:
        """The newest ``limit`` frames, oldest first."""
        return list(islice(self._frames, max(0, len(self._frames) - limit), None))

    def clear(self) -> None:
        """Drop all frames; the sequence numbering continues."""
        self._frames.clear()
        self._cleared_upto = self.last_seq
