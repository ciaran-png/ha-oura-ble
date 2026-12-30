"""What Home Assistant keeps of a ring from one visit to the next."""

from base64 import b64decode, b64encode
from dataclasses import dataclass, field
from datetime import tzinfo
from typing import Any, Self

from .analysis import Clock, Digest, Note, digest
from .protocol import TICKS, Kind
from .session import Event

DAY = 24 * 3600 * TICKS
# Long enough to see a night whole, and the stages that follow it
KEEP = 2 * DAY
# The few records that say what time it was, and that a night was longer than a nap
KEEP_LONG = 30 * DAY
_KEPT_LONG = frozenset({Kind.RESTART, Kind.CLOCK_SET, Kind.CLOCK, Kind.SLEEP})
_USED = frozenset(Kind)
# Seconds. If a ring has nothing new for so long, everything is read again: its
# counter may have started again, and the records from before still be there.
QUIET = 24 * 3600


@dataclass
class Memory:
    """The place in the ring's records, the latest of them, and what is shown."""

    # Where the next visit goes on
    position: int = 0
    # The latest records in the order they came, each once
    records: dict[Event, None] = field(default_factory=dict)
    # The tick before which they were dropped, here or by the ring
    since: int | None = None
    # Home Assistant's own notes about the time: when a record was the newest
    notes: list[Note] = field(default_factory=list)
    # When the ring may be visited again, at the earliest
    next_visit: float = 0
    # The ring and the adapter are not paired any more
    unpaired: bool = False

    # When everything was read for the last time
    last_read: float | None = None
    battery: int | None = None
    firmware: str | None = None
    # When the newest measurement was taken
    newest: float | None = None
    # Time and value
    heart_rate: tuple[float, float] | None = None
    # Date of waking up and values
    night: tuple[str, dict[str, float]] | None = None
    # What a night has ever had: not every ring sends everything
    sent: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, stored: dict[str, Any] | None) -> Self:
        """Return what was stored."""
        if stored is None:
            return cls()
        # JSON has no tuples.
        memory = cls(
            **stored
            | {
                "records": dict.fromkeys(_unpack(b64decode(stored["records"]))),
                "notes": [tuple(note) for note in stored["notes"]],
                "heart_rate": stored["heart_rate"] and tuple(stored["heart_rate"]),
                "night": stored["night"] and tuple(stored["night"]),
            }
        )
        # Version 0.1.0 did not note where its records begin.
        memory._begin(list(memory.records))
        return memory

    def dump(self) -> dict[str, Any]:
        """Return what is to be stored."""
        return vars(self) | {
            "records": b64encode(b"".join(map(_pack, self.records))).decode()
        }

    def add(self, events: list[Event], position: int) -> bool:
        """Take records and the position for the next visit. Tell if any are new."""
        self._begin(events)
        before = self.position, len(self.records)
        self.records |= dict.fromkeys(e for e in events if e[1] in _USED)
        self.position = position
        return before != (self.position, len(self.records))

    def _begin(self, events: list[Event]) -> None:
        if self.since is None and events:
            # The ring has overwritten what came before its oldest record, unless
            # it began with it.
            tick, kind, _ = events[0]
            self.since = 0 if kind == Kind.RESTART else tick

    def note(self, newest: list[int], now: float) -> None:
        """Take note of the newest record of a ring that was read to its end.

        The one before it tells whether its counter is damaged.
        """
        before, tick = newest[0], newest[-1]
        if tick - before > DAY:
            tick = before
        if not self.notes or tick > self.notes[-1][0]:
            self.notes.append((tick, now))
        elif now - self.notes[-1][1] > QUIET:
            self.start_over()

    def digest(self, now: float, zone: tzinfo) -> Digest:
        """Work out what the records say."""
        clock = Clock(self.records, self.notes, now)
        return digest(self.records, clock, self.since, now, zone)

    def drop_old(self, newest: int | None, now: float) -> None:
        """Drop the old records, after what they say was written down."""
        if newest is None:
            return
        oldest, oldest_long = newest - KEEP, newest - KEEP_LONG
        few = [record for record in self.records if record[1] in _KEPT_LONG]
        # What has no certain time yet may still get one.
        if oldest > (self.since or 0) and Clock(few, self.notes, now).certain(oldest):
            self.since = oldest
            self.records = {
                record: None
                for record in self.records
                if record[0] >= (oldest_long if record[1] in _KEPT_LONG else oldest)
            }
            self.notes = [note for note in self.notes if note[0] >= oldest_long]

    def show(self, found: Digest, *, complete: bool) -> None:
        """Take over what is newer than what is shown.

        As long as the ring has more, what was found is not the latest.
        """
        if not complete:
            self.newest = max(self.newest or 0, found.newest or 0) or None
            return
        # Even if it seems to be older: then the time of the last one was wrong.
        self.newest = found.newest or self.newest
        self.heart_rate = found.heart_rate or self.heart_rate
        if found.nights:
            day = max(found.nights)
            self.night = (day.isoformat(), found.nights[day])
            self.sent = sorted({*self.sent, *found.nights[day]})

    def start_over(self) -> None:
        """Forget the ring's records: its counter started again."""
        self.position, self.since = 0, None
        self.records, self.notes = {}, []


def _pack(event: Event) -> bytes:
    """Return a record as the ring sends it."""
    tick, kind, body = event
    return bytes((kind, 4 + len(body))) + tick.to_bytes(4, "little") + body


def _unpack(data: bytes) -> list[Event]:
    out, start = [], 0
    while start < len(data):
        end = start + 2 + data[start + 1]
        tick = int.from_bytes(data[start + 2 : start + 6], "little")
        out.append((tick, data[start], data[start + 6 : end]))
        start = end
    return out
