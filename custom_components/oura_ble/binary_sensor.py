"""Whether the ring is on its charger."""

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import OuraConfigEntry
from .entity import OuraEntity

PARALLEL_UPDATES = 0

ON_CHARGER = BinarySensorEntityDescription(
    key="on_charger",
    translation_key="on_charger",
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OuraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensor."""
    async_add_entities([OnChargerSensor(entry.runtime_data, ON_CHARGER)])


class OnChargerSensor(OuraEntity, BinarySensorEntity):
    """What the ring says when it is heard. Unknown when it is silent."""

    @property
    def is_on(self) -> bool | None:
        """Return whether the ring is on its charger."""
        return self.coordinator.on_charger
