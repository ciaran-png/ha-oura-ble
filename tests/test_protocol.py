"""The published frames, read by this integration."""

import json
from pathlib import Path
import random
from typing import Any

import pytest

from custom_components.oura_ble import protocol
from custom_components.oura_ble.protocol import Beacon, Kind, Stage

VECTORS: list[dict[str, Any]] = json.loads(
    Path(__file__).with_name("vectors.json").read_text()
)["vectors"]

# What a visit may send. The other published requests change something in the
# ring, or are not needed.
SENT = {
    "req-firmware",
    "req-battery",
    "req-nonce",
    "req-authenticate",
    "req-events-0-8",
    "req-events-0-255",
    "req-events-100-255",
    "req-events-4-255",
}


def vectors(kind: str, *tags: int) -> list[Any]:
    """Return the vectors of a kind as parameters."""
    return [
        pytest.param(bytes.fromhex(v["hex"]), v["expected"], id=v["id"])
        for v in VECTORS
        if v["kind"] == kind and (not tags or int(v["tag"], 16) in tags)
    ]


@pytest.mark.parametrize(("data", "expected"), vectors("request"))
def test_requests(
    request: pytest.FixtureRequest, data: bytes, expected: dict[str, Any]
) -> None:
    sent = request.node.callspec.id in SENT
    assert protocol.allowed(data) == sent
    if sent and "max_events" in expected:
        assert data == protocol.request_records(
            expected["start"], expected["max_events"]
        )


def on_the_list(frame: bytes) -> bool:
    """The five frames of a visit, written down a second time."""
    return (
        frame.hex() in ("0803000000", "0c00", "2f012b")
        or (frame[:3].hex() == "2f112d" and len(frame) == 19)
        or (
            frame[:2].hex() == "1009"
            and len(frame) == 11
            and frame[6] > 0
            and frame[7:].hex() == "ffffffff"
        )
    )


@pytest.mark.parametrize("first", range(256))
def test_nothing_else_may_be_sent(first: int) -> None:
    """Every first byte, every length, with zeros, ones and random bytes."""
    chance = random.Random(first)
    for length in range(40):
        size = bytes((length - 1 & 0xFF,))
        for rest in (
            bytes(length),
            b"\xff" * length,
            chance.randbytes(length),
            size + bytes(length)[1:],
            size + b"\xff" * (length - 1),
        ):
            frame = bytes((first,)) + rest[:length]
            assert protocol.allowed(frame) == on_the_list(frame), frame.hex()


@pytest.mark.parametrize(
    "frame", ["0803000000", "0c00", "2f012b", "100900000000" + "40" + "ffffffff"]
)
def test_a_changed_byte_is_refused(frame: str) -> None:
    good = bytes.fromhex(frame)
    assert protocol.allowed(good)
    assert not protocol.allowed(good + b"\x00")
    assert not protocol.allowed(good[:-1])
    for i in range(len(good)):
        if good[0] == 0x10 and 2 <= i <= 6:
            continue  # position and number
        for change in range(1, 256):
            bad = bytearray(good)
            bad[i] ^= change
            assert not protocol.allowed(bytes(bad))


def test_a_request_for_no_records_is_refused() -> None:
    """The ring takes it for a receipt."""
    assert not protocol.allowed(protocol.request_records(5, 0))


@pytest.mark.parametrize(("data", "expected"), vectors("beacon"))
def test_beacons(data: bytes, expected: dict[str, Any]) -> None:
    said = protocol.parse_beacon(data)
    if expected.get("is_ring") is False:
        assert said is None
    else:
        assert said == Beacon(expected["tag"], expected["on_charger"])


@pytest.mark.parametrize(
    "data", ["", "04", "0462a5", "0562a501", "0462a50100", "0462a502"]
)
def test_what_is_not_a_beacon(data: str) -> None:
    assert protocol.parse_beacon(bytes.fromhex(data)) is None


@pytest.mark.parametrize("flags", range(256))
def test_every_flag(flags: int) -> None:
    said = protocol.parse_beacon(bytes((4, flags, 0xA5, 1)))
    assert said and said.on_charger == bool(flags & 2)


@pytest.mark.parametrize(("data", "expected"), vectors("crypto"))
def test_proof(data: bytes, expected: dict[str, Any]) -> None:
    key, challenge = bytes.fromhex(expected["key"]), bytes.fromhex(expected["nonce"])
    assert protocol.proof(key, challenge) == b"\x2f\x11\x2d" + data


