"""The Bluetooth link to the ring.

A ring only talks over an encrypted link, and the keys for that stay in the
adapter or proxy that was paired with it. Home Assistant's own client goes
through whichever adapter hears a device best, and tries again by itself. Here
one given adapter is used, once, so that no other adapter is ever paired with
the ring, and a ring that refuses is left alone.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager
import logging
import re
from typing import NamedTuple

from bleak.backends.client import BaseBleakClient, get_platform_client_backend_type
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS, get_device_by_adapter
from bleak_retry_connector.bluez import adapter_from_path, address_from_path

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BaseHaScanner, BluetoothScannerDevice
from homeassistant.core import HomeAssistant, callback

from .protocol import COMPANY_ID, NOTIFY_UUID, WRITE_UUID, Beacon, parse_beacon
from .session import RingError, Session

_LOGGER = logging.getLogger(__name__)

# Seconds
CONNECT_LIMIT = 20
LINK_LIMIT = 40
DISCONNECT_LIMIT = 10

# What may go wrong with a link. Not all of it is a BleakError: the Bluetooth
# service of the system may end meanwhile, or a proxy may not know how to pair.
_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, OSError, RuntimeError)
# How the Bluetooth stacks say that the ring turned the pairing down, or that
# the adapter no longer has it.
_REFUSALS = (
    "pairing failed",
    "authenticationfailed",
    "authenticationrejected",
    "insufficient auth",
    "insufficient enc",
    "auth fail",
    "not encrypted",
)
# An ESP32 reports these two when the ring did not answer in time.
_TIMEOUTS = ("error: 99", "error: 102")
_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}([:_][0-9A-Fa-f]{2}){5}")


class LinkError(RingError):
    """The ring could not be reached. The next try may work."""


class NotPairedError(RingError):
    """The ring and this adapter are not paired. Trying again does not help."""


class Visit(NamedTuple):
    """An open link to an unlocked ring."""

    session: Session
    # The ring's address, which may have become another one by pairing
    address: str
    # What the ring says about its firmware
    firmware: bytes


def adapter_name(scanner: BaseHaScanner) -> str:
    """Return what an adapter or proxy is called, without its address."""
    return scanner.name.removesuffix(f" ({scanner.source})")


def beacon(device: BluetoothScannerDevice) -> Beacon | None:
    """Return what the ring announced to this adapter."""
    data = device.advertisement.manufacturer_data.get(COMPANY_ID, b"")
    return parse_beacon(data)


@callback
def async_devices(
    hass: HomeAssistant, heard: str, known: Collection[str] = ()
) -> list[BluetoothScannerDevice]:
    """Return through which adapters a ring that was heard can be reached.

    An adapter of this machine may hear a ring that it is paired with under one
    of the known addresses, and still have it on its list under another.
    """
    return [
        device
        for address in dict.fromkeys((heard, *known) if heard in known else (heard,))
        for device in bluetooth.async_scanner_devices_by_address(hass, address)
    ]


@asynccontextmanager
async def async_visit(
    device: BluetoothScannerDevice,
    key: bytes,
    ring: bytes | None = None,
    *,
    pair: bool = False,
) -> AsyncIterator[Visit]:
    """Connect once through one adapter, sign in, and end the link in any case.

    ``pair`` stands for the owner's consent to a new pairing.
    """

    async def write(frame: bytes) -> None:
        try:
            # With a response, so that a refusal is an error and not silence
            await client.write_gatt_char(command, frame, True)
        except _ERRORS as err:
            raise _explain(err) from err

    session = Session(write, key, ring)
    client = _client(device, session.closed)
    if device.scanner.connector is not None:
        # A proxy does not tell whether it still has the pairing. Asked to pair,
        # it encrypts the link with it. If it has lost it, it asks the ring for
        # a new one, and a ring that knows the proxy is reported to refuse that.
        pair = True
    elif not pair and not await _is_paired(device):
        raise NotPairedError("this adapter is not paired with the ring")
    _LOGGER.debug(
        "Connecting through %s at %s dBm, %s",
        type(device.scanner).__name__,
        device.advertisement.rssi,
        "asking to pair" if pair else "paired before",
    )
    try:
        try:
            async with asyncio.timeout(LINK_LIMIT):
                await client.connect(pair, timeout=CONNECT_LIMIT)
                command = client.services.get_characteristic(WRITE_UUID)
                answers = client.services.get_characteristic(NOTIFY_UUID)
                if command is None or answers is None:
                    raise LinkError("the device has no ring service")
                await client.start_notify(
                    answers, lambda data: session.received(bytes(data)), bluez={}
                )
        except _ERRORS as err:
            raise _explain(err) from err
        firmware = await session.unlock()
        _LOGGER.debug("The ring accepted the key")
        yield Visit(session, client.address, firmware)
    finally:
        await _close(client)


def _client(
    device: BluetoothScannerDevice, on_disconnect: Callable[[], None]
) -> BaseBleakClient:
    """Return the client that Home Assistant would use for this adapter."""
    connector = device.scanner.connector
    slots = device.scanner.get_allocations()
    if (connector is not None and not connector.can_connect()) or (
        slots is not None and slots.slots and not slots.free
    ):
        raise LinkError("the adapter has no free connection")
    backend = connector.client if connector else get_platform_client_backend_type()[0]
    return backend(
        device.ble_device,
        disconnected_callback=on_disconnect,
        services=None,
        timeout=CONNECT_LIMIT,
        bluez={},
    )


async def _is_paired(device: BluetoothScannerDevice) -> bool:
    """Ask whether an adapter of this machine is paired with the ring.

    What came with the advertisement does not tell: it is from when the adapter
    first heard the ring, which may have been before they were paired.
    """
    details = device.ble_device.details
    path = details.get("path") if isinstance(details, dict) else None
    known = path and await get_device_by_adapter(
        address_from_path(path), adapter_from_path(path)
    )
    return bool(known and known.details["props"].get("Paired"))


async def _close(client: BaseBleakClient) -> None:
    """End the link, also if the visit is stopped meanwhile. A ring has only one."""
    ending = asyncio.create_task(_disconnect(client))
    try:
        await asyncio.shield(ending)
    except asyncio.CancelledError:
        await ending
        raise


async def _disconnect(client: BaseBleakClient) -> None:
    try:
        if client.is_connected:
            async with asyncio.timeout(DISCONNECT_LIMIT):
                await client.disconnect()
    except _ERRORS as err:
        _LOGGER.debug("The link did not end cleanly: %s", _explain(err))


def _explain(err: Exception) -> RingError:
    """Tell a refusal from a link that was only too weak."""
    # Some of these texts contain the address of the ring.
    text = _ADDRESS.sub("(address)", str(err)) or type(err).__name__
    lower = text.lower()
    if isinstance(err, NotImplementedError) or (
        any(refusal in lower for refusal in _REFUSALS) and not lower.endswith(_TIMEOUTS)
    ):
        return NotPairedError(text)
    return LinkError(text)
