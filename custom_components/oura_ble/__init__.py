"""Oura Ring in Home Assistant over local Bluetooth."""

from bleak_retry_connector import close_stale_connections_by_address

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import CONF_ADDRESSES, PLATFORMS
from .coordinator import OuraConfigEntry, OuraCoordinator, storage


async def async_setup_entry(hass: HomeAssistant, entry: OuraConfigEntry) -> bool:
    """Set up a ring. It is read when it is heard, so this never waits for it."""
    entry.runtime_data = coordinator = OuraCoordinator(hass, entry)
    await coordinator.async_load()
    for address in coordinator.addresses:
        # A link left open by a crash would keep the ring from everybody.
        await close_stale_connections_by_address(address)
    coordinator.async_register()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_listen()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OuraConfigEntry) -> bool:
    """End what is going on with the ring."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: OuraConfigEntry) -> None:
    """Forget the ring, and let it be found again."""
    await storage(hass, entry).async_remove()
    for address in entry.data[CONF_ADDRESSES]:
        bluetooth.async_rediscover_address(hass, address)
