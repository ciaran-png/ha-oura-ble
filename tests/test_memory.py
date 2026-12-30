"""What is kept from one visit to the next."""

from datetime import UTC, date, datetime
import json

from custom_components.oura_ble.memory import Memory
from custom_components.oura_ble.protocol import Kind

from .invented import DAY, HOUR, MINUTE, Diary

BED = datetime(2026, 1, 6, 23, tzinfo=UTC).timestamp()
UP = BED + 8 * HOUR


def nights(number: int) -> Diary:
    diary = Diary(BED - 20 * DAY)
    for day in range(number):
        diary.clock(BED + day * DAY - HOUR)
        diary.night(BED + day * DAY, UP + day * DAY, rate=lambda _, day=day: 50 + day)
    return diary


def stored(memory: Memory) -> Memory:
    """Return what is left of it after a restart."""
    return Memory.load(json.loads(json.dumps(memory.dump())))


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


def test_records_that_come_again_are_kept_once() -> None:
    records = nights(1).records
    memory = Memory()
    memory.add(records[:500], records[480][0])
    memory.add(records[480:], records[-1][0])
    assert memory.records == records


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
        now_found = memory.digest(now, UTC)
        for key, values in now_found.hours.items():
            hours.setdefault(key, {}).update(values)
        found |= now_found.nights
        memory.drop_old(now)
    assert hours == expected.hours
    assert found == expected.nights
    assert len(memory.records) < len(diary.records) / 2


def test_records_without_a_time_wait_for_one() -> None:
    diary = nights(4)
    diary.records = [r for r in diary.records if r[1] != Kind.CLOCK_SET]
    memory = Memory()
    memory.add(diary.records, 1)
    now = UP + 3 * DAY + HOUR
    memory.drop_old(now)
    assert memory.records == diary.records
    memory.notes.append((diary.tick(now), now))
    assert len(memory.digest(now, UTC).nights) == 4
    memory.drop_old(now)
    assert len(memory.records) < len(diary.records)
    assert memory.notes


def test_clock_records_are_kept_longer() -> None:
    diary = Diary(BED - 20 * DAY)
    diary.clock(BED - 5 * DAY)
    diary.night(BED, UP)
    memory = Memory()
    memory.add(diary.records, 1)
    memory.drop_old(UP)
    assert memory.records[0][1] == Kind.CLOCK_SET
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


def test_an_older_value_does_not_replace_a_newer_one() -> None:
    memory, both = Memory(), nights(2)
    memory.add(both.records, 1)
    memory.show(memory.digest(UP + DAY + HOUR, UTC), complete=True)
    shown = (memory.heart_rate, memory.night, memory.newest)
    memory.start_over()
    assert (memory.position, memory.records, memory.since) == (0, [], None)
    memory.add(nights(1).records, 1)
    memory.show(memory.digest(UP + DAY + HOUR, UTC), complete=True)
    assert (memory.heart_rate, memory.night, memory.newest) == shown


def test_nothing_measured_yet() -> None:
    memory = Memory()
    memory.drop_old(UP)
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
