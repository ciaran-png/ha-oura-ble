"""A ring that exists in memory only, and an adapter that hears it.

The ring behaves the way the public projects describe a real one:

- It talks over an encrypted link only, to one device at a time, and is silent
  meanwhile. An adapter is paired with it once and knows it under one address
  from then on. To everybody else it changes its address.
- It keeps its records until they are overwritten. Reading them removes none.
- Records of one moment are numbered on while they are sent, but are found again
  only under their true time.
- If it has nothing newer than what was asked for, a Gen 3 repeats its last
  records, and others send none.
- An answer ends with how many records were sent and how many bytes are left.
- It answers in turn, however late.

Everything it says is made up.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
import random
import struct
import time
from types import SimpleNamespace
from typing import Any

from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from habluetooth import BaseHaRemoteScanner, HaBluetoothConnector

from custom_components.oura_ble.protocol import (
    BATTERY,
    CHALLENGE,
    COMPANY_ID,
    FIRMWARE,
    LOCKED,
    NOTIFY_UUID,
    SERVICE_UUID,
    WRITE_UUID,
    own_address,
)
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

KEY = bytes(range(16))
RING = bytes.fromhex("0102030405c6")
FIRMWARE_VERSION = (9, 8, 7)

type Event = tuple[int, int, bytes]


def as_sent(record: Event) -> bytes:
    """Return a record as a ring sends it."""
    tick, kind, body = record
    return struct.pack("<BBI", kind, 4 + len(body), tick) + body


@dataclass(eq=False)
class SimulatedRing:
    """A made-up ring. The second half of the fields makes it misbehave."""

    records: list[Event] = field(default_factory=list)
    key: bytes = KEY
    ring: bytes = RING
    tag: int | None = 0xA5
    address: str = "4A:00:00:00:00:01"
    on_charger: bool = True
    battery: int = 73

    # Says this about every key. 0: accepted, 2: the ring was reset
    verdict: int | None = None
    refuses_to_pair: bool = False
    hangs: bool = False
    # Share of the records that get lost on the way, after the first six
    loss: float = 0.0
    # The end of an answer overtakes the last records
    early_end: bool = False
    # Answers from the asked tick on, not after it
    inclusive: bool = False
    # So many new records come with every answer
    busy: int = 0
    # The link breaks after so many records
    breaks_after: int | None = None
    # The counter of the record with this body arrives as this one
    damages: bytes | None = None
    damaged: int = 0xEFFFFFF0
    # So many records are repeated if there is nothing newer
    repeats: int = 3
    # Changes the answers to requests for records. A number is a pause in seconds.
    spoils: Callable[[list[bytes]], list[bytes | float]] | None = None

    # Everything that was ever sent to it
    received: list[bytes] = field(default_factory=list)
    # Something was sent to it. A visitor has left.
    asked: asyncio.Event = field(default_factory=asyncio.Event)
    left: asyncio.Event = field(default_factory=asyncio.Event)
    # Which adapter it is paired with, and as which address that one knows it
    paired: dict[str, str] = field(default_factory=dict)
    client: SimulatedClient | None = None
    notify: Callable[[bytes], None] | None = None

    def __post_init__(self) -> None:
        """Be locked."""
        self._random = random.Random(7)
        self._challenge = b"made-up-nonce-1"
        self._unlocked = False
        self._turn = asyncio.Lock()
        self._answering: set[asyncio.Task[None]] = set()
        self._sent = 0

    @property
    def requests(self) -> list[tuple[int, int]]:
        """Return position and number of every request for records."""
        return [
            struct.unpack_from("<IB", frame, 2)
            for frame in self.received
            if frame[0] == 0x10
        ]

    async def write(self, frame: bytes) -> None:
        """Take a request, and answer it in a moment."""
        self.received.append(bytes(frame))
        self.asked.set()
        if self.hangs:
            await asyncio.sleep(3600)
        task = asyncio.create_task(self._reply(bytes(frame)))
        self._answering.add(task)
        task.add_done_callback(self._answering.discard)

    def lock(self) -> None:
        """Forget the last visitor."""
        self._unlocked = False
        self._sent = 0
        for task in self._answering:
            task.cancel()

    async def _reply(self, frame: bytes) -> None:
        async with self._turn:
            answers = self._answers(frame)
            spoilt = self.spoils and frame[0] == 0x10 and self.spoils(answers)
            for i, answer in enumerate(spoilt or answers):
                if not isinstance(answer, bytes):
                    await asyncio.sleep(answer)
                    continue
                if i % 8 == 0:
                    await asyncio.sleep(0)
                if self.notify:
                    self.notify(answer)
                if answer[0] > 0x40 and self.breaks_after is not None:
                    self._sent += 1
                    if self._sent == self.breaks_after and self.client:
                        self.client.drop()

    def _answers(self, frame: bytes) -> list[bytes]:
        if frame == FIRMWARE:
            return [
                b"\x09\x12" + bytes(3) + bytes(FIRMWARE_VERSION) + bytes(6) + self.ring
            ]
        if frame == CHALLENGE:
            return [b"\x2f\x10\x2c" + self._challenge]
        if frame[:3] == b"\x2f\x11\x2d":
            cipher = Cipher(algorithms.AES(self.key), modes.ECB()).encryptor()
            right = frame[3:] == cipher.update(self._challenge + b"\x01")
            verdict = self.verdict if self.verdict is not None else int(not right)
            self._unlocked = verdict == 0
            return [b"\x2f\x02\x2e" + bytes((verdict,))]
        if not self._unlocked:
            return [LOCKED]
        if frame == BATTERY:
            return [b"\x0d\x06" + bytes((self.battery, 0, 0, 0, 0, 0))]
        if frame[0] == 0x10:
            return self._stored(*struct.unpack_from("<IB", frame, 2))
        raise AssertionError(f"a request no visitor may send: {frame.hex()}")

    def _stored(self, position: int, most: int) -> list[bytes]:
        if self.busy:
            newest = max(self.records)[0]
            self.records += [
                (newest + 5 + i, 0x61, bytes((i,))) for i in range(self.busy)
            ]
        rest = [
            record
            for record in sorted(self.records, key=lambda record: record[0])
            if record[0] >= position + (not self.inclusive)
        ]
        send, left = rest[:most], sum(len(body) + 6 for _, _, body in rest[most:])
        if not rest and self.repeats:
            send = sorted(self.records, key=lambda r: r[0])[-self.repeats :]
        frames, number = [], -1
        for tick, kind, body in send:
            number = max(tick, number + 1)
            shown = self.damaged if body == self.damages else number
            frames.append(as_sent((shown, kind, body)))
        end = struct.pack("<BBBBIH", 0x11, 8, len(send), 0, left, 0)
        frames = [
            frame
            for i, frame in enumerate(frames)
            if i < 6 or self._random.random() >= self.loss
        ]
        if self.early_end:
            return [*frames[:-2], end, *frames[-2:]]
        return [*frames, end]


class SimulatedAdapter:
    """A Bluetooth proxy, or an adapter of the machine, with rings around it."""

    def __init__(
        self,
        hass: HomeAssistant,
        source: str = "02:00:00:00:00:01",
        name: str = "Bedroom proxy",
        *,
        built_in: bool = False,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Register with Home Assistant like a real one."""
        self.source, self.name = source, name
        self.free = True
        self.built_in = built_in
        self.rings: dict[str, SimulatedRing] = {}
        # What the client of a machine's own adapter is asked for is up to the
        # operating system, so tests hand this one out in its place.
        self.client: Any = partial(SimulatedClient, self)
        self._monotonic = monotonic
        connector = HaBluetoothConnector(self.client, source, lambda: self.free)
        self.scanner = BaseHaRemoteScanner(
            source, name, None if built_in else connector, True
        )
        self._stop = [
            self.scanner.async_setup(),
            bluetooth.async_register_scanner(hass, self.scanner, connection_slots=3),
        ]

    def close(self) -> None:
        """Unplug the adapter."""
        for stop in reversed(self._stop):
            stop()

    def hear(self, ring: SimulatedRing, rssi: int = -50) -> None:
        """Hear one advertisement of a ring, unless the ring is in use."""
        if ring.client:
            return
        address = ring.paired.get(self.source, ring.address)
        self.rings[address] = ring
        flags = 0x60 | (2 if ring.on_charger else 0)
        self.hear_device(
            address,
            None if ring.tag is None else bytes((4, flags, ring.tag, 1)),
            rssi=rssi,
        )

    async def ask(self, address: str, adapter: str) -> BLEDevice | None:
        """Tell what the operating system knows about a device by now."""
        if adapter != self.name or address not in self.rings:
            return None
        paired = self.source in self.rings[address].paired
        return BLEDevice(address, None, {"props": {"Paired": paired}})

    def hear_device(
        self,
        address: str,
        data: bytes | None,
        uuids: tuple[str, ...] = (SERVICE_UUID,),
        rssi: int = -50,
    ) -> None:
        """Hear one advertisement of anything."""
        path = f"/org/bluez/{self.name}/dev_{address.replace(':', '_')}"
        self.scanner._async_on_advertisement(
            address,
            rssi,
            None,
            list(uuids),
            {},
            {COMPANY_ID: data} if data else {},
            None,
            {"path": path} if self.built_in else {},
            self._monotonic(),
        )