@pytest.mark.parametrize(
    ("data", "expected"),
    [p for p in vectors("reply") if str(p.id).startswith("reply-firmware")],
)
def test_firmware(data: bytes, expected: dict[str, Any]) -> None:
    assert protocol.firmware_version(data) == expected["firmware"]
    ring = protocol.ring_address(data)
    assert protocol.own_address(ring).lower() == expected["mac"]


@pytest.mark.parametrize(
    ("data", "expected"), vectors("body", Kind.CLOCK_SET, Kind.CLOCK)
)
def test_clock(data: bytes, expected: dict[str, Any]) -> None:
    assert protocol.read_clock(data) == expected["unix"]
    assert protocol.read_clock(data[:4]) is None


@pytest.mark.parametrize(("data", "expected"), vectors("body", Kind.SLEEP))
def test_sleep(data: bytes, expected: dict[str, Any]) -> None:
    sleep = protocol.read_sleep(data)
    if expected.get("valid") is False:
        assert sleep is None
    else:
        assert sleep == (expected["start_ds"], expected["end_ds"])


@pytest.mark.parametrize(("data", "expected"), vectors("body", Kind.FIVE_MINUTES))
def test_five_minutes(data: bytes, expected: dict[str, Any]) -> None:
    assert protocol.read_five_minutes(data) == [tuple(p) for p in expected["pairs"]]


def test_five_minutes_without_a_reading() -> None:
    assert protocol.read_five_minutes(bytes((0, 0, 60, 0, 0, 50, 60))) == [
        (None, None),
        (60, None),
        (None, 50),
    ]


@pytest.mark.parametrize(("data", "expected"), vectors("body", Kind.BEATS))
def test_beats(data: bytes, expected: dict[str, Any]) -> None:
    assert protocol.read_beats(data) == [
        (interval, quality == 1)
        for interval, quality in zip(
            expected["ibi_ms"], expected["quality"], strict=True
        )
    ]


@pytest.mark.parametrize(
    ("interval", "good"), [(299, False), (300, True), (1500, True), (2001, False)]
)
def test_beats_that_cannot_be(interval: int, good: bool) -> None:
    body = bytes((interval >> 3, interval & 7 | 1 << 3))
    assert protocol.read_beats(body) == [(interval, good)]
    assert protocol.read_beats(bytes((body[0], body[1] & 7))) == [(interval, False)]


@pytest.mark.parametrize(("data", "expected"), vectors("body", Kind.TEMPERATURE))
def test_temperature_out_of_range(data: bytes, expected: dict[str, Any]) -> None:
    assert expected["temps_c"] is None
    assert protocol.read_temperatures(data) == []


def test_temperatures() -> None:
    """Layout from open_oura and cracked-oura. Signed, in hundredths."""
    assert protocol.read_temperatures(bytes.fromhex("e40c9cff00")) == [33.0, -1.0]


@pytest.mark.parametrize(("data", "expected"), vectors("body", Kind.BLOOD_OXYGEN))
def test_blood_oxygen(data: bytes, expected: dict[str, Any]) -> None:
    assert protocol.read_blood_oxygen(data) == expected["percent"]


@pytest.mark.parametrize(("data", "expected"), vectors("body", Kind.BREATHING))
def test_breathing(data: bytes, expected: dict[str, Any]) -> None:
    assert protocol.read_breathing(data) == expected.get("breaths")


@pytest.mark.parametrize("change", [{7: 0}, {7: 2}, {6: 120}, {4: 0}, {4: 31}], ids=str)
def test_breathing_that_does_not_count(change: dict[int, int]) -> None:
    """Awake, moving, or no number a sleeper breathes at."""
    body = bytearray(bytes.fromhex("68fd1008706403010080"))
    for i, value in change.items():
        body[i] = value
    assert protocol.read_breathing(bytes(body)) is None
    assert protocol.read_breathing(bytes(body)[:9]) is None


@pytest.mark.parametrize(("data", "expected"), vectors("body", Kind.STAGES_TOO))
def test_stages(data: bytes, expected: dict[str, Any]) -> None:
    page = protocol.read_stages(data)
    assert page
    assert page[0] == expected["page"]
    assert [stage.name.lower() for stage in page[1]] == expected["stages"]


def test_stages_awake_throughout() -> None:
    assert protocol.read_stages(b"\x03\xff") == (3, [Stage.AWAKE] * 4)
    assert protocol.read_stages(b"\x03") is None
