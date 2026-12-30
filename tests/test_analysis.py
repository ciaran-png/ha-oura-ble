"""From records to hours and nights: every value at the time it was measured."""

from datetime import UTC, date, datetime, timedelta, timezone
import random
from zoneinfo import ZoneInfo

import pytest

from custom_components.oura_ble.analysis import Clock, Digest, digest
from custom_components.oura_ble.protocol import Kind, Stage

from .invented import DAY, HOUR, MINUTE, Diary, believable_days

# A Tuesday, at eleven in the evening
BED = datetime(2026, 1, 6, 23, tzinfo=UTC).timestamp()
UP = BED + 8 * HOUR
NOW = UP + 2 * HOUR
WOKE_UP = date(2026, 1, 7)
STAGES = (
    [Stage.LIGHT] * 480 + [Stage.DEEP] * 240 + [Stage.REM] * 200 + [Stage.AWAKE] * 40
)


@pytest.fixture
def diary() -> Diary:
    """Return the diary of a ring whose clock was set in the evening."""
    diary = Diary(BED - 20 * DAY)
    diary.clock(BED - HOUR)
    return diary


def read(diary: Diary, now: float = NOW, since: int | None = None) -> Digest:
    clock = Clock(diary.records, [], now)
    return digest(diary.records, clock, since, now, UTC)


# The time of a record


def test_time_from_the_nearest_note(diary: Diary) -> None:
    """A clock that was wrong once, or runs a little fast, stays local."""
    diary.records.append(
        (diary.tick(UP), Kind.CLOCK, (int(UP) + 60).to_bytes(4, "little") + bytes(5))
    )
    clock = Clock(diary.records, [], NOW)
    assert clock.time(diary.tick(BED)) == BED
    assert clock.time(diary.tick(UP + 1)) == UP + 61


def test_the_counter_stands_still_while_the_ring_is_off(diary: Diary) -> None:
    """So a note is good only up to the next restart."""
    before, after = diary.tick(BED), diary.tick(BED + 100)
    diary.records.append((diary.tick(BED + 50), Kind.RESTART, bytes(13)))
    clock = Clock(diary.records, [], NOW)
    assert clock.time(before) == BED
    assert clock.time(after) is None
    # Home Assistant's own note has to do until the ring makes one.
    noted = [(after, BED + 5000)]
    assert Clock(diary.records, noted, NOW).time(after + 10) == BED + 5001
    assert Clock(diary.records, noted, NOW).time(before) == BED


def test_the_earliest_of_our_own_notes_is_the_best() -> None:
    """Each is late by the time that the ring had been on its charger."""
    diary = Diary(BED - DAY)
    late = [(BED, 8 * HOUR), (UP, 4 * HOUR), (UP + DAY, 60), (UP + 2 * DAY, 600)]
    notes = [(diary.tick(at), at + more) for at, more in late]
    for number, offset, certain in (
        (1, 8 * HOUR, False),
        (2, 4 * HOUR, False),
        (3, 60, False),
        # Two that agree
        (4, 60, True),
    ):
        clock = Clock([], notes[:number], NOW)
        for at in (BED - HOUR, UP + 3 * DAY):
            assert clock.time(diary.tick(at)) == pytest.approx(at + offset, abs=0.2)
            assert clock.certain(diary.tick(at)) is certain


def test_the_rings_own_note_is_better_than_ours(diary: Diary) -> None:
    noted = [(diary.tick(BED), BED + 900)]
    assert Clock(diary.records, noted, NOW).time(diary.tick(BED)) == BED


@pytest.mark.parametrize("wrong", [0, 1_500_000_000, int(NOW) + 3600])
def test_a_clock_that_was_never_set_does_not_count(wrong: int) -> None:
    diary = Diary(BED - DAY)
    diary.clock(wrong)
    assert (
        Clock(
            [(5, Kind.CLOCK_SET, wrong.to_bytes(4, "little") + bytes(5))], [], NOW
        ).time(5)
        is None
    )


def test_records_without_a_time_are_left_out() -> None:
    diary = Diary(BED - DAY)
    diary.night(BED, UP)
    found = read(diary)
    nothing = {key: {} for key in found.hours}
    assert found == Digest(None, None, nothing, {}, set(), None)


