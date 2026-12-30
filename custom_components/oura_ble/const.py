"""Names and units shared by the parts of the integration."""

from homeassistant.const import PERCENTAGE, Platform, UnitOfTemperature, UnitOfTime

DOMAIN = "oura_ble"
NAME = "Oura Ring"
PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR]

CONF_KEY = "auth_key"
# The adapter or proxy that is paired with the ring
CONF_SOURCE = "source"
# The addresses under which it may report the ring
CONF_ADDRESSES = "addresses"
# The six bytes in the ring's own answer that tell it from every other ring
CONF_RING = "ring"
CONF_TAG = "ring_tag"

BPM = "bpm"
BREATHS_PER_MINUTE = "breaths/min"

# What is measured, by the hour and by the night
UNITS = {
    "heart_rate": BPM,
    "heart_rate_variability": UnitOfTime.MILLISECONDS,
    "skin_temperature": UnitOfTemperature.CELSIUS,
    "blood_oxygen": PERCENTAGE,
    "respiratory_rate": BREATHS_PER_MINUTE,
    "average_sleeping_heart_rate": BPM,
    "lowest_sleeping_heart_rate": BPM,
    "time_in_bed": UnitOfTime.HOURS,
    "time_asleep": UnitOfTime.HOURS,
    "deep_sleep": UnitOfTime.HOURS,
    "light_sleep": UnitOfTime.HOURS,
    "rem_sleep": UnitOfTime.HOURS,
    "awake_in_bed": UnitOfTime.HOURS,
}

# dBm. A weaker signal is not worth a try.
WEAKEST = -85

PROJECT_URL = "https://github.com/ciaran-png/ha-oura-ble"
KEY_URL = f"{PROJECT_URL}/blob/main/docs/key.md"
BLUETOOTH_URL = f"{PROJECT_URL}/blob/main/docs/bluetooth.md"
