"""From stored records to measurements with a time, and to hours and nights.

Nothing here needs Home Assistant. How a record gets its time and how a night
is found follows oura-ring-local-home-assistant; its notice is in protocol.py.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, tzinfo
from statistics import fmean, median
from typing import NamedTuple

from . import protocol
from .protocol import TICKS, Kind, Stage
from .session import Event

HOUR = 3600
# The start of 2025. A ring that says less never had its clock set.
EARLIEST = 1_735_689_600
# A shorter sleep is a nap.
NIGHT = 3 * HOUR
# A ring may take a rest on its charger for sleep, but it has no pulse there.
WORN_MINUTES = 30
# A minute has a heart rate if at least this many beats, and this share of
# them, are within a fifth of their median.
BEATS = 4
AGREEING = 0.6
# Fewer seconds than this say nothing about an hour or a night.
OXYGEN_SECONDS = 60
# The ring sorts a sleep into half minutes of a stage after it has ended. It
# sends them in pages of 26 minutes, so they do not cover it to the minute.
STAGE = 30
STAGES_WITHIN = 24 * HOUR
STAGES_OFF_BY = HOUR / 2

# What is averaged by the hour
HOURLY = (
    "heart_rate",
    "heart_rate_variability",
    "skin_temperature",
    "blood_oxygen",
    "respiratory_rate",
)

# A tick, and the time it was in seconds since 1970
type Note = tuple[int, float]
# Time and value
type Series = list[tuple[float, float]]
# Start and end
type Sleep = tuple[float, float]
# The stages of a sleep by the number of their page
type Pages = dict[int, list[Stage]]


class Digest(NamedTuple):
    """What a set of stored records says."""

    # Time and value of the newest reading
    heart_rate: tuple[float, float] | None
    # When the newest measurement was taken
    newest: float | None
    # Measurement, start of the hour, values
    hours: dict[str, dict[int, list[float]]]
    # By the date of waking up
    nights: dict[date, dict[str, float]]


class Clock:
    """Turns the ring's counter into time.

    The ring notes the time when its clock is set, which the Oura app does at
    every connection, and now and then by itself. The counter stands still
    while the ring is off, so a note only holds until the next restart.

    Where the ring has no note, Home Assistant's own have to do: the newest
    record of a visit, and when it was read. They are late by the age of that
    record, which is short for a ring that has just been put on its charger.
    """

    def __init__(
        self, records: Iterable[Event], notes: Iterable[Note], now: float
    ) -> None:
        """Collect the notes of the ring and of Home Assistant."""
        records = list(records)
        self._restarts = sorted(t for t, kind, _ in records if kind == Kind.RESTART)
        read = (
            (tick, time)
            for tick, kind, body in records
            if kind in (Kind.CLOCK_SET, Kind.CLOCK)
            and (time := protocol.read_clock(body)) is not None
            and EARLIEST <= time <= now + 300
        )
        self._notes = self._by_stretch(notes) | self._by_stretch(read)

    def _stretch(self, tick: int) -> int:
        return bisect_right(self._restarts, tick)

    def _by_stretch(self, notes: Iterable[Note]) -> dict[int, list[Note]]:
        out: dict[int, list[Note]] = defaultdict(list)
        for note in sorted(notes):
            out[self._stretch(note[0])].append(note)
        return out

    def time(self, tick: int) -> float | None:
        """Return the time of a tick in seconds since 1970. None: not known."""
        if not (notes := self._notes.get(self._stretch(tick))):
            return None
        i = bisect_left(notes, (tick, 0))
        near, time = min(notes[max(i - 1, 0) : i + 1], key=lambda n: abs(n[0] - tick))
        return time + (tick - near) / TICKS


class _Measurements:
    """What was measured, and when."""

    def __init__(self) -> None:
        self.series: dict[str, Series] = defaultdict(list)
        # By the minute since 1970, in beats per minute
        self.beats: dict[int, list[float]] = defaultdict(list)
        # First and last tick
        self.sleeps: dict[int, int] = {}
        self.staged: list[tuple[float, Pages]] = []

    def add(self, at: float, kind: int, body: bytes) -> None:
        """Take a record. Its time is that of its last value."""
        match kind:
            case Kind.FIVE_MINUTES:
                # Each average gets the time of the middle of its five minutes.
                pairs = _ending(at - 150, 300, protocol.read_five_minutes(body))
                self._add("five_minutes", [(t, rate) for t, (rate, _) in pairs])
                self._add("heart_rate_variability", [(t, ms) for t, (_, ms) in pairs])
            case Kind.BEATS:
                for interval, good in reversed(protocol.read_beats(body)):
                    if good:
                        self.beats[int(at // 60)].append(60_000 / interval)
                    at -= interval / 1000
            case Kind.TEMPERATURE:
                degrees = protocol.read_temperatures(body)
                self._add("skin_temperature", _ending(at, 30, degrees))
            case Kind.BLOOD_OXYGEN:
                percent = protocol.read_blood_oxygen(body)
                self._add("blood_oxygen", _ending(at, 1, percent))
            case Kind.BREATHING:
                self._add("respiratory_rate", [(at, protocol.read_breathing(body))])
            case Kind.SLEEP:
                if sleep := protocol.read_sleep(body):
                    # The ring may change its mind about the end.
                    self.sleeps[sleep[0]] = sleep[1]
            case Kind.STAGES | Kind.STAGES_TOO:
                if page := protocol.read_stages(body):
                    number, stages = page
                    if self.staged and number > min(self.staged[-1][1]):
                        pages = self.staged.pop()[1] | {number: stages}
                    else:
                        pages = {number: stages}
                    self.staged.append((at, pages))

    def _add(self, key: str, found: Iterable[tuple[float, float | None]]) -> None:
        self.series[key] += [(t, value) for t, value in found if value is not None]

    def heart_rate(self) -> Series:
        """Return the heart rate of every minute that has one.

        An average stands for the five minutes around it. Single beats are
        finer, but the ring also marks some misread ones as good, so most of a
        minute have to agree.
        """
        out: dict[int, float] = {}
        for t, rate in self.series["five_minutes"]:
            first = int((t - 150) // 60)
            out |= dict.fromkeys(range(first, first + 5), rate)
        for minute, rates in self.beats.items():
            middle = median(rates)
            agreeing = sum(abs(rate - middle) <= middle / 5 for rate in rates)
            if agreeing >= max(BEATS, AGREEING * len(rates)):
                out[minute] = middle
        return [(minute * 60, rate) for minute, rate in sorted(out.items())]

    def within(self, key: str, start: float, end: float) -> list[float]:
        """Return the values of a stretch of time."""
        return [value for t, value in self.series[key] if start <= t <= end]

    def stages(self, sleeps: Iterable[Sleep]) -> dict[Sleep, list[Stage]]:
        """Return the stages of every sleep that has any.

        They do not say which sleep they are from. It is the last one before
        them that is about as long. The ring may write them again later.
        """
        out: dict[Sleep, list[Stage]] = {}
        for written, pages in self.staged:
            numbers = sorted(pages)
            stages = [stage for number in numbers for stage in pages[number]]
            fitting = [
                (start, end)
                for start, end in sleeps
                if 0 <= written - end < STAGES_WITHIN
                and abs(len(stages) * STAGE - (end - start)) < STAGES_OFF_BY
            ]
            no_gap = numbers[-1] - numbers[0] == len(numbers) - 1
            if fitting and no_gap:
                out[max(fitting, key=lambda sleep: sleep[1])] = stages
        return out

    def night(
        self, start: float, end: float, stages: list[Stage] | None
    ) -> dict[str, float]:
        """Return the figures of a night. What the ring did not send is left out."""
        out = {
            "sleep_start": start,
            "sleep_end": end,
            "time_in_bed": _hours(end - start),
        }
        if rates := self.within("five_minutes", start, end):
            out["average_sleeping_heart_rate"] = round(fmean(rates), 1)
            out["lowest_sleeping_heart_rate"] = min(rates)
        if ms := self.within("heart_rate_variability", start, end):
            out["heart_rate_variability"] = round(fmean(ms), 1)
        if degrees := self.within("skin_temperature", start, end):
            out["skin_temperature"] = round(median(degrees), 2)
        percent = self.within("blood_oxygen", start, end)
        if len(percent) >= OXYGEN_SECONDS:
            out["blood_oxygen"] = round(fmean(percent), 1)
        if breaths := self.within("respiratory_rate", start, end):
            out["respiratory_rate"] = round(fmean(breaths), 1)
        if stages:
            spent = {stage: stages.count(stage) * STAGE for stage in Stage}
            out |= {
                "time_asleep": _hours(sum(spent.values()) - spent[Stage.AWAKE]),
                "deep_sleep": _hours(spent[Stage.DEEP]),
                "light_sleep": _hours(spent[Stage.LIGHT]),
                "rem_sleep": _hours(spent[Stage.REM]),
                "awake_in_bed": _hours(spent[Stage.AWAKE]),
            }
        return out


def digest(
    records: Iterable[Event], clock: Clock, since: int | None, now: float, zone: tzinfo
) -> Digest:
    """Work out what the sensors and the statistics show.

    ``since`` is the tick before which records were dropped. An hour or a night
    that began earlier is left out: it was complete the last time.
    """
    whole = (clock.time(since) if since else None) or 0
    found = _Measurements()
    for tick, kind, body in sorted(records):
        if (at := clock.time(tick)) is not None and at <= now:
            found.add(at, kind, body)
    rates = found.series["heart_rate"] = found.heart_rate()

    hours: dict[str, dict[int, list[float]]] = {}
    for key in HOURLY:
        by_hour: dict[int, list[float]] = defaultdict(list)
        for t, value in found.series[key]:
            by_hour[int(t // HOUR) * HOUR].append(value)
        least = OXYGEN_SECONDS if key == "blood_oxygen" else 1
        hours[key] = {
            hour: values
            for hour, values in sorted(by_hour.items())
            if hour >= whole and len(values) >= least
        }

    sleeps = [
        (start, end)
        for first, last in found.sleeps.items()
        if (start := clock.time(first)) is not None
        and (end := clock.time(last)) is not None
    ]
    # The longest sleep of a day is its night.
    nights: dict[date, Sleep] = {}
    for start, end in sorted(sleeps, key=lambda sleep: sleep[1] - sleep[0]):
        if (
            start >= whole
            and end - start >= NIGHT
            and len(found.within("heart_rate", start, end)) >= WORN_MINUTES
        ):
            nights[datetime.fromtimestamp(end, zone).date()] = (start, end)
    stages = found.stages(sleeps)

    return Digest(
        heart_rate=(
            rates[-1][0],
            round(median(rate for t, rate in rates if t > rates[-1][0] - 300)),
        )
        if rates
        else None,
        newest=max((t for s in found.series.values() for t, _ in s), default=None),
        hours=hours,
        nights={
            day: found.night(*sleep, stages.get(sleep))
            for day, sleep in sorted(nights.items())
        },
    )


def _hours(seconds: float) -> float:
    return round(seconds / HOUR, 2)


def _ending[T](end: float, step: float, values: list[T]) -> list[tuple[float, T]]:
    return [(end - (len(values) - 1 - i) * step, v) for i, v in enumerate(values)]