def test_what_has_a_guessed_time_can_be_told(diary: Diary) -> None:
    """The ring was off in between, and does not know the time since then."""
    diary.night(BED, UP)
    diary.restart(UP + 10.5 * HOUR)
    diary.night(BED + DAY, UP + DAY)
    now = UP + DAY + HOUR
    notes = [(diary.tick(UP + DAY + 660), UP + DAY + 900)]
    found = digest(diary.records, Clock(diary.records, notes, now), None, now, UTC)
    assert sorted(found.nights) == [WOKE_UP, WOKE_UP + timedelta(days=1)]
    assert found.guessed == {WOKE_UP + timedelta(days=1)}
    assert max(found.hours["heart_rate"]) == UP - HOUR
    # A second visit agrees with the first.
    notes.append((diary.tick(now), now))
    found = digest(diary.records, Clock(diary.records, notes, now), None, now, UTC)
    assert found.guessed == set()
    assert max(found.hours["heart_rate"]) == UP + DAY - HOUR


def test_nothing_is_measured_in_the_future(diary: Diary) -> None:
    diary.beats(NOW + HOUR, 60)
    assert read(diary).heart_rate is None


# Hours


def test_every_value_is_in_its_hour(diary: Diary) -> None:
    """The time of a record is that of its last value, or of the end of it."""
    three = BED + 4 * HOUR  # three o'clock
    diary.five_minutes(three + 10 * MINUTE, [(50, 40), (60, 50), (70, 60)])
    diary.temperatures(three + 30, [33.0, 34.0, 35.0])
    diary.blood_oxygen(three + 60, [90] * 60 + [98] * 61)
    diary.breathing(three - 1, 14)
    diary.breathing(three, 16)
    hours = read(diary).hours
    assert hours["heart_rate_variability"] == {three - HOUR: [40], three: [50, 60]}
    assert hours["heart_rate"] == {three - HOUR: [50] * 5, three: [60] * 5 + [70] * 5}
    assert hours["skin_temperature"] == {three - HOUR: [33.0], three: [34.0, 35.0]}
    assert hours["blood_oxygen"] == {three - HOUR: [90] * 60, three: [98] * 61}
    assert hours["respiratory_rate"] == {three - HOUR: [14], three: [16]}


def test_an_hour_with_too_little_blood_oxygen(diary: Diary) -> None:
    diary.blood_oxygen(BED + 59, [97] * 59)
    assert read(diary).hours["blood_oxygen"] == {}


@pytest.mark.parametrize("rate", [32, 41, 60, 180, 199])
def test_beats_make_a_heart_rate(diary: Diary, rate: int) -> None:
    diary.beats(BED + 59, rate, 14)
    found = read(diary)
    assert found.hours["heart_rate"][BED] == [pytest.approx(rate, abs=0.5)]
    assert found.heart_rate == (BED, rate)


def test_beats_that_do_not_agree(diary: Diary) -> None:
    """The ring marks some misread beats as good."""
    for i, rate in enumerate((60, 60, 60, 100, 40, 150)):
        diary.beats(BED + 20 + i, rate, 1)
    assert read(diary).hours["heart_rate"] == {}
    for i in range(3):
        diary.beats(BED + 30 + i, 60, 1)
    assert read(diary).hours["heart_rate"] == {BED: [60]}


def test_few_beats_and_poor_ones(diary: Diary) -> None:
    diary.beats(BED + 30, 60, 3)
    diary.beats(BED + 40, 60, 7, quality=2)
    assert read(diary).hours["heart_rate"] == {}


def test_the_newest_heart_rate(diary: Diary) -> None:
    """The middle of the last minutes, so one odd minute does not show."""
    for minute, rate in enumerate((90, 60, 61, 100, 62, 61)):
        diary.beats(BED + minute * MINUTE + 50, rate)
    assert read(diary).heart_rate == (BED + 5 * MINUTE, 61)


# Nights


def test_a_night(diary: Diary) -> None:
    diary.night(
        BED,
        UP,
        rate=lambda share: 50 if share < 0.5 else 60,
        rmssd=lambda share: 40 if share < 0.5 else 60,
        percent=lambda _: 97,
        breaths=lambda _: 15,
        stages=STAGES,
    )
    # Before and after it, and awake in between
    diary.breathing(BED - 60, 30)
    diary.breathing(BED + HOUR, 25, asleep=False)
    diary.breathing(BED + HOUR, 25, motion=120)
    diary.temperatures(UP + HOUR, [20.0] * 7)
    found = read(diary)
    assert found.nights == {
        WOKE_UP: {
            "sleep_start": BED,
            "sleep_end": UP,
            "time_in_bed": 8.0,
            "average_sleeping_heart_rate": pytest.approx(55, abs=0.2),
            "lowest_sleeping_heart_rate": 50,
            "heart_rate_variability": pytest.approx(50, abs=0.3),
            "skin_temperature": 33.0,
            "blood_oxygen": 97.0,
            "respiratory_rate": 15.0,
            "time_asleep": 7.67,
            "deep_sleep": 2.0,
            "light_sleep": 4.0,
            "rem_sleep": 1.67,
            "awake_in_bed": 0.33,
        }
    }
    assert found.newest == UP + HOUR


