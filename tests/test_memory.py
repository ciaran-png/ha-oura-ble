"""What is kept from one visit to the next."""

from datetime import UTC, date, datetime
import json

from custom_components.oura_ble.analysis import Digest
from custom_components.oura_ble.memory import Memory
from custom_components.oura_ble.protocol import Kind
from custom_components.oura_ble.session import Event

from .invented import DAY, HOUR, MINUTE, Diary

BED = datetime(2026, 1, 6, 23, tzinfo=UTC).timestamp()
UP = BED + 8 * HOUR


def nights(number: int) -> Diary:
    diary = Diary(BED - 20 * DAY)
    for day in range(number):
        diary.clock(BED + day * DAY - HOUR)
        diary.night(BED + day * DAY, UP + day * DAY, rate=lambda _, day=day: 50 + day)
    return diary


def without_a_time(diary: Diary) -> list[Event]:
    """Return the records of a ring that was off, and was not told the time."""
    records = [r for r in diary.records if r[1] != Kind.CLOCK_SET]
    return [(diary.tick(BED - HOUR), Kind.RESTART, bytes(13)), *records]


def stored(memory: Memory) -> Memory:
    """Return what is left of it after a restart."""
    return Memory.load(json.loads(json.dumps(memory.dump())))


def drop_old(memory: Memory, now: float) -> Digest:
    """Work out what the records say, and drop the old ones."""
    found = memory.digest(now, UTC)
    memory.drop_old(found.tick, now)
    return found


def test_nothing_was_stored() -> None:
    assert Memory.load(None) == Memory()


def test_a_restart_changes_nothing() -> None:
    memory = Memory(battery=80, firmware="9.8.7", last_read=UP, notes=[(5, 1.5)])
    memory.add(nights(1).records, 77)
    memory.show(memory.digest(UP + HOUR, UTC), complete=True)
    again = stored(memory)
    assert again == memory
    assert again.night
    assert again.night[0] == "2026-01-07"
    # What was shown is still newer than the same records.
    again.show(again.digest(UP + HOUR, UTC), complete=True)
    assert again == memory


def test_what_the_first_version_stored() -> None:
    """It did not note where its records begin. The night goes on all the same."""
    records = nights(1).records
    half = len(records) // 2
    memory = Memory()
    memory.add(records[:half], 1)
    memory = Memory.load(json.loads(json.dumps(memory.dump() | {"since": None})))
    memory.add(records[half:], 2)
    memory.show(memory.digest(UP + HOUR, UTC), complete=True)
    assert memory.night
    assert memory.night[1]["time_in_bed"] == 8


def test_records_that_come_again_are_kept_once() -> None:
    records = nights(1).records
    memory = Memory()
    assert memory.add(records[:500], records[480][0])
    assert memory.add(records[480:], records[-1][0])
    assert list(memory.records) == records
    assert not memory.add(records[-40:], records[-1][0])
    assert list(memory.records) == records


def test_only_what_is_used_is_kept() -> None:
    """The profile of the wearer, for example, is not."""
    memory = Memory()
    memory.add([(1, 0x5C, b"profile"), (2, Kind.BEATS, b"\x50\x08")], 2)
    assert [kind for _, kind, _ in memory.records] == [Kind.BEATS]


def test_old_records_are_dropped_and_nothing_with_them() -> None:
    """Visit after visit gives the same hours and nights as all at once."""
    diary = nights(5)
    now = UP + 4 * DAY + HOUR
    whole = Memory()
    whole.add(diary.records, 1)
    expected = whole.digest(now, UTC)

    memory, hours, found = Memory(), {}, {}
    for i in range(0, len(diary.records), 300):
        memory.add(diary.records[i : i + 300], 1)
        now_found = drop_old(memory, now)
        for key, values in now_found.hours.items():
            hours.setdefault(key, {}).update(values)
        found |= now_found.nights
    assert hours == expected.hours
    assert found == expected.nights
    assert len(memory.records) < len(diary.records) / 2


def test_records_without_a_time_wait_for_one() -> None:
    diary = nights(4)
    records = without_a_time(diary)
    memory = Memory()
    memory.add(records, 1)
    now = UP + 3 * DAY + HOUR
    drop_old(memory, now)
    assert list(memory.records) == records
    # One note of Home Assistant's own may be late. A second one confirms it.
    memory.note([diary.tick(now - HOUR)], now - HOUR)
    assert len(drop_old(memory, now).nights) == 4
    assert list(memory.records) == records
    memory.note([diary.tick(now)], now)
    drop_old(memory, now)
    assert len(memory.records) < len(records)
    assert memory.notes


def test_clock_records_are_kept_longer() -> None:
    diary = Diary(BED - 20 * DAY)
    diary.clock(BED - 5 * DAY)
    diary.night(BED, UP)
    memory = Memory()
    memory.add(diary.records, 1)
    drop_old(memory, UP)
    assert next(iter(memory.records))[1] == Kind.CLOCK_SET
    assert date(2026, 1, 7) in memory.digest(UP + HOUR, UTC).nights


def test_as_long_as_the_ring_has_more_nothing_is_the_latest() -> None:
    memory = Memory()
    memory.add(nights(1).records, 1)
    found = memory.digest(UP + HOUR, UTC)
    memory.show(found, complete=False)
    assert memory.newest == found.newest
    assert memory.heart_rate is None
    assert memory.night is None
    memory.show(found, complete=True)
    assert memory.heart_rate == found.heart_rate
    assert memory.night
    assert "blood_oxygen" not in memory.sent
    assert "heart_rate_variability" in memory.sent


