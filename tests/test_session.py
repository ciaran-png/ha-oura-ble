"""One visit to a made-up ring: what is sent, and that no record is missed."""

import asyncio
import json
from pathlib import Path
import random
from typing import Any

import pytest

from custom_components.oura_ble import protocol
from custom_components.oura_ble.session import (
    CounterRestartedError,
    Event,
    KeyRefusedError,
    OtherRingError,
    RingError,
    Session,
)

from .simulated_ring import KEY, RING, SimulatedRing


def stored(number: int, seed: int = 1) -> list[Event]:
    """Return made-up records: some alone, some many at one moment."""
    chance, tick, out = random.Random(seed), 1000, []
    while len(out) < number:
        for _ in range(chance.choice([1, 1, 1, 2, 3, 3, 5, 34])):
            kind = chance.choice([0x60, 0x72])
            out.append((tick, kind, len(out).to_bytes(3, "big")))
        tick += chance.randint(1, 60)
    return out


def bodies(events: list[Event]) -> list[bytes]:
    return [body for _, _, body in events]


# Frame and meaning of what other projects have published
PUBLISHED: dict[str, tuple[bytes, dict[str, Any]]] = {
    vector["id"]: (bytes.fromhex(vector["hex"]), vector["expected"])
    for vector in json.loads(Path(__file__).with_name("vectors.json").read_text())[
        "vectors"
    ]
}


def published(*answers: list[str]) -> tuple[Session, list[bytes]]:
    """Return a session that gets these answers in turn, and what it sends."""
    sent: list[bytes] = []

    async def write(frame: bytes) -> None:
        for name in answers[len(sent)]:
            session.received(PUBLISHED[name][0])
        sent.append(frame)

    session = Session(write, KEY)
    return session, sent


class Reader:
    """Visits a ring again and again, like the coordinator."""

    def __init__(self, ring: SimulatedRing) -> None:
        self.ring = ring
        self.position = 0
        self.events: list[Event] = []
        self.visits = 0
        # The link breaks once a visit has brought more new records than this.
        self.most = 1 << 30

    def store(self, events: list[Event], position: int) -> None:
        self.events += events
        self.position = position
        if len(set(self.events)) - self.before > self.most:
            raise RingError("the link ended")

    async def visit(self, seconds: float = 60) -> bool:
        """Return whether everything was read."""
        self.visits += 1
        self.before = len(set(self.events))
        session = Session(self.ring.write, KEY, RING)
        self.ring.lock()
        self.ring.notify = session.received
        await session.unlock()
        assert await session.battery() == 73
        return await session.read(self.position, self.store, seconds)

    async def finish(self, most: int = 20) -> None:
        """Visit the ring until everything was read."""
        while self.visits < most:
            try:
                if await self.visit():
                    return
            except RingError:
                pass
        pytest.fail("the ring was never read to its end")


@pytest.mark.parametrize("loss", [0.0, 0.004, 0.02])
@pytest.mark.parametrize("early_end", [False, True])
@pytest.mark.parametrize("inclusive", [False, True])
async def test_every_record_arrives(
    loss: float, early_end: bool, inclusive: bool
) -> None:
    records = stored(1500)
    ring = SimulatedRing(records, loss=loss, early_end=early_end, inclusive=inclusive)
    reader = Reader(ring)
    await reader.finish()
    assert sorted(set(bodies(reader.events))) == bodies(records)
    assert all(map(protocol.allowed, ring.received))


async def test_a_visit_that_breaks_off_costs_nothing() -> None:
    records = stored(400)
    for most in range(1, 380, 13):
        reader = Reader(SimulatedRing(records))
        reader.most = most
        await reader.finish()
        assert sorted(set(bodies(reader.events))) == bodies(records), most
        twice = len(reader.events) - len(records)
        assert twice <= 64 * reader.visits


async def test_records_right_after_a_large_group_are_not_skipped() -> None:
    """The group was numbered on, over the true time of what came after it."""
    records = [(1000 + 50 * i, 0x60, bytes([i])) for i in range(20)]
    records += [(5000, 0x72, bytes([100 + i])) for i in range(30)]
    ring = SimulatedRing(records)
    reader = Reader(ring)
    assert await reader.visit()
    ring.records += [(5003, 0x60, b"\xf0"), (5004, 0x60, b"\xf1")]
    assert await reader.visit()
    assert {b"\xf0", b"\xf1"} <= set(bodies(reader.events))


async def test_a_moment_with_more_records_than_fit_into_an_answer() -> None:
    records = [(1000, 0x72, i.to_bytes(2, "big")) for i in range(200)]
    records += [(9000, 0x60, b"last")]
    reader = Reader(SimulatedRing(records))
    await reader.finish()
    assert set(bodies(reader.events)) == set(bodies(records))


