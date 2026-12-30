"""The Home Assistant test helpers, from whichever package provides them.

Since 2026.11 Home Assistant publishes its test helpers as pytest-homeassistant.
For older releases pytest-homeassistant-custom-component provides the same
helpers under the same names. The test modules import them from here, so this
is the only place that knows about the two packages.
"""

from datetime import UTC, datetime
from hashlib import sha256
from importlib.util import find_spec
import time

from custom_components.oura_ble.const import DOMAIN
from custom_components.oura_ble.protocol import own_address

from .simulated_ring import SimulatedAdapter, SimulatedRing

if find_spec("pytest_homeassistant") is not None:
    from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
    from pytest_homeassistant.components.diagnostics import (
        get_diagnostics_for_config_entry,
    )
    from pytest_homeassistant.components.recorder.common import (
        async_wait_recording_done,
    )
    from pytest_homeassistant.typing import ClientSessionGenerator
else:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed,
    )
    from pytest_homeassistant_custom_component.components.diagnostics import (
        get_diagnostics_for_config_entry,
    )
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )
    from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

__all__ = [
    "ClientSessionGenerator",
    "Clock",
    "MockConfigEntry",
    "async_fire_time_changed",
    "async_wait_recording_done",
    "get_diagnostics_for_config_entry",
    "paired_entry",
]


class Clock:
    """The time as the integration sees it. It stands still until a test moves it."""

    def __init__(self) -> None:
        """Start on a Wednesday morning in California.

        With whole seconds, sums are exact. And no test depends on the second at
        which it happens to begin.
        """
        self._time = datetime(2026, 5, 13, 16, 41, 30, tzinfo=UTC).timestamp()
        self._monotonic = float(int(time.monotonic()))

    def time(self) -> float:
        """Return the seconds since 1970."""
        return self._time

    def monotonic(self) -> float:
        """Return the seconds that waiting times are counted in."""
        return self._monotonic

    def forward(self, seconds: float) -> None:
        """Let time pass."""
        self._time += seconds
        self._monotonic += seconds


def paired_entry(
    adapter: SimulatedAdapter, ring: SimulatedRing, **data: object
) -> MockConfigEntry:
    """Return what the config flow saves about a ring, after pairing with it."""
    ring.paired[adapter.source] = ring.address
    return MockConfigEntry(
        domain=DOMAIN,
        title="Oura Ring",
        unique_id=sha256(ring.ring).hexdigest()[:16],
        data={
            "auth_key": ring.key.hex(),
            "source": adapter.source,
            "addresses": sorted({ring.address, own_address(ring.ring)}),
            "ring": ring.ring.hex(),
            "ring_tag": ring.tag,
        }
        | data,
    )
