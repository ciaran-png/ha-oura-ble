"""Fixtures for the tests of Oura Ring BLE."""

from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import closing
from unittest.mock import patch

import pytest

# Imported before the ``hass`` fixture runs. With the helper package for the
# oldest supported release, Home Assistant's loader puts that package's own
# ``testing_config`` first on ``sys.path`` and imports ``custom_components``:
# unless ours is already in ``sys.modules``, the package's empty one wins and
# the integration is "not found".
import custom_components  # noqa: F401
from custom_components.oura_ble.const import DOMAIN
from homeassistant.core import HomeAssistant

from .helpers import Clock, MockConfigEntry, paired_entry
from .simulated_ring import SimulatedAdapter, SimulatedRing

# The logger Home Assistant reports an integration's use of its API with.
USAGE_REPORT_LOGGER = "homeassistant.helpers.frame"


@pytest.fixture(autouse=True)
def fail_on_usage_report(caplog: pytest.LogCaptureFixture) -> Generator[None]:
    """Fail a test in which Home Assistant reports how the integration uses it.

    Home Assistant logs such a report when an integration uses something that
    is deprecated, some releases before that stops working.
    """
    yield
    reports = [
        record.getMessage()
        for when in ("setup", "call")
        for record in caplog.get_records(when)
        if record.name == USAGE_REPORT_LOGGER and DOMAIN in record.getMessage()
    ]
    assert not reports


@pytest.fixture(autouse=True)
def impatient() -> Generator[None]:
    """Wait a moment for an answer, not seconds."""
    with (
        patch("custom_components.oura_ble.session.REPLY", 0.2),
        patch("custom_components.oura_ble.session.QUIET", 0.02),
    ):
        yield


@pytest.fixture
def clock() -> Generator[Clock]:
    """Let the test decide how much time passes."""
    clock = Clock()
    with (
        patch("custom_components.oura_ble.coordinator.time", clock),
        patch("custom_components.oura_ble.config_flow.time", clock),
        patch("custom_components.oura_ble.diagnostics.time", clock),
        patch("custom_components.oura_ble.config_flow.SEARCH", 0.01),
    ):
        yield clock


@pytest.fixture
async def adapter(
    hass: HomeAssistant,
    # In this order: Bluetooth learns what to look for when it starts.
    enable_custom_integrations: None,
    enable_bluetooth: None,
    clock: Clock,
) -> AsyncGenerator[SimulatedAdapter]:
    """Return a Bluetooth proxy that hears what the test wants it to hear."""
    adapter = SimulatedAdapter(hass, monotonic=clock.monotonic)
    yield adapter
    adapter.close()


@pytest.fixture
async def built_in(
    hass: HomeAssistant, adapter: SimulatedAdapter, clock: Clock
) -> AsyncGenerator[SimulatedAdapter]:
    """Return a Bluetooth adapter of the machine itself, next to the proxy."""
    with (
        closing(
            SimulatedAdapter(
                hass,
                "00:00:00:00:00:05",
                "hci1",
                built_in=True,
                monotonic=clock.monotonic,
            )
        ) as built_in,
        patch(
            "custom_components.oura_ble.link.get_platform_client_backend_type",
            return_value=(built_in.client, None),
        ),
        patch("custom_components.oura_ble.link.get_device_by_adapter", built_in.ask),
    ):
        yield built_in


@pytest.fixture
def ring() -> SimulatedRing:
    """Return a ring on its charger."""
    return SimulatedRing()


@pytest.fixture
def set_up(
    hass: HomeAssistant, adapter: SimulatedAdapter
) -> Callable[[SimulatedRing], Awaitable[MockConfigEntry]]:
    """Return a way to set up a ring that is paired with the adapter."""

    async def set_up(ring: SimulatedRing) -> MockConfigEntry:
        entry = paired_entry(adapter, ring)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return set_up
