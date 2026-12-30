"""What the entities of a ring have in common."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import OuraCoordinator


class OuraEntity(CoordinatorEntity[OuraCoordinator]):
    """An entity of a ring."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: OuraCoordinator, description: EntityDescription
    ) -> None:
        """Belong to the device of the ring."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_{description.key}"
        self._attr_device_info = DeviceInfo(identifiers={coordinator.identifier})