def test_what_a_ring_does_not_send_is_missing(diary: Diary) -> None:
    """Not zero: a night without stages is not a night without sleep."""
    diary.night(BED, UP)
    night = read(diary).nights[WOKE_UP]
    assert not {"blood_oxygen", "respiratory_rate", "time_asleep", "deep_sleep"} & set(
        night
    )


def test_a_night_belongs_to_the_day_of_waking_up(diary: Diary) -> None:
    diary.night(BED, UP)
    clock = Clock(diary.records, [], NOW)
    zones = {
        UTC: 7,
        timezone(timedelta(hours=-8)): 6,
        ZoneInfo("Pacific/Kiritimati"): 7,
        ZoneInfo("Asia/Kolkata"): 7,
    }
    for zone, day in zones.items():
        found = digest(diary.records, clock, None, NOW, zone)
        assert list(found.nights) == [date(2026, 1, day)]


def test_the_ring_changes_its_mind_about_the_end(diary: Diary) -> None:
    diary.night(BED, UP)
    diary.sleep(UP + HOUR, BED, UP + 30 * MINUTE)
    assert read(diary).nights[WOKE_UP]["sleep_end"] == UP + 30 * MINUTE


def test_a_nap_is_not_a_night(diary: Diary) -> None:
    diary.night(BED, BED + 2 * HOUR)
    assert read(diary).nights == {}


def test_the_longest_sleep_of_a_day_is_its_night(diary: Diary) -> None:
    diary.night(BED, UP)
    diary.night(UP + HOUR, UP + 5 * HOUR)
    diary.night(BED - 6 * HOUR + DAY, BED - 2 * HOUR + DAY)
    found = read(diary, NOW + 2 * DAY)
    assert found.nights[WOKE_UP]["sleep_start"] == BED


def test_a_ring_that_sleeps_on_its_charger(diary: Diary) -> None:
    """It lies still, but it has no pulse there."""
    diary.sleep(UP, BED, UP)
    assert read(diary).nights == {}


def test_a_rest_on_the_charger_before_the_night(diary: Diary) -> None:
    diary.sleep(BED - 10 * MINUTE, BED - 90 * MINUTE, BED - 20 * MINUTE)
    diary.night(BED, UP)
    assert read(diary).nights[WOKE_UP]["sleep_start"] == BED


@pytest.mark.parametrize("ends", [[4.5, 8.0], [2.5, 5.2, 8.0]])
def test_a_night_with_a_short_awakening(diary: Diary, ends: list[float]) -> None:
    """The ring ends the sleep there, and begins another."""
    start, asleep = BED, 0.0
    for end in ends:
        half_minutes = round((BED + end * HOUR - start) / 30)
        diary.night(start, BED + end * HOUR, stages=[Stage.LIGHT] * half_minutes)
        asleep += half_minutes / 120
        start = BED + end * HOUR + 12 * MINUTE
    night = read(diary).nights[WOKE_UP]
    assert (night["sleep_start"], night["sleep_end"]) == (BED, UP)
    assert night["time_in_bed"] == 8
    assert night["time_asleep"] == pytest.approx(asleep, abs=0.01)
    assert night["awake_in_bed"] == pytest.approx(0.2 * (len(ends) - 1), abs=0.01)


def test_a_night_with_a_short_awakening_and_the_stages_of_a_part(diary: Diary) -> None:
    """Half of the stages would pass for a short sleep."""
    diary.night(BED, BED + 4 * HOUR, stages=[Stage.LIGHT] * 480)
    diary.night(BED + 4.2 * HOUR, UP)
    night = read(diary).nights[WOKE_UP]
    assert night["time_in_bed"] == 8
    assert "time_asleep" not in night
    # Then the ring sends them for the whole night.
    diary.stages(UP + 20 * MINUTE, STAGES)
    assert read(diary).nights[WOKE_UP]["time_asleep"] == 7.67