async def test_a_moment_with_more_records_than_can_be_asked_for() -> None:
    """There is no way to ask for the rest, so the reading goes on behind them."""
    records = [(1000, 0x72, i.to_bytes(2, "big")) for i in range(400)]
    reader = Reader(SimulatedRing([*records, (9000, 0x60, b"last")]))
    assert await reader.visit()
    read = set(bodies(reader.events))
    assert b"last" in read
    assert read >= set(bodies(records[:239]))


async def test_smaller_answers_until_nothing_is_lost() -> None:
    class Far(SimulatedRing):
        def _stored(self, position: int, most: int) -> list[bytes]:
            self.loss = float(len(self.requests) <= 4)
            return super()._stored(position, most)

    records = [(1000 + 50 * i, 0x60, i.to_bytes(2, "big")) for i in range(1000)]
    ring = Far(records)
    reader = Reader(ring)
    assert await reader.visit()
    assert set(bodies(reader.events)) == set(bodies(records))
    asked = [most for _, most in ring.requests]
    assert asked[:24] == [64] * 2 + [32] * 2 + [16] * 10 + [32] * 10
    assert set(asked[24:]) == {64}


async def test_a_ring_that_writes_while_it_is_read_comes_to_an_end() -> None:
    ring = SimulatedRing(stored(300), busy=7)
    assert await Reader(ring).visit()
    assert len(ring.requests) < 15


async def test_nothing_new() -> None:
    ring = SimulatedRing(stored(300))
    reader = Reader(ring)
    assert await reader.visit()
    ring.received.clear()
    before = len(set(reader.events))
    assert await reader.visit()
    assert len(set(reader.events)) == before
    assert len(ring.requests) <= 2


async def test_an_empty_ring() -> None:
    ring = SimulatedRing()
    reader = Reader(ring)
    assert await reader.visit()
    assert reader.position == 0


async def test_everything_that_is_sent() -> None:
    """In this order, and nothing else."""
    ring = SimulatedRing(stored(40))
    reader = Reader(ring)
    await reader.visit()
    await reader.visit()
    first, rest = ring.received[:5], ring.received
    assert [frame.hex() for frame in first[:2]] == ["0803000000", "2f012b"]
    assert first[2] == protocol.proof(KEY, b"made-up-nonce-1")
    assert first[3].hex() == "0c00"
    assert first[4].hex() == "10090000000040ffffffff"
    assert {frame[:2].hex() for frame in rest} == {
        "0803",
        "2f01",
        "2f11",
        "0c00",
        "1009",
    }


async def test_another_ring_gets_no_answer_made_with_the_key() -> None:
    ring = SimulatedRing(ring=bytes(6))
    with pytest.raises(OtherRingError):
        await Reader(ring).visit()
    assert ring.received == [protocol.FIRMWARE]


@pytest.mark.parametrize("verdict", [1, 2, 3])
async def test_a_refused_key(verdict: int) -> None:
    ring = SimulatedRing(verdict=verdict)
    with pytest.raises(KeyRefusedError) as err:
        await Reader(ring).visit()
    assert err.value.status == verdict
    assert len(ring.received) == 3


async def test_a_challenge_that_was_not_asked_for() -> None:
    """Another client of the ring may ask for one at the same time."""

    class Pushy(SimulatedRing):
        def _answers(self, frame: bytes) -> list[bytes]:
            other = [b"\x2f\x10\x2c" + b"another-client!"]
            return (other if frame == protocol.FIRMWARE else []) + super()._answers(
                frame
            )

    ring = Pushy(stored(10))
    assert await Reader(ring).visit()
    assert sum(frame[:3] == b"\x2f\x11\x2d" for frame in ring.received) == 1


async def test_a_ring_that_does_not_take_a_request() -> None:
    async with asyncio.timeout(5):
        with pytest.raises(RingError):
            await Reader(SimulatedRing(hangs=True)).visit()


async def test_a_ring_that_does_not_answer() -> None:
    class Silent(SimulatedRing):
        def _answers(self, frame: bytes) -> list[bytes]:
            return []

    with pytest.raises(RingError, match="did not answer"):
        await Reader(Silent()).visit()


async def test_a_ring_that_locks_itself() -> None:
    class Locked(SimulatedRing):
        def _answers(self, frame: bytes) -> list[bytes]:
            return super()._answers(frame) if frame[0] != 0x10 else [protocol.LOCKED]

    with pytest.raises(RingError, match="locked"):
        await Reader(Locked()).visit()


async def test_a_link_that_ends() -> None:
    session = Session(SimulatedRing().write, KEY)
    asking = asyncio.create_task(session.unlock())
    await asyncio.sleep(0)
    session.closed()
    with pytest.raises(RingError, match="link ended"):
        await asking
    with pytest.raises(RingError, match="link ended"):
        await session.battery()


async def test_what_comes_unasked_is_no_answer() -> None:
    ring = SimulatedRing()
    session = Session(ring.write, KEY)
    ring.notify = session.received
    await session.unlock()
    session.received(bytes.fromhex("0d06050000000000"))
    assert await session.battery() == 73


