"""The measurements in the long-term statistics, in the hours they belong to."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from homeassistant.components.recorder import Recorder, get_instance
from homeassistant.components.recorder.statistics import (
    list_statistic_ids,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

from .helpers import Clock, MockConfigEntry, async_wait_recording_done
from .invented import DAY, HOUR, MINUTE, Diary, believable_days
from .simulated_ring import SimulatedAdapter, SimulatedRing

type SetUp = Callable[[SimulatedRing], Awaitable[MockConfigEntry]]
type Rows = dict[str, list[tuple[datetime, float, float, float]]]


@pytest.fixture
async def mock_recorder_before_hass(async_test_recorder: Any) -> None:
    """Have a recorder ready before Home Assistant is."""


async def visit(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    """Hear the ring, and read it."""
    adapter.hear(ring)
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)


async def written(hass: HomeAssistant, entry: MockConfigEntry) -> Rows:
    """Return start, mean, lowest and highest of everything that is there."""
    prefix = f"oura_ble:{entry.unique_id}_"
    found = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        None,
        "hour",
        None,
        {"mean", "min", "max"},
    )
    return {
        key.removeprefix(prefix): [
            (
                dt_util.as_local(dt_util.utc_from_timestamp(row["start"])),
                row["mean"],
                row["min"],
                row["max"],
            )
            for row in rows
        ]
        for key, rows in found.items()
    }


def yesterday(clock: Clock, hour: float, zone: str = "US/Pacific") -> float:
    """Return a time of yesterday. The test Home Assistant is in California."""
    now = datetime.fromtimestamp(clock.time(), ZoneInfo(zone))
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight - timedelta(days=1)).timestamp() + hour * HOUR


async def test_every_hour_has_what_was_measured_in_it(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    one = yesterday(clock, 1)
    diary = Diary(one - 20 * DAY)
    diary.clock(one - HOUR)
    diary.night(
        one,
        one + 4 * HOUR,
        # A different one in every hour
        rate=lambda share: 50 + int(share * 3.999),
        rmssd=lambda share: 40 if share < 0.5 else 60,
        degrees=lambda share: 32 + int(share * 3.999) / 2,
        percent=lambda _: 96,
        breaths=lambda _: 15,
    )
    diary.beats(one + 8 * HOUR + 10 * MINUTE, 100)
    ring.records = diary.records
    entry = await set_up(ring)
    await visit(hass, adapter, ring)
    rows = await written(hass, entry)

    def hours(key: str) -> dict[int, tuple[float, float, float]]:
        return {start.hour: tuple(values) for start, *values in rows[key]}

    rates = hours("heart_rate")
    assert sorted(rates) == [1, 2, 3, 4, 9]
    assert [round(mean) for mean, _, _ in rates.values()] == [50, 51, 52, 53, 100]
    assert rates[9] == (100, 100, 100)
    assert [round(v[0]) for v in hours("heart_rate_variability").values()][:4] == [
        40,
        40,
        60,
        60,
    ]
    assert hours("skin_temperature")[2] == pytest.approx((32.5, 32, 32.5), abs=0.01)
    assert hours("blood_oxygen")[3] == (96, 96, 96)
    assert hours("respiratory_rate")[1] == (15, 15, 15)

    # A night is at noon of the day of waking up.
    noon = dt_util.as_local(dt_util.utc_from_timestamp(yesterday(clock, 12)))
    nights = {key: rows[key] for key in rows if key.startswith("night_")}
    assert {start for found in nights.values() for start, *_ in found} == {noon}
    assert {key: found[0][1] for key, found in nights.items()} == {
        "night_time_in_bed": 4,
        "night_average_sleeping_heart_rate": pytest.approx(51.5, abs=0.1),
        "night_lowest_sleeping_heart_rate": 50,
        "night_heart_rate_variability": pytest.approx(50, abs=0.5),
        "night_skin_temperature": pytest.approx(32.75, abs=0.3),
        "night_blood_oxygen": 96,
        "night_respiratory_rate": 15,
    }


async def test_a_counter_far_ahead_hides_nothing(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """One record is damaged. The next night is written all the same."""
    now = clock.time()
    diary = Diary(now - 20 * DAY)
    diary.clock(now - 10 * HOUR)
    diary.night(now - 9 * HOUR, now - HOUR)
    diary.beats(now + 10 * DAY, 60)
    ring.records = diary.records
    entry = await set_up(ring)
    await visit(hass, adapter, ring)
    clock.forward(DAY)
    diary.night(now + 15 * HOUR, now + 23 * HOUR)
    await visit(hass, adapter, ring)
    rows = (await written(hass, entry))["night_time_in_bed"]
    assert [mean for _, mean, _, _ in rows] == [8, 8]


@pytest.mark.parametrize("days", [0, 172])
async def test_nothing_is_written_twice(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    days: int,
) -> None:
    """Visits that overlap, a restart in between, and the whole ring once more.

    After 172 days the clocks go back, so one hour of the night comes twice.
    """
    clock.forward(days * DAY)
    zone = dt_util.get_default_time_zone()
    ring.records = believable_days(clock.time(), 3, zone).records
    entry = await set_up(ring)
    await visit(hass, adapter, ring)
    rows = await written(hass, entry)
    assert len(rows["night_time_in_bed"]) >= 3
    for found in rows.values():
        starts = [start.timestamp() for start, *_ in found]
        assert len(starts) == len(set(starts))
    ones = [start for start, *_ in rows["heart_rate"] if start.hour == 1]
    assert {start.fold for start in ones} == ({0, 1} if days else {0})

    for start_over in (False, True):
        assert await hass.config_entries.async_reload(entry.entry_id)
        if start_over:
            entry.runtime_data.data.start_over()
        entry.runtime_data.data.next_visit = 0
        await visit(hass, adapter, ring)
        assert await written(hass, entry) == rows


async def test_an_hour_that_was_read_halfway(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The next visit brings the rest of it."""
    nine = yesterday(clock, 9)
    diary = Diary(nine - 20 * DAY)
    diary.clock(nine)
    diary.beats(nine + 10 * MINUTE, 60)
    ring.records = diary.records
    entry = await set_up(ring)
    await visit(hass, adapter, ring)
    assert [row[1:] for row in (await written(hass, entry))["heart_rate"]] == [
        (60, 60, 60)
    ]
    diary.beats(nine + 50 * MINUTE, 80)
    clock.forward(HOUR)
    await visit(hass, adapter, ring)
    (row,) = (await written(hass, entry))["heart_rate"]
    assert row[0].hour == 9
    assert row[1:] == pytest.approx((70, 60, 80), abs=0.1)


