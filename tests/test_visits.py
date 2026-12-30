"""When the ring is visited, what comes of it, and what is shown."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import closing
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from bleak.exc import BleakError
import pytest

from custom_components.oura_ble import coordinator, protocol
from custom_components.oura_ble.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from .helpers import Clock, MockConfigEntry, async_fire_time_changed, paired_entry
from .invented import DAY, HOUR, MINUTE, Diary
from .simulated_ring import KEY, RING, SimulatedAdapter, SimulatedClient, SimulatedRing

type SetUp = Callable[[SimulatedRing], Awaitable[MockConfigEntry]]


def last_night(clock: Clock, **more: Any) -> Diary:
    """Return the records of a night that ended two hours ago."""
    up = clock.time() - 2 * HOUR
    diary = Diary(up - 20 * DAY)
    diary.clock(up - 9 * HOUR)
    diary.night(up - 8 * HOUR, up, **more)
    diary.beats(up + HOUR, 72)
    return diary


async def hear(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, rssi: int = -50
) -> None:
    """Hear the ring once, and wait until what follows is over."""
    adapter.hear(ring, rssi)
    await hass.async_block_till_done(wait_background_tasks=True)


def state(hass: HomeAssistant, key: str) -> str | None:
    """Return the state of an entity by the end of its unique ID."""
    for entity in er.async_get(hass).entities.values():
        if entity.platform == DOMAIN and entity.unique_id.split("_", 1)[1] == key:
            found = hass.states.get(entity.entity_id)
            return found.state if found else None
    return None


async def press(hass: HomeAssistant) -> None:
    """Press Read now."""
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.oura_ring_read_now"}, blocking=True
    )


async def never(*_args: object, **_kwargs: object) -> None:
    """Take for ever."""
    await asyncio.Event().wait()


def visits(ring: SimulatedRing) -> int:
    """Return how often the ring was asked for its firmware, which comes first."""
    return ring.received.count(protocol.FIRMWARE)


async def test_a_visit(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    diary = last_night(clock, percent=lambda _: 97)
    ring.records = diary.records
    entry = await set_up(ring)
    assert state(hass, "heart_rate") == "unknown"
    assert state(hass, "on_charger") == "unknown"
    assert state(hass, "blood_oxygen") is None

    await hear(hass, adapter, ring)
    assert ring.client is None
    assert all(map(protocol.allowed, ring.received))
    up = clock.time() - 2 * HOUR
    day = dt_util.as_local(dt_util.utc_from_timestamp(up)).date().isoformat()
    assert state(hass, "heart_rate") == "72"
    assert state(hass, "average_sleeping_heart_rate") == "60.0"
    assert state(hass, "lowest_sleeping_heart_rate") == "60"
    assert state(hass, "heart_rate_variability") == "50.0"
    assert state(hass, "skin_temperature") == "33.0"
    assert state(hass, "blood_oxygen") == "97.0"
    assert state(hass, "sleep_end") == dt_util.utc_from_timestamp(up).isoformat()
    assert float(state(hass, "time_in_bed") or 0) == 8
    assert state(hass, "battery") == "73"
    assert state(hass, "on_charger") == "on"
    now = dt_util.utc_from_timestamp(clock.time()).isoformat()
    assert state(hass, "last_read") == now
    # It never sent these.
    for key in ("respiratory_rate", "time_asleep", "deep_sleep", "rem_sleep"):
        assert state(hass, key) is None

    found = hass.states.get("sensor.oura_ring_heart_rate")
    assert found
    measured = found.attributes["measured_at"].timestamp()
    assert abs(measured - (up + HOUR)) <= 60
    assert "state_class" not in found.attributes
    found = hass.states.get("sensor.oura_ring_skin_temperature")
    assert found
    assert found.attributes["night"] == day

    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert (device.name, device.manufacturer) == ("Oura Ring", "Oura")
    assert device.sw_version == "9.8.7"


async def test_stages_and_breathing_appear_when_the_ring_sends_them(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    diary = last_night(clock, breaths=lambda _: 14.5, stages=[0] * 240 + [1] * 720)
    ring.records = diary.records
    entry = await set_up(ring)
    await hear(hass, adapter, ring)
    assert state(hass, "respiratory_rate") == "14.5"
    assert float(state(hass, "time_asleep") or 0) == 8
    assert float(state(hass, "deep_sleep") or 0) == 2
    assert float(state(hass, "awake_in_bed") or 1) == 0
    # They are there from the start the next time.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert float(state(hass, "deep_sleep") or 0) == 2


async def test_once_an_hour_while_it_is_heard(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    ring.records = last_night(clock).records
    await set_up(ring)
    for _ in range(3):
        await hear(hass, adapter, ring)
    assert visits(ring) == 1
    clock.forward(59 * MINUTE)
    await hear(hass, adapter, ring)
    assert visits(ring) == 1
    clock.forward(MINUTE)
    # The very same advertisement again
    await hear(hass, adapter, ring)
    assert visits(ring) == 2


async def test_only_on_its_charger_and_near(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG", "custom_components.oura_ble")
    await set_up(ring)
    ring.on_charger = False
    await hear(hass, adapter, ring)
    assert state(hass, "on_charger") == "off"
    ring.on_charger = True
    for _ in range(3):
        await hear(hass, adapter, ring, rssi=-86)
    assert state(hass, "on_charger") == "on"
    assert visits(ring) == 0
    assert caplog.text.count("heard at -86 dBm, too weak to be read") == 1
    await hear(hass, adapter, ring, rssi=-85)
    assert visits(ring) == 1


async def test_a_ring_that_says_nothing_about_itself(
    hass: HomeAssistant, adapter: SimulatedAdapter, set_up: SetUp
) -> None:
    ring = SimulatedRing(tag=None)
    await set_up(ring)
    await hear(hass, adapter, ring)
    assert state(hass, "on_charger") == "unknown"
    assert visits(ring) == 1


async def test_a_ring_that_falls_silent(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Under one address first, and then under the other one too."""
    entry = await set_up(ring)
    await hear(hass, adapter, ring)
    assert state(hass, "on_charger") == "on"
    ring.paired[adapter.source] = entry.data["addresses"][1]
    for hour, expected in ((1, "on"), (2, "unknown")):
        clock.forward(HOUR)
        if hour == 1:
            await hear(hass, adapter, ring)
        later = clock.monotonic()
        with (
            patch("habluetooth.base_scanner.monotonic_time_coarse", return_value=later),
            patch("habluetooth.manager.monotonic_time_coarse", return_value=later),
        ):
            # One check drops the old advertisements, another one looks what is left.
            # Which of them comes first is chance.
            for _ in range(2):
                async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=hour))
                await hass.async_block_till_done()
        assert state(hass, "on_charger") == expected