def test_two_sleeps_an_hour_apart(diary: Diary) -> None:
    diary.night(BED, BED + 3.5 * HOUR)
    diary.night(BED + 4.5 * HOUR, UP + HOUR)
    assert read(diary).nights[WOKE_UP]["sleep_start"] == BED + 4.5 * HOUR


def test_the_ring_changes_its_mind_about_the_start(diary: Diary) -> None:
    """The same sleep twice is not twice as long."""
    diary.night(BED, UP, stages=STAGES)
    diary.sleep(UP + HOUR, BED + 20 * MINUTE, UP + 5 * MINUTE)
    night = read(diary).nights[WOKE_UP]
    assert (night["time_in_bed"], night["time_asleep"]) == (8, 7.67)


def test_stages_belong_to_the_sleep_before_them(diary: Diary) -> None:
    """Two nights of the same length, and the stages of both."""
    other = [Stage.LIGHT] * 960
    diary.night(BED, UP, stages=STAGES)
    diary.night(BED + DAY - 60, UP + DAY - 60, stages=other)
    found = read(diary, NOW + DAY)
    asleep = [night["time_asleep"] for night in found.nights.values()]
    assert asleep == [7.67, 8.0]


def test_a_night_whose_stages_are_missing(diary: Diary) -> None:
    diary.night(BED, UP)
    diary.night(BED + DAY - 60, UP + DAY - 60, stages=STAGES)
    first, second = read(diary, NOW + DAY).nights.values()
    assert "time_asleep" not in first
    assert second["time_asleep"] == 7.67


def test_stages_that_are_written_again(diary: Diary) -> None:
    diary.night(BED, UP, stages=STAGES)
    diary.stages(UP + HOUR, [Stage.LIGHT] * 960)
    assert read(diary).nights[WOKE_UP]["time_asleep"] == 8.0


def test_stages_that_come_under_two_tags(diary: Diary) -> None:
    """The same pages twice are one night, not two."""
    diary.night(BED, UP)
    pages = Diary(diary.born)
    pages.stages(UP + HOUR, STAGES, Kind.STAGES)
    pages.stages(UP + HOUR, STAGES, Kind.STAGES_TOO)
    half = len(pages.records) // 2
    for tick, records in enumerate(
        zip(pages.records[:half], pages.records[half:], strict=True)
    ):
        diary.records += [
            (diary.tick(UP + HOUR) + tick, kind, body) for _, kind, body in records
        ]
    assert read(diary).nights[WOKE_UP]["time_asleep"] == 7.67


@pytest.mark.parametrize("page", [0, 7])
def test_stages_with_a_page_missing(diary: Diary, page: int) -> None:
    """A Gen 3 sends whole pages, so without one they may still be long enough."""
    diary.night(BED, UP, stages=STAGES + [Stage.AWAKE] * (-len(STAGES) % 52))
    diary.records = [
        r for r in diary.records if not (r[1] == Kind.STAGES and r[2][0] == page)
    ]
    assert "time_asleep" not in read(diary).nights[WOKE_UP]


def test_stages_of_another_length(diary: Diary) -> None:
    diary.night(BED, UP, stages=STAGES[:600])
    assert "time_asleep" not in read(diary).nights[WOKE_UP]


# Dropped records


def test_what_began_before_the_records_is_left_out(diary: Diary) -> None:
    """It was complete before the older records were dropped."""
    diary.night(BED, UP)
    since = diary.tick(BED + 90 * MINUTE)
    found = read(diary, since=since)
    assert found.nights == {}
    assert min(found.hours["heart_rate"]) == BED + 2 * HOUR


def test_two_weeks() -> None:
    zone = ZoneInfo("America/New_York")
    diary = believable_days(NOW, 14, zone)
    found = digest(diary.records, Clock(diary.records, [], NOW), None, NOW, zone)
    assert len(found.nights) >= 13
    for night in found.nights.values():
        in_bed = night["time_asleep"] + night["awake_in_bed"]
        assert in_bed == pytest.approx(night["time_in_bed"], abs=0.03)
        assert (
            40
            <= night["lowest_sleeping_heart_rate"]
            < night["average_sleeping_heart_rate"]
            < 65
        )


def test_nonsense_breaks_nothing(diary: Diary) -> None:
    """A record that upset the analysis would do so after every visit."""
    chance = random.Random(3)
    for _ in range(5000):
        body = chance.randbytes(chance.randint(0, 14))
        diary.records.append(
            (chance.randrange(1 << 32), chance.choice(list(Kind)), body)
        )
    read(diary)