async def test_a_ring_that_does_not_know_the_time(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """A row cannot be taken back, so nothing is written under a guessed time."""
    nine = yesterday(clock, 9)
    diary = Diary(nine - 20 * DAY)
    diary.restart(nine - 9 * HOUR)
    diary.night(nine - 8 * HOUR, nine - 2 * HOUR)
    for minutes in range(10, 190, 10):
        diary.beats(nine + minutes * MINUTE, 70)
    ring.records = diary.records
    entry = await set_up(ring)
    # It has been on its charger since noon, or longer.
    for _ in range(3):
        await visit(hass, adapter, ring)
        assert await written(hass, entry) == {}
        clock.forward(HOUR)
    # The app connects.
    diary.clock(clock.time() - MINUTE)
    await visit(hass, adapter, ring)
    rows = await written(hass, entry)
    assert [row[0].hour for row in rows["heart_rate"]] == [*range(1, 7), 9, 10, 11]
    assert [row[1] for row in rows["night_time_in_bed"]] == [6]


async def test_a_ring_that_never_knows_the_time(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Then two visits have to agree about it."""
    clock.forward(yesterday(clock, 9) + 2 * DAY - clock.time())
    diary = Diary(clock.time() - 20 * DAY)
    diary.restart(clock.time())
    ring.records = diary.records
    entry = await set_up(ring)
    # Minutes since the last record, and the hours that are written then
    for waited, hours in ((5, []), (45, []), (5, [9, 11, 13])):
        for _ in range(5):
            clock.forward(10 * MINUTE)
            diary.beats(clock.time(), 70)
        clock.forward(waited * MINUTE)
        await visit(hass, adapter, ring)
        found = (await written(hass, entry)).get("heart_rate", [])
        assert [row[0].hour for row in found] == hours
        clock.forward((70 - waited) * MINUTE)


async def test_a_visit_that_breaks_off_is_written_too(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The first visits after the setup bring the oldest days."""
    zone = dt_util.get_default_time_zone()
    ring.records = believable_days(clock.time(), 3, zone).records
    ring.breaks_after = 1500
    entry = await set_up(ring)
    await visit(hass, adapter, ring)
    some = await written(hass, entry)
    ring.breaks_after = None
    clock.forward(MINUTE)
    await visit(hass, adapter, ring)
    rows = await written(hass, entry)
    assert 0 < len(some["heart_rate"]) < len(rows["heart_rate"])
    # Read in one go, it is the same.
    entry.runtime_data.data.start_over()
    clock.forward(HOUR)
    await visit(hass, adapter, ring)
    assert await written(hass, entry) == rows


@pytest.mark.parametrize(
    "zone",
    [
        "America/Los_Angeles",
        "Asia/Kolkata",
        "Australia/Lord_Howe",
        "Pacific/Kiritimati",
        "Pacific/Pago_Pago",
        "UTC",
    ],
)
async def test_a_night_belongs_to_the_day_of_waking_up(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    zone: str,
) -> None:
    await hass.config.async_set_time_zone(zone)
    six = yesterday(clock, 6, zone)
    diary = Diary(six - 20 * DAY)
    diary.clock(six - 10 * HOUR)
    diary.night(six - 8 * HOUR, six)
    ring.records = diary.records
    entry = await set_up(ring)
    await visit(hass, adapter, ring)
    ((start, *_),) = (await written(hass, entry))["night_time_in_bed"]
    day = datetime.fromtimestamp(six, ZoneInfo(zone)).date()
    assert start.astimezone(ZoneInfo(zone)).date() == day


async def test_the_names(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The owner's name for the ring tells two rings apart in a graph."""
    ring.records = believable_days(clock.time(), 2, dt_util.UTC).records
    entry = await set_up(ring)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    dr.async_get(hass).async_update_device(device.id, name_by_user="Blue ring")
    await visit(hass, adapter, ring)
    found = await get_instance(hass).async_add_executor_job(list_statistic_ids, hass)
    names = {each["name"]: each for each in found if each["source"] == "oura_ble"}
    assert set(names) == {
        f"Blue ring {name}"
        for name in (
            "average sleeping heart rate per night",
            "awake in bed per night",
            "blood oxygen",
            "blood oxygen per night",
            "deep sleep per night",
            "heart rate",
            "heart rate variability",
            "heart rate variability per night",
            "light sleep per night",
            "lowest sleeping heart rate per night",
            "REM sleep per night",
            "respiratory rate",
            "respiratory rate per night",
            "skin temperature",
            "skin temperature per night",
            "time asleep per night",
            "time in bed per night",
        )
    }
    assert names["Blue ring heart rate"]["statistics_unit_of_measurement"] == "bpm"
    assert names["Blue ring deep sleep per night"]["unit_class"] == "duration"
    assert names["Blue ring skin temperature"]["unit_class"] == "temperature"
    # And no sensor but the battery has statistics of its own.
    assert [each["statistic_id"] for each in found if each["name"] is None] == [
        "sensor.oura_ring_battery"
    ]