async def test_an_adapter_that_hears_half_of_it(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """What the ring says about its charger comes in one of two packets."""
    await set_up(ring)
    await hear(hass, adapter, ring)
    with closing(
        SimulatedAdapter(
            hass, "02:00:00:00:00:02", "Kitchen proxy", monotonic=clock.monotonic
        )
    ) as other:
        other.hear_device(ring.address, None, rssi=-30)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert state(hass, "on_charger") == "on"


async def test_other_addresses_and_other_devices_get_nothing(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
) -> None:
    """Neither another ring of the same model, nor this one under a new address."""
    entry = await set_up(ring)
    before, modified = entry.runtime_data, entry.modified_at
    stranger = SimulatedRing(ring=b"other!", tag=ring.tag)
    for number in range(30):
        stranger.address = f"5B:00:00:00:00:{number:02X}"
        await hear(hass, adapter, stranger)
    adapter.hear_device("7D:00:00:00:00:01", bytes.fromhex("04a00b00"), ())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not stranger.received
    assert entry.runtime_data is before
    assert entry.modified_at == modified
    assert not entry.discovery_keys
    assert not hass.config_entries.flow.async_progress()


async def test_only_through_the_adapter_that_is_paired(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    await set_up(ring)
    with closing(
        SimulatedAdapter(
            hass, "02:00:00:00:00:02", "Kitchen proxy", monotonic=clock.monotonic
        )
    ) as other:
        # The other one is nearer, and hears the address of the pairing as well.
        await hear(hass, other, ring, rssi=-30)
        assert state(hass, "on_charger") == "on"
        assert visits(ring) == 0
        with pytest.raises(HomeAssistantError) as err:
            await press(hass)
        assert err.value.translation_key == "ring_not_heard"
        await hear(hass, adapter, ring, rssi=-70)
        assert visits(ring) == 1
        await hear(hass, other, ring, rssi=-30)
    assert visits(ring) == 1
    assert list(ring.paired) == [adapter.source]


async def test_a_pairing_that_is_gone(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """One attempt, then nothing until the owner acts, also after a restart."""
    entry = await set_up(ring)
    ring.paired.clear()
    ring.refuses_to_pair = True
    attempts = []

    class Counting(SimulatedClient):
        async def connect(self, *args: Any, **kwargs: Any) -> None:
            attempts.append(1)
            await super().connect(*args, **kwargs)

    with patch.object(
        adapter.scanner.connector,
        "client",
        lambda *args, **kwargs: Counting(adapter, *args, **kwargs),
    ):
        for _ in range(30):
            await hear(hass, adapter, ring)
            clock.forward(HOUR)
        assert len(attempts) == 1
        issue = issue_registry.async_get_issue(DOMAIN, f"not_paired_{entry.entry_id}")
        assert issue
        assert issue.translation_placeholders == {
            "name": "Oura Ring",
            "scanner": "Bedroom proxy",
        }
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hear(hass, adapter, ring)
        assert len(attempts) == 1
        assert issue_registry.async_get_issue(DOMAIN, issue.issue_id)
        with pytest.raises(HomeAssistantError) as err:
            await press(hass)
        assert err.value.translation_key == "not_paired"
        assert len(attempts) == 2
    assert not ring.received

    ring.paired[adapter.source] = ring.address
    adapter.hear(ring)
    await press(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not issue_registry.async_get_issue(DOMAIN, issue.issue_id)
    clock.forward(HOUR)
    await hear(hass, adapter, ring)
    assert visits(ring) == 2


async def test_an_adapter_of_the_machine(
    hass: HomeAssistant, built_in: SimulatedAdapter, ring: SimulatedRing, clock: Clock
) -> None:
    """It would pair by itself, so it is asked first whether it is paired."""
    entry = paired_entry(built_in, ring)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hear(hass, built_in, ring)
    assert visits(ring) == 1
    # Later it reports the ring's own address.
    ring.address = ring.paired[built_in.source] = "C6:05:04:03:02:01"
    clock.forward(HOUR)
    await hear(hass, built_in, ring)
    assert visits(ring) == 2
    # The ring was removed from the machine.
    ring.paired.clear()
    clock.forward(HOUR)
    await hear(hass, built_in, ring)
    assert visits(ring) == 2
    assert not ring.paired
    assert str(entry.runtime_data.error) == "this adapter is not paired with the ring"
    assert entry.runtime_data.data.unpaired


@pytest.mark.parametrize("step", ["connect", "start_notify", "write_gatt_char"])
@pytest.mark.parametrize(
    ("error", "unpaired"),
    [
        ("Pairing failed due to error: 85", True),
        ("Pairing failed due to error: 97", True),
        ("Pairing failed due to error: 99", False),
        ("Pairing failed due to error: 102", False),
        (
            "GATT Error address=4A:00:00:00:00:01 error=5 Insufficient authentication",
            True,
        ),
        ("GATT Error address=4A:00:00:00:00:01 error=15 Insufficient encryption", True),
        ("[org.bluez.Error.AuthenticationFailed] Authentication Failed", True),
        ("[org.bluez.Error.Failed] le-connection-abort-by-local", False),
        ("Timeout waiting for connect response", False),
        ("", False),
        # The Bluetooth service of the system has ended.
        (BrokenPipeError(32, "Broken pipe"), False),
        (EOFError(), False),
        (AttributeError("'NoneType' object has no attribute 'call'"), False),
        # An old proxy
        (NotImplementedError("pairing"), True),
        # Nobody has seen this one.
        (KeyError("4A:00:00:00:00:01"), False),
    ],
)
async def test_what_an_error_means(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    error: str | Exception,
    unpaired: bool,
    step: str,
) -> None:
    entry = await set_up(ring)
    if isinstance(error, str):
        error = BleakError(error)
    with patch.object(SimulatedClient, step, side_effect=error):
        await hear(hass, adapter, ring)
    found = entry.runtime_data
    assert found.data.unpaired == unpaired
    assert found.error
    assert "4A:00" not in str(found.error)
    assert ring.client is None


@pytest.mark.parametrize("error", [TimeoutError, EOFError, KeyError])
async def test_longer_and_longer_pauses_after_failures(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    error: type[Exception],
) -> None:
    entry = await set_up(ring)
    with patch.object(SimulatedClient, "connect", side_effect=error):
        for minutes in (15, 30, 60, 120, 240, 240):
            before = entry.runtime_data.visits
            await hear(hass, adapter, ring)
            clock.forward(minutes * MINUTE - 1)
            await hear(hass, adapter, ring)
            assert entry.runtime_data.visits == before + 1
            clock.forward(1)
    await hear(hass, adapter, ring)
    assert visits(ring) == 1
    # One good visit, and everything is as before.
    with patch.object(SimulatedClient, "connect", side_effect=error):
        clock.forward(HOUR)
        await hear(hass, adapter, ring)
        clock.forward(15 * MINUTE)
        await hear(hass, adapter, ring)
        assert entry.runtime_data.visits == 9


async def test_a_pause_outlives_a_restart(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    entry = await set_up(ring)
    with patch.object(SimulatedClient, "connect", side_effect=TimeoutError):
        await hear(hass, adapter, ring)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hear(hass, adapter, ring)
    assert visits(ring) == 0
    clock.forward(15 * MINUTE)
    await hear(hass, adapter, ring)
    assert visits(ring) == 1


async def test_a_clock_that_was_wrong(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """A machine that started with the date of next year does not wait for it."""
    await set_up(ring)
    clock.forward(365 * DAY)
    await hear(hass, adapter, ring)
    assert visits(ring) == 1
    clock.forward(-365 * DAY)
    await hear(hass, adapter, ring)
    assert visits(ring) == 2


async def test_an_adapter_without_a_free_connection(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
) -> None:
    entry = await set_up(ring)
    adapter.free = False
    await hear(hass, adapter, ring)
    assert "no free connection" in str(entry.runtime_data.error)
    assert not entry.runtime_data.data.unpaired


@pytest.mark.parametrize("step", ["connect", "start_notify"])
async def test_a_link_that_does_not_come_about(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    step: str,
) -> None:
    """The ring is not kept from everybody else for long."""
    entry = await set_up(ring)
    with (
        patch.object(SimulatedClient, step, side_effect=never),
        patch("custom_components.oura_ble.link.LINK_LIMIT", 0.05),
    ):
        async with asyncio.timeout(5):
            await hear(hass, adapter, ring)
    assert str(entry.runtime_data.error) == "TimeoutError"
    assert ring.client is None


async def test_a_device_without_the_ring_service(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
) -> None:
    entry = await set_up(ring)
    with patch.object(SimulatedClient, "services") as services:
        services.get_characteristic.return_value = None
        await hear(hass, adapter, ring)
    assert "no ring service" in str(entry.runtime_data.error)
    assert ring.client is None


def reauths(hass: HomeAssistant) -> list[Any]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


async def test_a_refused_key(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """One more try, then the owner is asked for a new one."""
    await set_up(ring)
    ring.key = bytes(16)
    await hear(hass, adapter, ring)
    assert not reauths(hass)
    assert state(hass, "last_read") == "unknown"
    clock.forward(14 * MINUTE)
    await hear(hass, adapter, ring)
    assert visits(ring) == 1
    clock.forward(MINUTE)
    await hear(hass, adapter, ring)
    assert visits(ring) == 2
    assert len(reauths(hass)) == 1
    clock.forward(DAY)
    await hear(hass, adapter, ring)
    assert visits(ring) == 2


async def test_a_key_that_was_refused_by_mistake(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    await set_up(ring)
    for _ in range(3):
        ring.verdict = 3
        await hear(hass, adapter, ring)
        clock.forward(HOUR)
        ring.verdict = None
        await hear(hass, adapter, ring)
        clock.forward(HOUR)
    assert visits(ring) == 6
    assert not reauths(hass)
    # Twice in a row. Then the owner reads the ring by hand.
    ring.verdict = 3
    for _ in range(2):
        await hear(hass, adapter, ring)
        clock.forward(HOUR)
    assert reauths(hass)
    ring.verdict = None
    adapter.hear(ring)
    await press(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not reauths(hass)


async def test_a_ring_that_was_reset(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
) -> None:
    await set_up(ring)
    ring.verdict = 2
    adapter.hear(ring)
    with pytest.raises(HomeAssistantError) as err:
        await press(hass)
    assert err.value.translation_key in ("key_refused", "read_in_progress")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(reauths(hass)) == 1


async def test_another_ring_under_the_same_address(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
) -> None:
    """It gets no answer made with the key."""
    await set_up(ring)
    stranger = SimulatedRing(ring=b"other!", paired=dict(ring.paired))
    await hear(hass, adapter, stranger)
    assert stranger.received == [protocol.FIRMWARE]
    assert state(hass, "last_read") == "unknown"


async def test_a_visit_that_breaks_off(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The next one follows in a minute and goes on where it stopped."""
    ring.records = last_night(clock).records
    ring.breaks_after = 300
    entry = await set_up(ring)
    await hear(hass, adapter, ring)
    position = entry.runtime_data.data.position
    assert position > 0
    # Not the latest, so not shown. But the owner sees that it goes on.
    assert state(hass, "heart_rate") == "unknown"
    assert state(hass, "newest_measurement") != "unknown"
    clock.forward(59)
    await hear(hass, adapter, ring)
    assert visits(ring) == 1
    ring.breaks_after = None
    clock.forward(1)
    ring.received.clear()
    await hear(hass, adapter, ring)
    assert ring.requests[0][0] == position - 1
    assert state(hass, "heart_rate") == "72"
    assert float(state(hass, "time_in_bed") or 0) == 8
    kept = entry.runtime_data.data.records
    assert len(kept) == len(set(kept)) == len(ring.records)


async def test_a_visit_that_takes_too_long(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The phone gets its turn."""
    ring.records = last_night(clock).records
    entry = await set_up(ring)
    with patch.object(coordinator, "VISIT", 0):
        await hear(hass, adapter, ring)
    assert state(hass, "last_read") == "unknown"
    assert entry.runtime_data.error is None
    clock.forward(15 * MINUTE)
    await hear(hass, adapter, ring)
    assert state(hass, "last_read") != "unknown"


async def test_unloading_ends_a_visit(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
) -> None:
    entry = await set_up(ring)
    ring.hangs = True
    with patch("custom_components.oura_ble.session.REPLY", 3600):
        adapter.hear(ring)
        async with asyncio.timeout(5):
            await ring.asked.wait()
            assert ring.client
            with pytest.raises(HomeAssistantError) as err:
                await press(hass)
            assert err.value.translation_key == "read_in_progress"
            assert await hass.config_entries.async_unload(entry.entry_id)
    assert ring.client is None
    assert entry.state is ConfigEntryState.NOT_LOADED
    await hear(hass, adapter, ring)
    assert len(ring.received) == 1
    # It was not the ring that ended the visit, so there is no pause.
    ring.hangs = False
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hear(hass, adapter, ring)
    assert visits(ring) == 2


async def test_unloading_while_the_link_ends(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
) -> None:
    """It has to end all the same: a ring has only one."""
    entry = await set_up(ring)
    leaving, disconnect = asyncio.Event(), SimulatedClient.disconnect

    async def slowly(client: SimulatedClient) -> None:
        leaving.set()
        await asyncio.sleep(0.01)
        await disconnect(client)

    with patch.object(SimulatedClient, "disconnect", slowly):
        adapter.hear(ring)
        async with asyncio.timeout(5):
            await leaving.wait()
            assert ring.client
            assert await hass.config_entries.async_unload(entry.entry_id)
    assert ring.client is None


async def test_unloading_while_nothing_can_be_saved(
    hass: HomeAssistant,
    ring: SimulatedRing,
    set_up: SetUp,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Home Assistant 2027.1 raises the error. Earlier releases only log it."""
    entry = await set_up(ring)
    no_space = WriteError("No space left on device")
    with patch.object(Store, "_async_write_data", side_effect=no_space):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert "No space left on device" in caplog.text


async def test_a_restart(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Values and position are still there, and nothing is read twice."""
    ring.records = last_night(clock).records
    entry = await set_up(ring)
    await hear(hass, adapter, ring)
    memory = entry.runtime_data.data
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.data is not memory
    assert entry.runtime_data.data == memory
    assert state(hass, "heart_rate") == "72"
    ring.received.clear()
    await hear(hass, adapter, ring)
    assert not ring.received
    clock.forward(HOUR)
    await hear(hass, adapter, ring)
    assert ring.requests[0][0] == memory.position - 1
    assert len(entry.runtime_data.data.records) == len(ring.records)


async def test_a_removed_ring_is_forgotten(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    hass_storage: dict[str, Any],
) -> None:
    entry = await set_up(ring)
    await hear(hass, adapter, ring)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert f"oura_ble.{entry.entry_id}" in hass_storage
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert f"oura_ble.{entry.entry_id}" not in hass_storage
    # It is offered again.
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["handler"] == DOMAIN


async def test_a_ring_that_is_not_read_for_days(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    issue_registry: ir.IssueRegistry,
) -> None:
    ring.records = last_night(clock).records
    entry = await set_up(ring)
    await hear(hass, adapter, ring)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    dr.async_get(hass).async_update_device(device.id, name_by_user="My ring")
    issue_id = f"not_read_{entry.entry_id}"
    for hours, overdue in ((71, False), (2, True)):
        clock.forward(hours * HOUR)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=hours))
        await hass.async_block_till_done()
        assert (state(hass, "heart_rate") == "unavailable") is overdue
        assert (issue_registry.async_get_issue(DOMAIN, issue_id) is not None) is overdue
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue
    assert (issue.translation_placeholders or {})["name"] == "My ring"
    # When it was read is still of interest.
    assert state(hass, "last_read") not in ("unavailable", "unknown")
    await hear(hass, adapter, ring)
    assert state(hass, "heart_rate") == "72"
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


@pytest.mark.parametrize("repeats", [0, 3])
async def test_a_counter_that_started_again(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    repeats: int,
) -> None:
    """The ring was reset with the same key. What is shown stays."""
    ring.records = last_night(clock).records
    ring.repeats = repeats
    await set_up(ring)
    await hear(hass, adapter, ring)
    again = Diary(clock.time())
    again.clock(clock.time() + 10)
    again.beats(clock.time() + 30 * MINUTE, 90)
    ring.records = again.records
    clock.forward(HOUR)
    await hear(hass, adapter, ring)
    assert state(hass, "heart_rate") == "72"
    clock.forward(MINUTE)
    await hear(hass, adapter, ring)
    assert state(hass, "heart_rate") == "90"
    assert float(state(hass, "time_in_bed") or 0) == 8


async def test_a_counter_that_started_again_behind_the_old_records(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The battery was empty. The ring has nothing newer, as far as it says."""
    ring.records = last_night(clock).records
    await set_up(ring)
    await hear(hass, adapter, ring)
    again = Diary(clock.time())
    again.restart(clock.time())
    again.clock(clock.time() + 10)
    ring.records += again.records
    for hour in range(1, 27):
        again.beats(clock.time() + 30 * MINUTE, 90 + hour)
        ring.records.append(again.records[-1])
        clock.forward(HOUR)
        await hear(hass, adapter, ring)
        # After a day it is read again from the start.
        assert state(hass, "heart_rate") == ("72" if hour < 26 else "116")
    assert float(state(hass, "time_in_bed") or 0) == 8


async def test_a_ring_that_never_met_the_app(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """It does not know what time it is, but Home Assistant does."""
    diary = last_night(clock)
    diary.records.pop(0)
    diary.restart(clock.time() - 12 * HOUR)
    diary.beats(clock.time() - 5, 66)
    ring.records = diary.records
    await set_up(ring)
    await hear(hass, adapter, ring)
    assert state(hass, "heart_rate") == "66"
    assert float(state(hass, "time_in_bed") or 0) == 8


async def test_reading_at_once(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    await set_up(ring)
    with pytest.raises(HomeAssistantError) as err:
        await press(hass)
    assert err.value.translation_key == "ring_not_heard"
    await hear(hass, adapter, ring)
    # It is not due, and the ring is not on its charger.
    ring.on_charger = False
    await hear(hass, adapter, ring)
    await press(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert visits(ring) == 2
    # Heard, but not lately
    clock.forward(31)
    with pytest.raises(HomeAssistantError) as err:
        await press(hass)
    assert err.value.translation_key == "ring_not_heard"
    adapter.hear(ring)
    for error in (TimeoutError, BrokenPipeError, KeyError):
        with (
            patch.object(SimulatedClient, "connect", side_effect=error),
            pytest.raises(HomeAssistantError) as err,
        ):
            await press(hass)
        assert err.value.translation_key == "read_failed"
        assert err.value.translation_placeholders == {"scanner": "Bedroom proxy"}
        await hass.async_block_till_done(wait_background_tasks=True)
    ring.verdict = 1
    with pytest.raises(HomeAssistantError) as err:
        await press(hass)
    assert err.value.translation_key == "key_refused"


async def test_a_visit_that_ends_before_it_began(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
) -> None:
    entry = await set_up(ring)
    ring.on_charger = False
    await hear(hass, adapter, ring)
    pressed = hass.async_create_task(entry.runtime_data.async_read_now())
    await entry.runtime_data.async_stop()
    # The button does not wait for ever for an answer that will not come.
    async with asyncio.timeout(1):
        await pressed
    assert ring.received == []


async def test_updating_an_entity(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, set_up: SetUp
) -> None:
    """The ring is not asked for anything when somebody wants the state anew."""
    await set_up(ring)
    await hear(hass, adapter, ring)
    before = len(ring.received)
    assert await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": "sensor.oura_ring_battery"},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert state(hass, "battery") == "73"
    assert len(ring.received) == before


async def test_two_rings(
    hass: HomeAssistant, adapter: SimulatedAdapter, set_up: SetUp, clock: Clock
) -> None:
    """Of the same model, on the same charger, each with its own key."""
    first = SimulatedRing(last_night(clock).records)
    second = SimulatedRing(
        last_night(clock, rate=lambda _: 48).records,
        key=b"another-made-up!",
        ring=b"other!",
        address="5B:00:00:00:00:02",
        battery=40,
    )
    entries = [await set_up(first), await set_up(second)]
    for ring in (first, second):
        await hear(hass, adapter, ring)
        assert visits(ring) == 1
    assert [entry.runtime_data.data.battery for entry in entries] == [73, 40]
    shown = [
        hass.states.get(f"sensor.oura_ring_average_sleeping_heart_rate{number}")
        for number in ("", "_2")
    ]
    assert [found and found.state for found in shown] == ["60.0", "48.0"]


async def test_an_adapter_that_was_unplugged(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, clock: Clock
) -> None:
    with closing(
        SimulatedAdapter(
            hass, "02:00:00:00:00:02", "Kitchen proxy", monotonic=clock.monotonic
        )
    ) as other:
        entry = paired_entry(other, ring)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hear(hass, other, ring)
        assert visits(ring) == 1
    with pytest.raises(HomeAssistantError) as err:
        await press(hass)
    assert err.value.translation_key == "ring_not_heard"
    assert err.value.translation_placeholders == {"scanner": "its Bluetooth adapter"}


@pytest.mark.parametrize("trouble", [BleakError("late"), EOFError(), KeyError, never])
async def test_a_link_that_does_not_end(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    trouble: Any,
) -> None:
    """Trouble at the end does not take away what was read."""
    ring.records = last_night(clock).records
    await set_up(ring)
    with (
        patch.object(SimulatedClient, "disconnect", side_effect=trouble),
        patch("custom_components.oura_ble.link.DISCONNECT_LIMIT", 0.05),
    ):
        async with asyncio.timeout(5):
            await hear(hass, adapter, ring)
    assert state(hass, "battery") == "73"
    assert state(hass, "heart_rate") == "72"
    assert state(hass, "last_read") != "unknown"


async def test_the_debug_log(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """It says how a visit went, and nothing about the ring or its owner."""
    caplog.set_level("DEBUG", "custom_components.oura_ble")
    ring.records = last_night(clock).records
    ring.breaks_after = 300
    await set_up(ring)
    await hear(hass, adapter, ring)
    ring.breaks_after = None
    clock.forward(HOUR)
    await hear(hass, adapter, ring)
    clock.forward(HOUR)
    ring.verdict = 3
    await hear(hass, adapter, ring)
    log = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.oura_ble")
    ]
    asked = [line for line in log if line.startswith("Asked for")]
    assert asked[0].startswith("Asked for 64 records: 64 came, the ring says 64 and")
    connected = [
        "Connecting through BaseHaRemoteScanner at -50 dBm, asking to pair",
        "The ring accepted the key",
    ]
    assert [line for line in log if line not in asked and "Manually" not in line] == [
        *connected,
        "Visit 1 is over: the link ended. The next one is due in 1 min",
        *connected,
        "Visit 2 is over: all was read. The next one is due in 60 min",
        connected[0],
        "Visit 3 is over: the ring refused the key (3). The next one is due in 15 min",
    ]
    for private in (KEY.hex(), RING.hex(), ring.address):
        assert private not in "".join(log)
