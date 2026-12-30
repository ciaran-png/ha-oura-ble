"""Invented days and nights, stored the way a ring stores them.

All of it is made up. It only has to look like a person, so that the pictures
of the demo make sense and the sums in the tests can be checked.
"""

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta, tzinfo
from math import cos, pi, sin
import random
import struct

from custom_components.oura_ble.protocol import TICKS, Kind, Stage
from custom_components.oura_ble.session import Event

MINUTE = 60
HOUR = 3600
DAY = 24 * HOUR

# Share of a night from 0 to 1, and a value
type Course = Callable[[float], float]


class Diary:
    """Writes records with a counter that began at ``born``."""

    def __init__(self, born: float) -> None:
        """Start with nothing."""
        self.born = born
        self.records: list[Event] = []

    def tick(self, at: float) -> int:
        """Return the counter at a time."""
        return round((at - self.born) * TICKS)

    def add(self, at: float, kind: int, body: bytes) -> None:
        """Write a record. Its time is that of its last value."""
        assert len(body) <= 14
        self.records.append((self.tick(at), kind, body))

    def restart(self, at: float) -> None:
        """Write that the ring was off."""
        self.add(at, Kind.RESTART, bytes(13))

    def clock(self, at: float, kind: Kind = Kind.CLOCK_SET) -> None:
        """Write what time it is."""
        self.add(at, kind, struct.pack("<IIb", int(at), 0, 2))

    def five_minutes(self, at: float, pairs: Iterable[tuple[int, int]]) -> None:
        """Write heart rate and variability, five minutes apart."""
        self.add(at, Kind.FIVE_MINUTES, bytes(v for pair in pairs for v in pair))

    def beats(self, at: float, rate: float, number: int = 7, quality: int = 1) -> None:
        """Write some beats in a row, seven to a record."""
        interval = round(60_000 / rate)
        beat = bytes((interval >> 3, interval & 7 | quality << 3))
        for rest in range(number, 0, -7):
            self.add(at, Kind.BEATS, beat * min(7, rest))
            at -= 7 * interval / 1000

    def temperatures(self, at: float, degrees: Sequence[float]) -> None:
        """Write skin temperatures, half a minute apart."""
        values = [round(value * 100) for value in degrees]
        self.add(at, Kind.TEMPERATURE, struct.pack(f"<{len(values)}h", *values))

    def blood_oxygen(self, at: float, percent: Sequence[int]) -> None:
        """Write blood oxygen, a second apart, 13 values to a record."""
        for end in range(len(percent), 0, -13):
            values = percent[max(0, end - 13) : end]
            self.add(at, Kind.BLOOD_OXYGEN, bytes((0, *values)))
            at -= 13

    def breathing(
        self, at: float, breaths: float, *, asleep: bool = True, motion: int = 0
    ) -> None:
        """Write breaths per minute."""
        body = bytes((100, 0, 0, 0, round(breaths * 8), 0, motion, asleep, 0, 0))
        self.add(at, Kind.BREATHING, body)

    def stages(
        self, at: float, stages: Sequence[Stage], kind: Kind = Kind.STAGES
    ) -> None:
        """Write the stages of a sleep, half a minute each, 52 on a page."""
        for page in range(0, len(stages), 52):
            rest = [*stages[page : page + 52]]
            rest += [Stage.AWAKE] * (-len(rest) % 4)
            packed = bytes(
                rest[i] << 6 | rest[i + 1] << 4 | rest[i + 2] << 2 | rest[i + 3]
                for i in range(0, len(rest), 4)
            )
            self.add(at, kind, bytes((page // 52,)) + packed)

    def sleep(self, at: float, start: float, end: float) -> None:
        """Write from when to when the wearer slept."""
        body = struct.pack("<II", self.tick(start), self.tick(end))
        self.add(at, Kind.SLEEP, body)

    def night(
        self,
        start: float,
        end: float,
        *,
        rate: Course = lambda _: 60,
        rmssd: Course = lambda _: 50,
        degrees: Course = lambda _: 33.0,
        percent: Course | None = None,
        breaths: Course | None = None,
        stages: Sequence[Stage] | None = None,
    ) -> None:
        """Write a whole night. What is None is not sent by every ring."""

        def times(step: float, number: int) -> Iterable[tuple[float, list[float]]]:
            """Return the end of every record, and the share of its values.

            A value stands for the step before it, so its share is that of the
            middle of the step.
            """
            at = start + step * number
            while at <= end:
                values = (at - (number - 0.5 - i) * step for i in range(number))
                yield at, [(value - start) / (end - start) for value in values]
                at += step * number

        for at, shares in times(5 * MINUTE, 6):
            self.five_minutes(at, [(round(rate(s)), round(rmssd(s))) for s in shares])
        for at, shares in times(MINUTE, 1):
            self.beats(at - 5, rate(shares[0]))
        for at, shares in times(30, 7):
            self.temperatures(at, [degrees(s) for s in shares])
        for at, shares in times(5 * MINUTE, 1):
            if percent:
                self.blood_oxygen(at, [round(percent(shares[0]))] * 13)
            if breaths:
                self.breathing(at, breaths(shares[0]))
        self.sleep(end + 10 * MINUTE, start, end)
        if stages:
            self.stages(end + 11 * MINUTE, stages)


def believable_stages(minutes: int, chance: random.Random) -> list[Stage]:
    """Return a night in cycles: deep sleep early, dreams toward the morning."""
    out: list[Stage] = [Stage.AWAKE] * chance.randint(8, 24)
    cycle = 0
    while len(out) < 2 * minutes:
        deep = max(0, 38 - 11 * cycle) + chance.randint(-6, 6)
        rem = 8 + 10 * cycle + chance.randint(-5, 5)
        out += [Stage.LIGHT] * chance.randint(28, 44)
        out += [Stage.DEEP] * max(0, 2 * deep)
        out += [Stage.LIGHT] * chance.randint(24, 40)
        out += [Stage.REM] * (2 * max(4, rem))
        out += [Stage.AWAKE] * chance.randint(1, 9)
        cycle += 1
    return out[: 2 * minutes]


def believable_days(now: float, days: int, zone: tzinfo, seed: int = 4) -> Diary:
    """Return the records of the last days of a wearer who does not exist."""
    chance = random.Random(seed)
    today = datetime.fromtimestamp(now, zone).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    first = today - timedelta(days=days)
    diary = Diary(first.timestamp() - 30 * DAY)
    awake = first.timestamp()
    # The last round only writes what there is of today.
    for number in range(days + 2):
        # Around midnight, and an hour later at the weekend
        midnight = first + timedelta(days=number)
        late = 50 * MINUTE if midnight.weekday() >= 5 else 0
        start = midnight.timestamp() + chance.gauss(-35, 18) * MINUTE + late
        end = start + chance.gauss(7.7, 0.5) * HOUR
        _day(diary, awake, min(start, now), chance)
        if end + 15 * MINUTE > now:
            break
        good = chance.random()
        low = 53 - 4 * good + chance.uniform(-1, 1)
        high = 34 + 28 * good + chance.uniform(-3, 3)
        warm = chance.gauss(35.1, 0.2)
        diary.night(
            start,
            end,
            # Falls until an hour or two before waking up
            rate=lambda s, low=low: (
                low + 9 * (1 - sin(pi * min(1, s * 0.75))) + chance.gauss(0, 0.9)
            ),
            rmssd=lambda s, high=high: max(
                12, high * (0.75 + 0.35 * s) + 9 * sin(11 * s) + chance.gauss(0, 5)
            ),
            degrees=lambda s, warm=warm: (
                warm + 0.55 * sin(pi * s) + 0.12 * cos(17 * s) + chance.gauss(0, 0.03)
            ),
            percent=lambda _: chance.choice((95, 96, 96, 97, 97, 97, 98)),
            breaths=lambda _: chance.gauss(14.4, 0.4),
            stages=believable_stages(round((end - start) / MINUTE), chance),
        )
        diary.clock(end + 25 * MINUTE)
        awake = end
    return diary


def _day(diary: Diary, start: float, end: float, chance: random.Random) -> None:
    """Write some beats every few minutes: calm, a walk or two, one workout."""
    busy = {
        start + (end - start) * share: (length * MINUTE, more)
        for share, length, more in (
            (0.12, 20, 22),
            (chance.uniform(0.3, 0.5), 25, 26),
            (chance.uniform(0.65, 0.8), 45, 62),
        )
    }
    at = start + 5 * MINUTE
    while at < end:
        rate = 68 + 7 * sin((at - start) / 5200) + chance.gauss(0, 3)
        for begin, (length, more) in busy.items():
            if begin < at < begin + length:
                rate += more * sin(pi * (at - begin) / length)
        diary.beats(at, rate)
        at += 5 * MINUTE
