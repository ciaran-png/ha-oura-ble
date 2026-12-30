"""What the diagnostics say, and above all what they do not say."""

from collections.abc import Awaitable, Callable
import json
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .helpers import (
    ClientSessionGenerator,
    Clock,
    MockConfigEntry,
    get_diagnostics_for_config_entry,
)
from .invented import HOUR, believable_days
from .simulated_ring import SimulatedAdapter, SimulatedClient, SimulatedRing

type SetUp = Callable[[SimulatedRing], Awaitable[MockConfigEntry]]


async def test_diagnostics(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    hass_client: ClientSessionGenerator,
) -> None:
    ring.records = believable_days(clock.time(), 2, dt_util.UTC).records
    entry = await set_up(ring)
    adapter.hear(ring)
    await hass.async_block_till_done(wait_background_tasks=True)
    clock.forward(HOUR)
    with patch.object(SimulatedClient, "connect", side_effect=TimeoutError):
        adapter.hear(ring)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert await async_setup_component(hass, "diagnostics", {})
    found = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert isinstance(found, dict)
    records = found.pop("records")
    assert {"42", "4e", "5d", "6a", "6f", "75", "76", "80"} == set(records)
    assert all(isinstance(number, int) for number in records.values())
    assert 0 < found.pop("newest_measurement_hours_ago") < 30
    assert found == {
        "adapter": "BaseHaRemoteScanner",
        "announces_itself": True,
        "error": "LinkError",
        "firmware": "9.8.7",
        "last_read_hours_ago": 1.0,
        "on_charger": True,
        "own_time_notes": 1,
        "paired": True,
        "sent": entry.runtime_data.data.sent,
        "visits": 2,
    }

    text = json.dumps(found).lower()
    shown = entry.runtime_data.data
    assert shown.night
    for private in (
        ring.key.hex(),
        ring.ring.hex(),
        ring.address.lower(),
        adapter.source.lower(),
        "bedroom",
        str(entry.unique_id),
        entry.entry_id.lower(),
        entry.title.lower(),
        str(shown.night[1]["sleep_end"]),
        str(shown.position),
        shown.night[0],
    ):
        assert private not in text


async def test_before_the_first_visit(
    hass: HomeAssistant,
    ring: SimulatedRing,
    set_up: SetUp,
    hass_client: ClientSessionGenerator,
) -> None:
    entry = await set_up(ring)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "source": "02:00:00:00:00:09"}
    )
    assert await async_setup_component(hass, "diagnostics", {})
    found = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert isinstance(found, dict)
    assert (found["adapter"], found["last_read_hours_ago"]) == (None, None)