def test_what_is_shown_stays_until_there_is_something_newer() -> None:
    memory, both = Memory(), nights(2)
    memory.add(both.records, 1)
    memory.show(memory.digest(UP + DAY + HOUR, UTC), complete=True)
    shown = (memory.heart_rate, memory.night, memory.newest)
    memory.start_over()
    assert (memory.position, memory.records, memory.since) == (0, {}, None)
    memory.show(memory.digest(UP + DAY + HOUR, UTC), complete=True)
    memory.add(nights(1).records, 1)
    memory.show(memory.digest(UP + DAY + HOUR, UTC), complete=False)
    assert (memory.heart_rate, memory.night, memory.newest) == shown


def test_a_time_that_was_wrong_is_put_right() -> None:
    """The ring lay on its charger for hours when it was read for the first time."""
    memory, diary = Memory(), nights(1)
    memory.add(without_a_time(diary), 1)
    late = UP + 20 * HOUR
    memory.note([diary.records[-1][0]], late)
    memory.show(memory.digest(late, UTC), complete=True)
    assert memory.heart_rate
    assert memory.night
    assert memory.night[0] == "2026-01-08"
    assert memory.heart_rate[0] > late - HOUR
    # The app connects, and the ring notes the time.
    diary.clock(late + HOUR)
    memory.add(diary.records[-1:], 1)
    memory.show(memory.digest(late + 2 * HOUR, UTC), complete=True)
    assert memory.night[0] == "2026-01-07"
    assert UP - 2 * MINUTE < memory.heart_rate[0] < UP
    assert memory.newest
    assert memory.newest <= UP


def test_what_the_ring_has_overwritten_is_not_taken_for_whole() -> None:
    """The oldest hour and night in the ring have lost their beginning."""
    diary = nights(2)
    cut = diary.tick(BED + 2.5 * HOUR)
    memory = Memory()
    memory.add([r for r in diary.records if r[0] >= cut], cut)
    found = memory.digest(UP + DAY + HOUR, UTC)
    assert list(found.nights) == [date(2026, 1, 8)]
    assert min(found.hours["heart_rate"]) == BED + 3 * HOUR
    # Nothing came before the first record of a new ring.
    diary = Diary(BED + 0.5 * HOUR)
    diary.restart(BED + 0.5 * HOUR)
    diary.clock(BED + 0.6 * HOUR)
    diary.night(BED + 0.6 * HOUR, UP)
    memory = Memory()
    memory.add(diary.records, 1)
    found = memory.digest(UP + HOUR, UTC)
    assert list(found.nights) == [date(2026, 1, 7)]
    assert min(found.hours["heart_rate"]) == BED


def test_a_nap_does_not_take_the_place_of_the_night() -> None:
    """Not even when the night before it is not complete any more, or gone."""
    diary = nights(4)
    diary.night(BED + 15 * HOUR, BED + 18.5 * HOUR, rate=lambda _: 80)
    diary.records.sort()
    memory, written = Memory(), {}
    for hour in range(0, 75, 5):
        now = UP + HOUR * (hour + 1)
        memory.add([r for r in diary.records if r[0] <= diary.tick(now)], 1)
        written |= drop_old(memory, now).nights
    assert written[date(2026, 1, 7)]["time_in_bed"] == 8
    assert written[date(2026, 1, 7)]["average_sleeping_heart_rate"] == 50


def test_a_counter_too_far_ahead_does_not_drop_what_is_new() -> None:
    diary = nights(1)
    now = UP + HOUR
    memory = Memory()
    memory.add(
        [*diary.records, (diary.tick(now + 10 * DAY), Kind.BEATS, b"\x50\x08")], 1
    )
    drop_old(memory, now)
    assert len(memory.records) == len(diary.records) + 1
    # Nor is it the newest record that Home Assistant notes the time of.
    newest = [diary.tick(UP), diary.tick(now + 10 * DAY)]
    memory.note(newest, now)
    assert memory.notes == [(diary.tick(UP), now)]


def test_the_time_of_a_record_is_noted_once() -> None:
    """A ring on its charger may have nothing new for hours."""
    memory = Memory(position=500)
    for hour in range(24):
        memory.note([80, 90], UP + hour * HOUR)
        assert memory.notes == [(90, UP)]
    memory.note([90, 95], UP + 24 * HOUR)
    assert memory.notes == [(90, UP), (95, UP + 24 * HOUR)]
    # After a day without anything new it is read again from the start.
    memory.note([90, 95], UP + 48 * HOUR)
    assert memory.position == 500
    memory.note([90, 95], UP + 49 * HOUR)
    assert (memory.position, memory.notes) == (0, [])


def test_nothing_measured_yet() -> None:
    memory = Memory()
    drop_old(memory, UP)
    memory.show(memory.digest(UP, UTC), complete=True)
    assert memory == Memory()


def test_a_night_is_filled_in_later() -> None:
    """Stages follow some minutes after the end of a sleep."""
    memory, diary = Memory(), nights(1)
    memory.add(diary.records, 1)
    memory.show(memory.digest(UP + HOUR, UTC), complete=True)
    assert memory.night
    assert "time_asleep" not in memory.night[1]
    diary.records.clear()
    diary.stages(UP + 20 * MINUTE, [1] * 960)
    memory.add(diary.records, 1)
    memory.show(memory.digest(UP + HOUR, UTC), complete=True)
    assert memory.night[1]["time_asleep"] == 8
    assert "time_asleep" in memory.sent
