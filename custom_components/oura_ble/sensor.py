"""What the ring measured, as of the last time it was read.

These values are hours old when they arrive. None of them but the battery has a
state class: Home Assistant would take an old value for one of right now and
write it into the statistics of the wrong hours. The right hours are filled in
by history.py.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import UNITS
from .coordinator import OuraConfigEntry
from .entity import OuraEntity
from .memory import Memory

PARALLEL_UPDATES = 0

type Value = float | datetime | None


@dataclass(frozen=True, kw_only=True)
class OuraSensorDescription(SensorEntityDescription):
    """A sensor and where its value comes from."""

    value: Callable[[Memory], Value]
    attributes: Callable[[Memory], dict[str, Any] | None] = lambda _: None
    # What says when the ring was read stays when the ring is not read any more.
    always_available: bool = False
    # Not every ring sends it, so it only appears once this one has.
    optional: bool = False


def _time(timestamp: float | None) -> datetime | None:
    return dt_util.utc_from_timestamp(timestamp) if timestamp else None


def _night(
    key: str,
    device_class: SensorDeviceClass | None = None,
    precision: int = 0,
    *,
    optional: bool = False,
) -> OuraSensorDescription:
    """Describe a figure of the last night."""
    timestamp = device_class is SensorDeviceClass.TIMESTAMP

    def value(memory: Memory) -> Value:
        found = memory.night[1].get(key) if memory.night else None
        return _time(found) if timestamp else found

    return OuraSensorDescription(
        key=key,
        translation_key=key,
        device_class=device_class,
        native_unit_of_measurement=UNITS.get(key),
        suggested_display_precision=None if timestamp else precision,
        value=value,
        attributes=lambda memory: {"night": memory.night[0]} if memory.night else None,
        optional=optional,
    )


SENSORS = (
    OuraSensorDescription(
        key="heart_rate",
        translation_key="heart_rate",
        native_unit_of_measurement=UNITS["heart_rate"],
        suggested_display_precision=0,
        value=lambda memory: memory.heart_rate[1] if memory.heart_rate else None,
        attributes=lambda memory: (
            {"measured_at": _time(memory.heart_rate[0])} if memory.heart_rate else None
        ),
    ),
    _night("sleep_start", SensorDeviceClass.TIMESTAMP),
    _night("sleep_end", SensorDeviceClass.TIMESTAMP),
    _night("time_in_bed", SensorDeviceClass.DURATION, 1),
    _night("average_sleeping_heart_rate"),
    _night("lowest_sleeping_heart_rate"),
    _night("heart_rate_variability"),
    _night("skin_temperature", SensorDeviceClass.TEMPERATURE, 1),
    _night("blood_oxygen", optional=True),
    _night("respiratory_rate", None, 1, optional=True),
    _night("time_asleep", SensorDeviceClass.DURATION, 1, optional=True),
    _night("deep_sleep", SensorDeviceClass.DURATION, 1, optional=True),
    _night("light_sleep", SensorDeviceClass.DURATION, 1, optional=True),
    _night("rem_sleep", SensorDeviceClass.DURATION, 1, optional=True),
    _night("awake_in_bed", SensorDeviceClass.DURATION, 1, optional=True),
    OuraSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda memory: memory.battery,
    ),
    OuraSensorDescription(
        key="last_read",
        translation_key="last_read",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda memory: _time(memory.last_read),
        always_available=True,
    ),
    OuraSensorDescription(
        key="newest_measurement",
        translation_key="newest_measurement",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda memory: _time(memory.newest),
        always_available=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OuraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors, and others when the ring sends what they show."""
    coordinator = entry.runtime_data
    added: set[str] = set()

    @callback
    def async_add() -> None:
        new = [
            description
            for description in SENSORS
            if description.key not in added
            and (not description.optional or description.key in coordinator.data.sent)
        ]
        added.update(description.key for description in new)
        async_add_entities(OuraSensor(coordinator, description) for description in new)

    async_add()
    entry.async_on_unload(coordinator.async_add_listener(async_add))


class OuraSensor(OuraEntity, SensorEntity):
    """The latest value of its kind."""

    entity_description: OuraSensorDescription

    @property
    def available(self) -> bool:
        """Return whether the ring was read in the last days."""
        return self.entity_description.always_available or not self.coordinator.overdue

    @property
    def native_value(self) -> Value:
        """Return the value."""
        return self.entity_description.value(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Say when it was measured."""
        return self.entity_description.attributes(self.coordinator.data)