class SimulatedClient:
    """Stands in for the Bluetooth client of an adapter."""

    def __init__(
        self,
        adapter: SimulatedAdapter,
        device: Any,
        disconnected_callback: Callable[[], None],
        **_kwargs: Any,
    ) -> None:
        """Know the ring by the address the adapter reported."""
        self.address = device.address
        self.is_connected = False
        self._adapter = adapter
        self._ring = adapter.rings[device.address]
        self._disconnected = disconnected_callback

    @property
    def services(self) -> SimpleNamespace:
        """Return what a ring offers."""
        known = {uuid: uuid for uuid in (WRITE_UUID, NOTIFY_UUID)}
        return SimpleNamespace(get_characteristic=known.get)

    async def connect(self, pair: bool, **_kwargs: Any) -> None:
        """Connect, and encrypt the link."""
        ring, source = self._ring, self._adapter.source
        await asyncio.sleep(0)
        if ring.client:
            raise BleakError("the ring is connected to another device")
        if source not in ring.paired:
            # A machine pairs without being asked when a device wants it to.
            if ring.refuses_to_pair or not (pair or self._adapter.built_in):
                raise BleakError("Pairing failed due to error: 85")
            ring.paired[source] = self.address
        if self._adapter.built_in:
            # It learns the ring's own address then, but may go on to report the
            # ring under the old one until it is started again.
            self.address = own_address(ring.ring)
        ring.client = self
        self.is_connected = True

    async def start_notify(
        self, _characteristic: str, callback: Callable[[bytearray], None], **_: Any
    ) -> None:
        """Subscribe."""
        self._ring.notify = lambda data: callback(bytearray(data))

    async def write_gatt_char(
        self, characteristic: str, data: bytes, response: bool
    ) -> None:
        """Write a frame."""
        assert characteristic == WRITE_UUID
        assert response
        if not self.is_connected:
            raise BleakError("not connected")
        await self._ring.write(data)

    async def disconnect(self) -> None:
        """End the link."""
        await asyncio.sleep(0)
        self.drop()

    def drop(self) -> None:
        """Lose the link."""
        if self.is_connected:
            self.is_connected = False
            self._ring.client = self._ring.notify = None
            self._ring.lock()
            self._ring.left.set()
            self._disconnected()
