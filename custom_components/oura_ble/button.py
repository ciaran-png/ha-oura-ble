"""Reading the ring at once."""

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import OuraConfigEntry
from .entity import OuraEntity

PARALLEL_UPDATES = 0

READ_NOW = ButtonEntityDescription(
    key="read_now",
    translation_key="read_now",
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OuraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the button."""
    async_add_entities([ReadNowButton(entry.runtime_data, READ_NOW)])


class ReadNowButton(OuraEntity, ButtonEntity):
    """Reads the ring without waiting for the next time."""

    async def async_press(self) -> None:
        """Start reading. Fails if the ring cannot be read."""
        await self.coordinator.async_read_now()
