"""When to visit the ring, and what came of it."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothScannerDevice,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from . import history
from .const import CONF_ADDRESSES, CONF_KEY, CONF_RING, CONF_SOURCE, DOMAIN, WEAKEST
from .link import LinkError, NotPairedError, adapter_name, async_devices, async_visit
from .memory import Memory
from .protocol import COMPANY_ID, firmware_version, parse_beacon
from .session import CounterRestartedError, Event, KeyRefusedError, RingError

_LOGGER = logging.getLogger(__name__)

# Seconds
VISIT = 5 * 60
BETWEEN_VISITS = 60 * 60
# The ring has more to tell. The phone gets its turn in between.
CATCHING_UP = 60
# After a visit that brought nothing, doubled each time
PAUSE = 15 * 60
LONGEST_PAUSE = 4 * 3600
# An advertisement older than this does not say that the ring is here now.
HEARD = 30
# If the ring was not read to its end for this long, something is wrong.
OVERDUE = 3 * 24 * 3600

type OuraConfigEntry = ConfigEntry[OuraCoordinator]


def storage(hass: HomeAssistant, entry: ConfigEntry) -> Store[dict[str, Any]]:
    """Return where the memory of a ring is kept."""
    return Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", private=True)


class OuraCoordinator(DataUpdateCoordinator[Memory]):
    """Visits one ring while it is on its charger."""

    config_entry: OuraConfigEntry

    def __init__(self, hass: HomeAssistant, entry: OuraConfigEntry) -> None:
        """Take what the setup found out about the ring."""
        super().__init__(hass, _LOGGER, config_entry=entry, name=entry.title)
        self.data = Memory()
        # As the ring itself says. None: it was not heard lately.
        self.on_charger: bool | None = None
        self._weak = False
        self.identifier = (DOMAIN, str(entry.unique_id))
        self.overdue = False
        # For the diagnostics
        self.visits = 0
        self.error: RingError | None = None

        self._storage = storage(hass, entry)
        self._key = bytes.fromhex(entry.data[CONF_KEY])
        self._ring = bytes.fromhex(entry.data[CONF_RING])
        self.addresses: list[str] = entry.data[CONF_ADDRESSES]
        self._failures = 0
        self._refusals = 0
        self._paused = False
        self._task: asyncio.Task[None] | None = None
        self._answered = asyncio.Event()
        # The last advertisement that the paired adapter heard
        self._heard: BluetoothServiceInfoBleak | None = None
        # Whether this visit brought anything new, the two newest records that it
        # saw, and when that was
        self._brought = False
        self._newest: list[int] = []
        self._seen = 0.0

    async def async_load(self) -> None:
        """Go on where the last run of Home Assistant stopped."""
        self.data = Memory.load(await self._storage.async_load())

    @callback
    def async_listen(self) -> None:
        """Wait for the ring to be heard. Away from its charger it is mostly silent."""
        for address in self.addresses:
            for stop in (
                bluetooth.async_register_advertisement_callback(
                    self.hass, self._async_heard, address
                ),
                bluetooth.async_track_unavailable(
                    self.hass, self._async_gone, address, connectable=True
                ),
            ):
                self.config_entry.async_on_unload(stop)
        self.config_entry.async_on_unload(
            async_track_time_interval(self.hass, self._async_tell, timedelta(hours=1))
        )
        self._async_tell()

    async def async_stop(self) -> None:
        """End a visit that is going on, and keep what it brought."""
        await self._async_end_visit()
        try:
            await self._storage.async_save(self.data.dump())
        except WriteError as err:
            # Raised from Home Assistant 2027.1 on. The ring is let go all the same.
            _LOGGER.error("What the ring said could not be saved: %s", err)
        for issue in ("not_paired", "not_read"):
            self._async_tell_about(issue, False)

    @asynccontextmanager
    async def async_paused(self) -> AsyncIterator[None]:
        """Leave the ring to the config flow. It takes one connection at a time."""
        self._paused = True
        try:
            await self._async_end_visit()
            yield
        finally:
            self._paused = False

    async def async_read_now(self) -> None:
        """Visit the ring at once. Return when it has accepted the key."""
        if self._visiting or self._paused:
            raise self._error("read_in_progress")
        if (device := self._async_find()) is None:
            raise self._error("ring_not_heard")
        self._async_start(device)
        await self._answered.wait()
        if self.error:
            raise self._error(_reason(self.error)) from self.error

    async def _async_update_data(self) -> Memory:
        """Return what is known. The ring is read when it is heard, not on demand."""
        return self.data

    @property
    def _visiting(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def _due(self) -> bool:
        # A longer wait than there is means that a clock was wrong.
        return not 0 < self.data.next_visit - time.time() <= LONGEST_PAUSE

    async def _async_end_visit(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task})
            # A visit that had not even begun does not say so by itself.
            self._answered.set()
            # It was not the ring that ended it.
            self.data.next_visit = 0

    @callback
    def _async_heard(self, info: BluetoothServiceInfoBleak) -> None:
        """Visit the ring if that is due and the paired adapter hears it well."""
        # Whoever hears it. An adapter that has only half of it says nothing.
        if said := parse_beacon(info.manufacturer_data.get(COMPANY_ID, b"")):
            self._async_set_on_charger(said.on_charger)
        if info.source != self.config_entry.data[CONF_SOURCE]:
            return
        self._heard = info
        weak = info.rssi < WEAKEST
        if weak and not self._weak and self._due:
            _LOGGER.debug(
                "The ring is heard at %s dBm, too weak to be read. It takes %s dBm",
                info.rssi,
                WEAKEST,
            )
        self._weak = weak
        if (
            self._due
            and self.on_charger is not False
            and not weak
            and not (self._visiting or self._paused or self.data.unpaired)
            and self._refusals < 2
            and (device := self._async_find())
        ):
            self._async_start(device)

    @callback
    def _async_gone(self, _info: BluetoothServiceInfoBleak) -> None:
        # The adapter may have gone over to another address of the ring.
        if not any(
            bluetooth.async_address_present(self.hass, address)
            for address in self.addresses
        ):
            self._async_set_on_charger(None)

    @callback
    def _async_set_on_charger(self, on_charger: bool | None) -> None:
        if on_charger != self.on_charger:
            self.on_charger = on_charger
            self.async_update_listeners()

    @callback
    def _async_find(self) -> BluetoothScannerDevice | None:
        """Return the ring as the paired adapter hears it, if it does."""
        if self._heard is None or time.monotonic() - self._heard.time > HEARD:
            return None
        for device in async_devices(self.hass, self._heard.address, self.addresses):
            if device.scanner.source == self._heard.source:
                return device
        return None

    @callback
    def _async_start(self, device: BluetoothScannerDevice) -> None:
        self.error = None
        self._answered.clear()
        # In case it ends in a way that nobody expected
        self.data.next_visit = time.time() + PAUSE
        self._task = self.config_entry.async_create_background_task(
            self.hass, self._async_visit(device), f"{DOMAIN} visit", eager_start=False
        )

    async def _async_visit(self, device: BluetoothScannerDevice) -> None:
        """Visit the ring once, and take whatever it brings."""
        self.visits += 1
        self._brought, self._newest = False, []
        complete = False
        # If Home Assistant stops now, the records so far are not lost.
        self._storage.async_delay_save(self.data.dump, 2 * VISIT)
        try:
            async with async_visit(device, self._key, self._ring) as visit:
                self._answered.set()
                self._refusals = 0
                self.data.unpaired = False
                # Nobody has to look for a new key any more.
                for flow in self.config_entry.async_get_active_flows(
                    self.hass, {SOURCE_REAUTH}
                ):
                    self.hass.config_entries.flow.async_abort(flow["flow_id"])
                self.data.firmware = firmware_version(visit.firmware)
                self.data.battery = await visit.session.battery()
                complete = await visit.session.read(
                    self.data.position, self._add, VISIT
                )
        except RingError as err:
            self.error = err
        except Exception as err:
            _LOGGER.exception("Unexpected error while the ring was read")
            self.error = LinkError(type(err).__name__)
        finally:
            self._answered.set()
        await self._async_after_visit(complete)

    @callback
    def _add(self, events: list[Event], position: int) -> None:
        """Keep records and the position for the next visit, both or neither."""
        self._brought |= self.data.add(events, position)
        if events:
            ticks = {*self._newest, *(tick for tick, _, _ in events)}
            self._newest, self._seen = sorted(ticks)[-2:], time.time()

    async def _async_after_visit(self, complete: bool) -> None:
        """Work out what is new, when to come again, and what to tell the owner."""
        if isinstance(self.error, CounterRestartedError):
            self.data.start_over()
            self._brought = True
        elif isinstance(self.error, NotPairedError):
            self.data.unpaired = True
        elif isinstance(self.error, KeyRefusedError):
            # Rings have refused the right key once in a while, so a key that
            # was fine before gets a second chance. A ring that was reset has
            # another key.
            self._refusals += 2 if self.error.status == KeyRefusedError.RESET else 1
            if self._refusals >= 2:
                self.config_entry.async_start_reauth(self.hass)
        if complete:
            self.data.last_read = time.time()
            if self._newest:
                self.data.note(self._newest, self._seen)
        if complete or self._brought:
            self._failures = 0
            pause = BETWEEN_VISITS if complete else CATCHING_UP
        else:
            pause = min(PAUSE * 2**self._failures, LONGEST_PAUSE)
            self._failures += 1
        self.data.next_visit = time.time() + pause
        _LOGGER.debug(
            "Visit %s is over: %s. The next one is due in %s min",
            self.visits,
            self.error or ("all was read" if complete else "the ring has more"),
            pause // 60,
        )
        if complete or self._brought:
            found = await self.hass.async_add_executor_job(
                self.data.digest, time.time(), dt_util.get_default_time_zone()
            )
            history.async_write(
                self.hass, str(self.config_entry.unique_id), self.ring_name, found
            )
            self.data.show(found, complete=complete)
            self.data.drop_old(found.tick, time.time())
        self._storage.async_delay_save(self.data.dump, 1)
        self._async_tell()
        self.async_set_updated_data(self.data)

    @callback
    def async_set_up_again(self, *, new_key: bool) -> None:
        """Take note that the ring was paired anew. A new key means it was reset."""
        self.data.unpaired = False
        self.data.next_visit = 0
        if new_key:
            self.data.start_over()

    @callback
    def _async_tell(self, _now: datetime | None = None) -> None:
        """Tell the owner if the ring needs attention, and no longer than that."""
        last = self.data.last_read or self.config_entry.created_at.timestamp()
        overdue = time.time() - last > OVERDUE
        self._async_tell_about("not_paired", self.data.unpaired)
        self._async_tell_about("not_read", overdue and not self.data.unpaired)
        if overdue != self.overdue:
            self.overdue = overdue
            self.async_update_listeners()

    @callback
    def _async_tell_about(self, key: str, wrong: bool) -> None:
        issue_id = f"{key}_{self.config_entry.entry_id}"
        if not wrong:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=key,
            translation_placeholders={
                "name": self.ring_name,
                "scanner": self.scanner_name,
            },
        )

    @callback
    def async_register(self) -> dr.DeviceEntry:
        """Describe the ring, with the firmware it has now."""
        return dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={self.identifier},
            name=self.config_entry.title,
            manufacturer="Oura",
            sw_version=self.data.firmware,
        )

    @property
    def ring_name(self) -> str:
        """Return what the owner calls the ring."""
        return self.async_register().name_by_user or self.config_entry.title

    @property
    def scanner_name(self) -> str:
        """Return the name of the adapter that is paired with the ring."""
        source = self.config_entry.data[CONF_SOURCE]
        scanner = bluetooth.async_scanner_by_source(self.hass, source)
        return adapter_name(scanner) if scanner else "its Bluetooth adapter"

    def _error(self, key: str) -> HomeAssistantError:
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"scanner": self.scanner_name},
        )


def _reason(err: RingError) -> str:
    if isinstance(err, NotPairedError):
        return "not_paired"
    if isinstance(err, KeyRefusedError):
        return "key_refused"
    return "read_failed"