async def test_a_published_sign_in() -> None:
    session, sent = published(
        ["reply-firmware-ring5"],
        ["reply-nonce"],
        ["reply-auth-ok"],
        ["reply-not-signed-in"],
    )
    assert protocol.firmware_version(await session.unlock()) == "2.1.3"
    nonce = bytes.fromhex(PUBLISHED["reply-nonce"][1]["nonce"])
    assert sent[2] == protocol.proof(KEY, nonce)
    with pytest.raises(RingError, match="locked"):
        await session.battery()


@pytest.mark.parametrize("name", ["reply-battery-89", "reply-battery-57-and-ack"])
async def test_a_published_charge(name: str) -> None:
    session, _ = published([name])
    assert await session.battery() == PUBLISHED[name][1]["percent"]


async def test_published_records() -> None:
    """Eight records of a Ring 5, and the end of an answer that had as many."""
    names = [f"rec-ring5-{i}" for i in range(2, 10)]
    session, _ = published([*names, "reply-summary"])
    until = asyncio.get_running_loop().time() + 60
    events, count, left = await session._batch(0, 64, until)
    assert (count, left) == (8, 3742)
    assert [(tick, kind) for tick, kind, _ in events] == [
        (PUBLISHED[name][1]["ring_ts"], PUBLISHED[name][1]["tag"]) for name in names
    ]


@pytest.mark.parametrize(
    "name",
    [
        "reply-battery-57-and-ack",
        "batch-text-and-summary",
        "batch-200-days",
        "rec-stanica-pair",
    ],
)
def test_several_frames_in_one_notification(name: str) -> None:
    data, expected = PUBLISHED[name]
    session, _ = published()
    session.received(data)
    frames = [session._frames.get_nowait() for _ in expected["tags"]]
    assert session._frames.empty()
    assert [frame[0] for frame in frames] == expected["tags"]
    assert b"".join(frames) == data


async def test_an_impossible_charge() -> None:
    ring = SimulatedRing(battery=255)
    session = Session(ring.write, KEY)
    ring.notify = session.received
    await session.unlock()
    assert await session.battery() is None


async def test_the_visit_ends_in_time() -> None:
    ring = SimulatedRing(stored(3000))
    reader = Reader(ring)
    assert not await reader.visit(seconds=0)
    assert reader.position == 0


@pytest.mark.parametrize("loss", [0.0, 0.004])
@pytest.mark.parametrize("where", [40, 62, 63, 64, 65, 500])
async def test_a_damaged_counter(where: int, loss: float) -> None:
    """It neither ends the reading nor moves the position."""
    records = stored(900)
    damaged = where.to_bytes(3, "big")
    reader = Reader(SimulatedRing(records, damages=damaged, loss=loss))
    await reader.finish(most=5)
    assert reader.position < 1 << 30
    assert set(bodies(records)) - set(bodies(reader.events)) <= {damaged}


async def test_damaged_counters_of_a_real_ring() -> None:
    """The end of an answer of a Ring 5, from open_oura's history.rs."""
    ticks = [2390248269, 3970646416, 3970646462, 3970646516, 3970646537, 3970646538]
    kinds = [0xD1, 0x8C, 0x46, 0x60, 0x45, 0x61]

    class Damaged(SimulatedRing):
        def _answers(self, frame: bytes) -> list[bytes]:
            answers = super()._answers(frame)
            if frame[0] == 0x10:
                answers[-1:-1] = [
                    bytes((kind, 4)) + tick.to_bytes(4, "little")
                    for kind, tick in zip(kinds, ticks, strict=True)
                ]
                answers[-1] = bytes((0x11, 8, len(answers) - 1)) + answers[-1][3:]
            return answers

    reader = Reader(Damaged([(6906561, 0x60, b"a"), (6906620, 0x7E, b"b")]))
    assert await reader.visit()
    # The next visit asks again from a record that the ring has found.
    assert reader.position == 6906561
    assert bodies(reader.events) == [b"a", b"b"]


async def test_a_counter_that_started_again() -> None:
    reader = Reader(SimulatedRing(stored(100)))
    reader.position = 50_000_000
    with pytest.raises(CounterRestartedError):
        await reader.visit()
    assert reader.position == 50_000_000


async def test_a_ring_that_has_dropped_what_was_not_read() -> None:
    """It makes room for new records, so the reading goes on with the oldest."""
    ahead = [(tick + (1 << 29), kind, body) for tick, kind, body in stored(400)]
    reader = Reader(SimulatedRing(ahead))
    reader.position = 5000
    assert await reader.visit()
    assert sorted(set(bodies(reader.events))) == bodies(ahead)


async def test_only_listed_frames_can_be_sent() -> None:
    ring = SimulatedRing()
    session = Session(ring.write, KEY)
    with pytest.raises(ValueError, match="not on the list"):
        await session._send(bytes.fromhex("1a00"))
    assert not ring.received
