"""One visit to an Oura Ring over a link that is already encrypted.

The rules for reading a ring to its end without losing records were found by
open_oura and oura-ring-local-home-assistant; their notices are in protocol.py.
"""

import asyncio
from bisect import bisect_right
from collections.abc import Awaitable, Callable
import logging

from . import protocol

_LOGGER = logging.getLogger(__name__)

# Seconds to wait for an answer, and for what is missing after its end.
REPLY = 10.0
QUIET = 1.5
# Records per request. A Bluetooth proxy drops some of a long answer.
START = 64
LEAST = 8
MOST = protocol.MOST_RECORDS
# So many answers in a row with a gap end the visit.
LOSSES = 8
# Fewer new records than this at the end are what the ring writes meanwhile.
SMALL = 32
# No ring counts for five years without a restart: this counter is damaged.
HIGHEST = 5 * 365 * 24 * 3600 * protocol.TICKS

# Tick, tag and body of a stored record.
type Event = tuple[int, int, bytes]


class RingError(Exception):
    """The visit ended early. The next one goes on where this one stopped."""


class OtherRingError(RingError):
    """This is not the ring that was set up."""


class KeyRefusedError(RingError):
    """The ring does not accept the key."""

    # What the ring says about it
    WRONG_KEY = 1
    RESET = 2
    OTHER_DEVICE = 3

    def __init__(self, status: int) -> None:
        """Keep the ring's reason."""
        super().__init__(f"the ring refused the key ({status})")
        self.status = status


class CounterRestartedError(RingError):
    """The ring counts from the start again, so the position means nothing."""


def in_order(events: list[Event], start: int = 0) -> list[Event]:
    """Leave out as few records as possible, so that the rest is in order.

    The ring sends what it measures right now in between. It is stored too, and
    comes again in its place. A record with a damaged counter is out of order as
    well, and one from before the start belongs to an earlier answer.
    """
    events = [event for event in events if start <= event[0] < HIGHEST]
    # The record that ends the best row of each length, and the one before each
    ends: list[int] = []
    before: list[int] = []
    for i, (tick, _, _) in enumerate(events):
        length = bisect_right(ends, tick, key=lambda j: events[j][0])
        before.append(ends[length - 1] if length else -1)
        ends[length : length + 1] = [i]
    out, i = [], ends[-1] if ends else -1
    while i >= 0:
        out.append(events[i])
        i = before[i]
    return out[::-1]


def last_group(events: list[Event], damaged: int = 0) -> int:
    """Return where the records of the last moment begin.

    Records of one moment are numbered on while they are sent (100, 101, 102),
    but the ring finds them again only under the first number. Each damaged
    record may have left a hole in the numbers.
    """
    i = len(events) - 1
    while i > 0 and events[i][0] - events[i - 1][0] <= 1 + damaged:
        i -= 1
    return i


