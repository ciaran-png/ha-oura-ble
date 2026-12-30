"""What Home Assistant keeps of a ring from one visit to the next."""

from base64 import b64decode, b64encode
from dataclasses import dataclass, field
from datetime import tzinfo
from typing import Any, Self

from .analysis import Clock, Digest, Note, digest
from .protocol import MOST_RECORDS, TICKS, Kind
from .session import Event

DAY = 24 * 3600 * TICKS
# Long enough to see a night whole, and the stages that follow it
KEEP = 2 * DAY
# The few records that say what time it was
KEEP_CLOCKS = 30 * DAY

_CLOCKS = frozenset({Kind.RESTART, Kind.CLOCK_SET, Kind.CLOCK})
_USED = frozenset(Kind)


@dataclass
class Memory:
    """The place in the ring's records, the latest of them, and what is shown."""

    # Where the next visit goes on
    position: int = 0
    # The latest records, and the tick before which they were dropped
    records: list[Event] = field(default_factory=list)
    since: int | None = None
    # Home Assistant's own notes about the time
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
        return cls(
            **stored
            | {
                "records": _unpack(b64decode(stored["records"])),
                "notes": [tuple(note) for note in stored["notes"]],
                "heart_rate": stored["heart_rate"] and tuple(stored["heart_rate"]),
                "night": stored["night"] and tuple(stored["night"]),
            }
        )

    def dump(self) -> dict[str, Any]:
        """Return what is to be stored."""
        return vars(self) | {
            "records": b64encode(b"".join(map(_pack, self.records))).decode()
        }

    def add(self, events: list[Event], position: int) -> None:
        """Take new records and the position after them.

        The last records of a visit come again at the start of the next one.
        """
        have = set(self.records[-MOST_RECORDS:])
        self.records += [e for e in events if e[1] in _USED and e not in have]
        self.position = position

    def digest(self, now: float, zone: tzinfo) -> Digest:
        """Work out what the records say."""
        clock = Clock(self.records, self.notes, now)
        return digest(self.records, clock, self.since, now, zone)

    def drop_old(self, now: float) -> None:
        """Drop the old records, after what they say was written down."""
        newest = max((tick for tick, _, _ in self.records), default=0)
        oldest = newest - KEEP
        clocks = [record for record in self.records if record[1] in _CLOCKS]
        # A record that has no time yet may still get one.
        if (
            oldest > (self.since or 0)
            and Clock(clocks, self.notes, now).time(oldest) is not None
        ):
            self.since = oldest
            self.records = [
                record
                for record in self.records
                if record[0] >= oldest
                or (record[1] in _CLOCKS and record[0] >= newest - KEEP_CLOCKS)
            ]
            self.notes = [n for n in self.notes if n[0] >= newest - KEEP_CLOCKS]

    def show(self, found: Digest, *, complete: bool) -> None:
        """Take over what is newer than what is shown.

        As long as the ring has more, what was found is not the latest.
        """
        self.newest = max(self.newest or 0, found.newest or 0) or None
        if not complete:
            return
        if found.heart_rate and found.heart_rate > (self.heart_rate or (0, 0)):
            self.heart_rate = found.heart_rate
        if found.nights:
            day = max(found.nights)
            if self.night is None or day.isoformat() >= self.night[0]:
                self.night = (day.isoformat(), found.nights[day])
                self.sent = sorted({*self.sent, *found.nights[day]})

    def start_over(self) -> None:
        """Forget the ring's records: its counter started again."""
        self.position, self.since = 0, None
        self.records, self.notes = [], []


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
