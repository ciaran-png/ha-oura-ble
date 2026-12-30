"""Setting up a ring: its key, then pairing with it.

A new ring, a new key and a new place for the charger all take the same way:
enter the key, put the ring on its charger, pick it, pair. Nothing is saved
before the ring has accepted the key.
"""

import asyncio
from collections.abc import Callable, Coroutine, Mapping
from contextlib import nullcontext
from hashlib import sha256
from itertools import count
import logging
import time
from typing import Any

import probatio as pb

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothScannerDevice,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import (
    SOURCE_BLUETOOTH,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    BLUETOOTH_URL,
    CONF_ADDRESSES,
    CONF_KEY,
    CONF_RING,
    CONF_SOURCE,
    CONF_TAG,
    DOMAIN,
    KEY_URL,
    NAME,
    WEAKEST,
)
from .coordinator import storage
from .link import NotPairedError, adapter_name, async_devices, async_visit, beacon
from .protocol import (
    CASE_SERVICE_UUID,
    COMPANY_ID,
    SERVICE_UUID,
    Beacon,
    own_address,
    parse_beacon,
    ring_address,
)
from .session import KeyRefusedError, OtherRingError, RingError

_LOGGER = logging.getLogger(__name__)

# Seconds. A ring on its charger is heard every few seconds.
SEARCH = 15
# A ring that was offered may still be picked after this long.
HEARD = 120

_REFUSED = {
    KeyRefusedError.WRONG_KEY: "wrong_key",
    KeyRefusedError.RESET: "ring_reset",
    KeyRefusedError.OTHER_DEVICE: "other_device",
}
# The form in which something can be done about an error. Any other ends the flow.
_FORMS = dict.fromkeys(_REFUSED.values(), "key") | dict.fromkeys(
    ("not_heard", "only_known", "not_paired", "not_reached"), "place_ring"
)
# What is said at the end if the ring was set up before
_UPDATED = {
    SOURCE_REAUTH: "reauth_successful",
    SOURCE_RECONFIGURE: "reconfigure_successful",
}


def _is_ring(info: BluetoothServiceInfoBleak) -> bool:
    if CASE_SERVICE_UUID in info.service_uuids:
        return False
    # How a Gen 3 writes its company data is not known.
    return SERVICE_UUID in info.service_uuids or _said(info) is not None


def _said(info: BluetoothServiceInfoBleak) -> Beacon | None:
    return parse_beacon(info.manufacturer_data.get(COMPANY_ID, b""))


class OuraConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a ring, or set it up again."""

    def __init__(self) -> None:
        """Know nothing yet."""
        self._key = b""
        self._device: BluetoothScannerDevice | None = None
        self._found: dict[str, Any] = {}
        # What the search or the check came to. It is shown in the next form.
        self._error: str | None = None
        self._task: asyncio.Task[None] | None = None

    # Four ways in

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Offer a ring that was heard: once, however often its address changes."""
        if not _is_ring(discovery_info):
            return self.async_abort(reason="not_a_ring")
        said = _said(discovery_info)
        tag = said.tag if said else None
        if any(
            tag is None
            or tag == entry.data[CONF_TAG]
            or discovery_info.address in entry.data[CONF_ADDRESSES]
            for entry in self._async_current_entries(include_ignore=False)
        ):
            # Before a unique ID is set. After that, Home Assistant would note
            # the address in the entry and load the ring anew each time.
            return self.async_abort(reason="already_configured")
        unique_id = _card_id(tag)
        for flow in self._async_in_progress(
            include_uninitialized=True, match_context={"unique_id": unique_id}
        ):
            context = flow["context"]
            if context["source"] != SOURCE_BLUETOOTH or context.get(
                "dismiss_protected"
            ):
                return self.async_abort(reason="already_in_progress")
            # The same ring under an older address: the card moves on.
            self.hass.config_entries.flow.async_abort(flow["flow_id"])
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        # There may be cards of other rings next to this one.
        if devices := async_devices(self.hass, discovery_info.address):
            where = _where(max(devices, key=_rssi))
            self.context["title_placeholders"] = {"name": f"{NAME}, {where}"}
        return await self.async_step_key()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Begin by hand."""
        if not bluetooth.async_scanner_count(self.hass, connectable=True):
            return self.async_abort(reason="no_bluetooth")
        return await self.async_step_key()

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Begin because the ring does not accept the key any more."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new key."""
        return await self._async_ask_for_key("reauth_confirm", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Begin to pair again, with the key that is saved or with a new one."""
        if user_input is not None and not user_input.get(CONF_KEY):
            entry = self._entry()
            assert entry
            self._key = bytes.fromhex(entry.data[CONF_KEY])
            return await self.async_step_place_ring()
        return await self._async_ask_for_key("reconfigure", user_input, pb.Optional)

    # One way through

    async def async_step_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the key of the ring."""
        return await self._async_ask_for_key("key", user_input)

    async def _async_ask_for_key(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        marker: type[pb.Marker] = pb.Required,
    ) -> ConfigFlowResult:
        error, self._error = self._error, None
        # A finished check comes here with an input that nobody made.
        if user_input and not error:
            try:
                self._key = bytes.fromhex(user_input[CONF_KEY])
            except ValueError:
                self._key = b""
            if len(self._key) == 16:
                return await self.async_step_place_ring()
            error = "invalid_key"
        return self.async_show_form(
            step_id=step_id,
            # The saved key is never sent to the browser.
            data_schema=pb.Schema(
                {
                    marker(CONF_KEY): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.PASSWORD, autocomplete="off"
                        )
                    )
                }
            ),
            errors={CONF_KEY: error} if error else {},
            description_placeholders=self._placeholders(),
        )

    async def async_step_place_ring(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say how to get ready for pairing, and what pairing may mean."""
        error, self._error = self._error, None
        if user_input is not None and not error:
            return await self.async_step_searching()
        return self.async_show_form(
            step_id="place_ring",
            errors={"base": error} if error else {},
            description_placeholders=self._placeholders(),
        )

    async def async_step_searching(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Listen for a while: a ring just put on its charger takes a moment."""
        return self._async_work("searching", self._async_search, "pick_ring")

    async def _async_search(self) -> None:
        await asyncio.sleep(SEARCH)
        if not self._rings(SEARCH):
            self._error = "only_known" if self._heard(SEARCH) else "not_heard"

    async def async_step_pick_ring(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the owner say which ring to pair with, even if only one is heard."""
        rings = self._rings(HEARD if user_input else SEARCH)
        if user_input:
            self._device = rings.get(user_input[CONF_ADDRESS])
            if self._device:
                return await self.async_step_checking_key()
        if not rings or user_input:
            self._error = "not_heard"
            return await self.async_step_place_ring()
        only = next(iter(rings)) if len(rings) == 1 else pb.UNDEFINED
        return self.async_show_form(
            step_id="pick_ring",
            data_schema=pb.Schema(
                {
                    pb.Required(CONF_ADDRESS, default=only): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=address, label=_label(device))
                                for address, device in rings.items()
                            ],
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_checking_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pair with the ring, and try the key."""
        return self._async_work("checking_key", self._async_check, "finish")

    @callback
    def _async_work(
        self,
        step_id: str,
        work: Callable[[], Coroutine[Any, Any, None]],
        next_step_id: str,
    ) -> ConfigFlowResult:
        """Show that something is going on, and then go on with what came of it."""
        if self._task is None:
            self._task = self.hass.async_create_task(work())
        if not self._task.done():
            return self.async_show_progress(
                step_id=step_id, progress_action=step_id, progress_task=self._task
            )
        err, self._task = self._task.exception(), None
        if isinstance(err, AbortFlow):
            self._error = err.reason
        elif err:
            # The owner can try again, and the log says what it was.
            _LOGGER.error("Unexpected error while %s", step_id, exc_info=err)
            self._error = "not_reached"
        return self.async_show_progress_done(
            next_step_id=_FORMS.get(self._error or "", next_step_id)
        )

    async def _async_check(self) -> None:
        """Pair with the ring that was picked. Only that one is asked."""
        assert self._device
        entry = self._entry()
        ring = bytes.fromhex(entry.data[CONF_RING]) if entry else None
        paused = (
            entry.runtime_data.async_paused()
            if entry and entry.state is ConfigEntryState.LOADED
            else nullcontext()
        )
        try:
            async with (
                paused,
                async_visit(self._device, self._key, ring, pair=True) as visit,
            ):
                said = beacon(self._device)
                ring = ring_address(visit.firmware)
                self._found = {
                    CONF_KEY: self._key.hex(),
                    CONF_SOURCE: self._device.scanner.source,
                    # A proxy keeps the address that the ring had when they were
                    # paired. An adapter of this machine changes over to the
                    # ring's own, sooner or later.
                    CONF_ADDRESSES: sorted(
                        {
                            self._device.ble_device.address,
                            visit.address,
                            own_address(ring),
                        }
                    ),
                    CONF_RING: ring.hex(),
                    CONF_TAG: said.tag if said else None,
                }
        except KeyRefusedError as err:
            self._error = _REFUSED.get(err.status, "wrong_key")
        except OtherRingError:
            self._error = "wrong_ring"
        except NotPairedError as err:
            _LOGGER.warning("The ring did not pair: %s", err)
            self._error = "not_paired"
        except RingError as err:
            _LOGGER.warning("The ring could not be reached: %s", err)
            self._error = "not_reached"

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save what the ring has accepted."""
        if self._error:
            return self.async_abort(reason=self._error)
        # The card of a ring that was added by hand is of no use any more.
        for flow in self._async_in_progress(
            match_context={"unique_id": _card_id(self._found[CONF_TAG])}
        ):
            self.hass.config_entries.flow.async_abort(flow["flow_id"])
        ring = bytes.fromhex(self._found[CONF_RING])
        known = await self.async_set_unique_id(
            sha256(ring).hexdigest()[:16], raise_on_progress=False
        )
        if entry := self._entry() or known:
            if entry.state is ConfigEntryState.LOADED:
                entry.runtime_data.async_set_up_again(
                    new_key=entry.data[CONF_KEY] != self._found[CONF_KEY]
                )
            else:
                # It is disabled. What it remembers may not be true any more.
                await storage(self.hass, entry).async_remove()
            return self.async_update_reload_and_abort(
                entry,
                data=self._found,
                reason=_UPDATED.get(self.source, "already_configured_updated"),
            )
        # The graphs of two rings go by these names.
        taken = {entry.title for entry in self._async_current_entries()}
        names = (f"{NAME} {number}" if number > 1 else NAME for number in count(1))
        weak = self._device is not None and _rssi(self._device) < WEAKEST
        return self.async_create_entry(
            title=next(name for name in names if name not in taken),
            data=self._found,
            description="weak_signal" if weak else None,
            description_placeholders=self._placeholders(),
        )

    def _entry(self) -> ConfigEntry | None:
        """Return the ring that is set up again. None: it is a new one."""
        if self.source not in (SOURCE_REAUTH, SOURCE_RECONFIGURE):
            return None
        if entry := self.hass.config_entries.async_get_entry(self.context["entry_id"]):
            return entry
        raise AbortFlow("ring_removed")

    def _heard(self, seconds: float) -> list[BluetoothServiceInfoBleak]:
        """Return the rings that were heard lately."""
        return [
            info
            for info in bluetooth.async_discovered_service_info(self.hass)
            if _is_ring(info) and time.monotonic() - info.time < seconds
        ]

    def _rings(self, seconds: float) -> dict[str, BluetoothScannerDevice]:
        """Return the rings around, nearest first, with the adapter to use for each.

        A ring changes its address now and then, so one that was not heard for
        a while may be the same as another.
        """
        entry = self._entry()
        known = entry.data[CONF_ADDRESSES] if entry else []
        others = {
            address
            for other in self._async_current_entries(include_ignore=False)
            if entry is None or other.entry_id != entry.entry_id
            for address in other.data[CONF_ADDRESSES]
        }
        found = [
            max(devices, key=_rssi)
            for info in self._heard(seconds)
            if info.address not in others
            and (devices := async_devices(self.hass, info.address, known))
        ]
        return {
            device.ble_device.address: device
            for device in sorted(found, key=_rssi, reverse=True)
        }

    def _placeholders(self) -> dict[str, str]:
        entry = self._entry()
        return {
            "name": entry.title if entry else NAME,
            "scanner": adapter_name(self._device.scanner) if self._device else "",
            "signal": f"{_rssi(self._device)} dBm" if self._device else "",
            "weakest": f"{WEAKEST} dBm",
            "key_url": KEY_URL,
            "bluetooth_url": BLUETOOTH_URL,
        }


def _card_id(tag: int | None) -> str:
    return "ring" if tag is None else f"ring_{tag:02x}"


def _rssi(device: BluetoothScannerDevice) -> int:
    return device.advertisement.rssi


def _where(device: BluetoothScannerDevice) -> str:
    return f"{_rssi(device)} dBm, heard by {adapter_name(device.scanner)}"


def _label(device: BluetoothScannerDevice) -> str:
    said = beacon(device)
    return ("On its charger, " if said and said.on_charger else "") + _where(device)