class Session:
    """The questions of one visit, and the ring's answers to them."""

    def __init__(
        self,
        write: Callable[[bytes], Awaitable[None]],
        key: bytes,
        ring: bytes | None = None,
    ) -> None:
        """Take the way to write, the key, and the address of the ring if known."""
        self._write = write
        self._key = key
        self._ring = ring
        self._frames: asyncio.Queue[bytes] = asyncio.Queue()
        self._closed = False

    def received(self, data: bytes) -> None:
        """Take one notification: one or more frames, each with its length."""
        while len(data) >= 2 and len(data) >= (size := 2 + data[1]):
            self._frames.put_nowait(bytes(data[:size]))
            data = data[size:]

    def closed(self) -> None:
        """Take note that the link is gone."""
        self._closed = True
        self._frames.put_nowait(b"")

    async def unlock(self) -> bytes:
        """Sign in to the ring. Return what it says about its firmware.

        The answer to the challenge takes the key, so it is only given to the
        ring that was set up, once, and only when this side asked for it.
        """
        firmware = await self._ask(
            protocol.FIRMWARE, lambda f: f[0] == 0x09 and len(f) >= 20
        )
        if self._ring and protocol.ring_address(firmware) != self._ring:
            raise OtherRingError("another ring answered")
        challenge = await self._ask(
            protocol.CHALLENGE, lambda f: f[:3] == b"\x2f\x10\x2c" and len(f) == 18
        )
        verdict = await self._ask(
            protocol.proof(self._key, challenge[3:]),
            lambda f: f[:3] == b"\x2f\x02\x2e",
        )
        if verdict[3]:
            raise KeyRefusedError(verdict[3])
        return firmware

    async def battery(self) -> int | None:
        """Return the charge of the ring in percent."""
        reply = await self._ask(protocol.BATTERY, lambda f: f[0] == 0x0D and len(f) > 2)
        return reply[2] if reply[2] <= 100 else None

    async def read(
        self, position: int, store: Callable[[list[Event], int], None], seconds: float
    ) -> bool:
        """Read the stored records from a position on. Return whether that was all.

        ``store`` gets new records and the position for the next visit, and has
        to keep both or neither. The position is that of a record which the ring
        has found again. The last records of an answer may be live or damaged
        ones, so they always have to come again; it leaves out what it has.
        """
        clock = asyncio.get_running_loop().time
        until = clock() + seconds
        most, good = START, 0
        # Answers with a gap, a number too small for the last group, and one
        # too large to arrive whole
        lost, low, high = 0, 0, 2 * MOST
        # The same request brings the same records, so two answers with gaps
        # can add up to a whole one.
        have: set[Event] = set()
        before: tuple[list[Event], int | None] | None = None
        # Whether the next answer has to have a record at the position
        known = position > 0
        # The end of the last answer, and where that one began
        tail: set[Event] = set()
        back, doubted = position, False
        given: set[Event] = set()
        ended = False
        while clock() < until:
            # One tick earlier: the projects disagree whether the ring answers
            # from this tick on or after it.
            start = max(0, position - 1)
            came, count, left = await self._batch(start, most, until)
            same = (came, count) == before
            before = came, count
            # The oldest are sent first. What is too much came in between.
            alone = in_order(came, start)[:count]
            have.update(alone)
            if count is not None and len(have) > count:
                have = set(alone)
            events = sorted(have)
            # If the same is missing again, one of them has a damaged counter. Or
            # the ring says too many, or has one that it cannot send: then it is
            # missing however few are asked for.
            final = same and (len(came) == count or most == LEAST or lost == LOSSES - 1)
            whole = count is not None and (len(events) == count or final)
            there = not known or any(e[0] == position for e in events)
            if whole and tail:
                # A live record can take the place of a lost one. Then this
                # answer does not go on where the last one ended.
                newest = max(tail)
                doubted = not doubted and not (
                    there and all(e in tail or e > newest for e in events)
                )
                tail = set()
                if doubted:
                    position, known = back, back > 0
                    have, before = set(), None
                    continue
            if whole and not there:
                whole = await self._overwritten(position, until)
            if count is None or not whole or (left and not events):
                lost, good = lost + 1, 0
                if lost == LOSSES:
                    raise RingError("records keep getting lost")
                if lost % 2 == 0:
                    high, have, before = most, set(), None
                    most = max(LEAST, (low + high) // 2)
                continue
            have, before = set(), None
            if events and not (known and there):
                position = events[0][0]
                known = position > 0
            full = bool(left) or count >= most
            end = len(events)
            if full:
                sure = events[: -1 - len(events) // 16] or events
                group = last_group(sure, len(came) - len(alone))
                if not group and most < MOST:
                    low = most  # one moment fills the whole answer
                    most = min(MOST, max(low + 1, min(2 * low, (low + high) // 2)))
                    continue
                end = group or len(sure)
            new = [e for e in events[:end] if e not in given]
            if new:
                store(new, position)
            if ended and not full and len(new) < SMALL:
                return True
            back, ended = position, not full
            if full:
                # The answer may have ended inside this group, so it has to come
                # again. If more belongs to it than fits, go on behind it.
                known = bool(group) and len(events) == count
                position = events[group][0] if group else sure[-1][0] + 1
                tail = set(events[group:]) if known else set()
            given = {e for e in (*given, *new) if e[0] >= position}
            lost, low, high, good = 0, 0, 2 * MOST, good + 1
            if good >= 10 and most < START:
                most, good = most * 2, 0
        return False

    async def _overwritten(self, position: int, until: float) -> bool:
        """Tell whether the ring has dropped a record to make room for newer ones."""
        first = await self._first(position - 1, until)
        if first is not None and first <= position:
            return False
        oldest = await self._first(0, until)
        if oldest is None or oldest <= position:
            raise CounterRestartedError("the ring's counter started again")
        return True

    async def _first(self, start: int, until: float) -> int | None:
        """Return the counter of the first record from a tick on."""
        for _ in range(LOSSES):
            came, count, _left = await self._batch(start, 1, until)
            if came or count == 0:
                ticks = [e[0] for e in came if start <= e[0] < HIGHEST]
                return min(ticks, default=None)
        raise RingError("records keep getting lost")

    async def _batch(
        self, start: int, most: int, until: float
    ) -> tuple[list[Event], int | None, int]:
        """Return the records of one answer, and how many the ring says it sent.

        None: it did not say so. The third value is what it still has, in bytes.
        """
        clock = asyncio.get_running_loop().time
        await self._send(protocol.request_records(start, most))
        # A record that comes twice is one.
        events: dict[Event, None] = {}
        count, left = None, 0
        # Whatever keeps coming, an answer has to end.
        quiet = end = clock() + 3 * REPLY
        asked = 0
        while asked or count is None or len(in_order(list(events), start)) < count:
            try:
                async with asyncio.timeout_at(min(quiet, until)):
                    frame = await self._next()
            except TimeoutError:
                if clock() >= until:
                    break
                if asked == 3:
                    raise RingError("the ring did not answer") from None
                # Something is late or lost. The ring answers in turn, so what
                # comes before its answer to the next question belongs to this one.
                asked, quiet = asked + 1, clock() + REPLY
                await self._send(protocol.BATTERY)
                continue
            if frame[0] == 0x11 and len(frame) >= 8:
                # This may come before the last records.
                count, left = frame[2], int.from_bytes(frame[4:8], "little")
            elif frame[0] >= 0x41 and len(frame) >= 6:
                tick = int.from_bytes(frame[2:6], "little")
                events[tick, frame[0], frame[6:]] = None
            elif asked and frame[0] == 0x0D:
                break
            else:
                continue
            if not asked:
                quiet = min(end, clock() + QUIET)
        _LOGGER.debug(
            "Asked for %s records: %s came, the ring says %s and has %s bytes left",
            most,
            len(events),
            count,
            left,
        )
        return list(events), count, left

    async def _ask(self, frame: bytes, answers: Callable[[bytes], bool]) -> bytes:
        await self._send(frame)
        try:
            async with asyncio.timeout(REPLY):
                while not answers(reply := await self._next()):
                    pass
        except TimeoutError:
            raise RingError("the ring did not answer") from None
        return reply

    async def _next(self) -> bytes:
        frame = await self._frames.get()
        if not frame:
            raise RingError("the link ended")
        if frame == protocol.LOCKED:
            raise RingError("the ring is locked")
        return frame

    async def _send(self, frame: bytes) -> None:
        """Write a frame. Everything that is sent passes here."""
        if not protocol.allowed(frame):
            raise ValueError("this frame is not on the list")
        if self._closed:
            raise RingError("the link ended")
        # Anything that waits here answers no question of ours.
        while not self._frames.empty():
            self._frames.get_nowait()
        try:
            async with asyncio.timeout(REPLY):
                await self._write(frame)
        except TimeoutError:
            raise RingError("the ring did not take the request") from None
