# SPDX-License-Identifier: MIT
#
# Reading the stored records began as a translation of cloudflare/src/decoder.ts
# in https://github.com/sbilling/cracked-oura (commit 71dd11a). The commands and
# the layouts follow https://github.com/Th0rgal/open_oura (commit ef5d6c3). How
# the records are read without a gap (session.py) and how they get their time
# (analysis.py) follows
# https://github.com/skontzias1/oura-ring-local-home-assistant (commit c90b02c)
# and https://github.com/danmazzella/open_health (commit 8f616ec).
# All four are under the MIT license:
#
# Copyright (c) 2026 Sawyer Billings
# Copyright (c) 2026 Thomas Marchand
# Copyright (c) 2026 The oura-ring-local-home-assistant contributors
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""What is said to an Oura Ring, and what its answers mean.

Nothing here needs Home Assistant or Bluetooth. A number in an answer is read
only where a published frame or a second project confirms how.
"""

from collections.abc import Iterable
from enum import IntEnum
import struct
from typing import NamedTuple

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

COMPANY_ID = 0x02B2
SERVICE_UUID = "98ed0001-a541-11e4-b6a0-0002a5d5c51b"
WRITE_UUID = "98ed0002-a541-11e4-b6a0-0002a5d5c51b"
NOTIFY_UUID = "98ed0003-a541-11e4-b6a0-0002a5d5c51b"
CASE_SERVICE_UUID = "8bc5888f-c577-4f5d-857f-377354093f13"

FIRMWARE = bytes.fromhex("0803000000")
CHALLENGE = bytes.fromhex("2f012b")
BATTERY = bytes.fromhex("0c00")
LOCKED = bytes.fromhex("2f022f01")

TICKS = 10  # per second: the ring counts tenths of a second
MOST_RECORDS = 255  # in one answer


class Beacon(NamedTuple):
    """What a ring says about itself without being asked."""

    tag: int
    on_charger: bool


def parse_beacon(data: bytes) -> Beacon | None:
    """Read the company data of an advertisement. None: this is not a ring.

    The charging case sends four bytes as well, but ends them with a zero.
    """
    if len(data) != 4 or data[0] != 4 or data[3] != 1:
        return None
    return Beacon(tag=data[2], on_charger=bool(data[1] & 2))


def allowed(frame: bytes) -> bool:
    """Tell whether a frame may be sent. There is nothing else to send."""
    return (
        frame in (FIRMWARE, CHALLENGE, BATTERY)
        # The answer to the ring's challenge
        or (len(frame) == 19 and frame[:3] == b"\x2f\x11\x2d")
        # A request for stored records. One for no records at all would be the
        # app's note that it has them, so the number is never zero.
        or (
            len(frame) == 11
            and frame[:2] == b"\x10\x09"
            and frame[6] > 0
            and frame[7:] == b"\xff" * 4
        )
    )


def proof(key: bytes, challenge: bytes) -> bytes:
    """Answer the ring's challenge, which takes the key."""
    cipher = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return b"\x2f\x11\x2d" + cipher.update(challenge + b"\x01") + cipher.finalize()


def request_records(start: int, most: int) -> bytes:
    """Ask for stored records from a tick on."""
    return struct.pack("<BBIBi", 0x10, 9, start, most, -1)


def ring_address(firmware_reply: bytes) -> bytes:
    """Return the six bytes that tell this ring from every other."""
    return firmware_reply[14:20]


def own_address(ring: bytes) -> str:
    """Return the ring's own Bluetooth address, which it seldom shows."""
    return ":".join(f"{byte:02X}" for byte in reversed(ring))


def firmware_version(firmware_reply: bytes) -> str:
    """Return the version of the ring's firmware."""
    return ".".join(map(str, firmware_reply[5:8]))


class Kind(IntEnum):
    """The stored records that are used. The ring has many more."""

    RESTART = 0x41
    CLOCK_SET = 0x42
    CLOCK = 0x85
    STAGES = 0x4E
    STAGES_TOO = 0x5A
    FIVE_MINUTES = 0x5D
    BREATHING = 0x6A
    BLOOD_OXYGEN = 0x6F
    TEMPERATURE = 0x75
    SLEEP = 0x76
    BEATS = 0x80


class Stage(IntEnum):
    """What a half minute of sleep was."""

    DEEP = 0
    LIGHT = 1
    REM = 2
    AWAKE = 3


def read_clock(body: bytes) -> int | None:
    """CLOCK_SET, CLOCK: the time at this tick, in seconds since 1970."""
    return int.from_bytes(body[:4], "little") if len(body) >= 9 else None


def read_sleep(body: bytes) -> tuple[int, int] | None:
    """SLEEP: the first and the last tick of a sleep."""
    if len(body) < 8:
        return None
    start, end = struct.unpack_from("<II", body)
    return (start, end) if 0 < end - start <= 24 * 3600 * TICKS else None


def read_five_minutes(body: bytes) -> list[tuple[int | None, int | None]]:
    """FIVE_MINUTES: heart rate and its variability (RMSSD in ms), five minutes apart.

    The ring sends a zero where it had no reading.
    """
    return [
        (rate if 25 < rate < 230 else None, rmssd if 0 < rmssd < 250 else None)
        for rate, rmssd in _pairs(body)
    ]


def read_beats(body: bytes) -> list[tuple[int, bool]]:
    """BEATS: the time between beats in ms, and whether the ring calls it good."""
    out = []
    for high, low in _pairs(body):
        interval = high << 3 | low & 7
        out.append((interval, low >> 3 & 3 == 1 and 300 <= interval <= 2000))
    return out


def read_temperatures(body: bytes) -> list[float]:
    """TEMPERATURE: skin temperature in °C, half a minute apart."""
    values = [v / 100 for (v,) in struct.iter_unpack("<h", body[: len(body) & ~1])]
    return values if all(-40 <= v <= 85 for v in values) else []


def read_blood_oxygen(body: bytes) -> list[int | None]:
    """BLOOD_OXYGEN: percent, one second apart. None: the ring had no reading."""
    values = body[1:-1] if body[-1:] == b"\xff" else body[1:]
    return [v if 70 <= v <= 100 else None for v in values]


def read_breathing(body: bytes) -> float | None:
    """BREATHING: breaths per minute, if the wearer was asleep.

    Breathing is faster while awake in bed, which would spoil the average.
    """
    if len(body) < 10 or body[6] >= 120 or body[7] != 1:
        return None
    breaths = body[4] / 8
    return breaths if 4 <= breaths <= 40 else None


def read_stages(body: bytes) -> tuple[int, list[Stage]] | None:
    """STAGES: the number of this page, and its stages, half a minute each."""
    if len(body) < 2:
        return None
    return body[0], [
        Stage(byte >> shift & 3) for byte in body[1:] for shift in (6, 4, 2, 0)
    ]


def _pairs(body: bytes) -> Iterable[tuple[int, int]]:
    return zip(body[::2], body[1::2], strict=False)
