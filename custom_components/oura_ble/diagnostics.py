"""Diagnostics: how the reading goes. Nothing of the ring, its key or its owner."""

from collections import Counter
import time
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import CONF_SOURCE, CONF_TAG
from .coordinator import OuraConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: OuraConfigEntry
) -> dict[str, Any]:
    """Return the state of the reading. Each field is chosen, none is dumped."""
    coordinator = entry.runtime_data
    memory = coordinator.data
    scanner = bluetooth.async_scanner_by_source(hass, entry.data[CONF_SOURCE])
    kinds = Counter(f"{kind:02x}" for _, kind, _ in memory.records)

    def hours_ago(timestamp: float | None) -> float | None:
        return round((time.time() - timestamp) / 3600, 1) if timestamp else None

    return {
        "firmware": memory.firmware,
        "announces_itself": entry.data[CONF_TAG] is not None,
        "adapter": type(scanner).__name__ if scanner else None,
        "on_charger": coordinator.on_charger,
        "paired": not memory.unpaired,
        "visits": coordinator.visits,
        "error": type(coordinator.error).__name__ if coordinator.error else None,
        "last_read_hours_ago": hours_ago(memory.last_read),
        "newest_measurement_hours_ago": hours_ago(memory.newest),
        "own_time_notes": len(memory.notes),
        "records": dict(sorted(kinds.items())),
        "sent": memory.sent,
    }
