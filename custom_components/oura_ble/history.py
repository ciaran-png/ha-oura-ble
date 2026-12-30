"""The measurements in Home Assistant's long-term statistics.

A ring is read hours after it measured, and nothing can be added to the history
of a sensor afterward. The statistics take a value for an hour that has passed.
"""

from datetime import datetime, time
from statistics import fmean

from homeassistant.components.recorder import DOMAIN as RECORDER_DOMAIN
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import DurationConverter, TemperatureConverter

from .analysis import HOUR, Digest
from .const import DOMAIN, UNITS

_CONVERTERS = {
    UnitOfTemperature.CELSIUS: TemperatureConverter.UNIT_CLASS,
    UnitOfTime.HOURS: DurationConverter.UNIT_CLASS,
}


@callback
def async_write(hass: HomeAssistant, ring: str, title: str, found: Digest) -> None:
    """Write what was measured under its hour or night.

    An hour or a night that is there already is replaced, so reading the same
    records again changes nothing. But none can be taken back, so what has only a
    guessed time has to wait.
    """
    if RECORDER_DOMAIN not in hass.config.components:
        return
    zone = dt_util.get_default_time_zone()
    for key, unit in UNITS.items():
        name = f"{title} {key.replace('_', ' ').replace('rem ', 'REM ')}"
        hours = [
            _row(hour, values) for hour, values in found.hours.get(key, {}).items()
        ]
        nights = [
            # At noon, a night belongs to the day of waking up in every time zone.
            _row(datetime.combine(day, time(12), zone).timestamp(), [night[key]])
            for day, night in found.nights.items()
            if key in night and day not in found.guessed
        ]
        _async_add(hass, f"{ring}_{key}", name, unit, hours)
        _async_add(hass, f"{ring}_night_{key}", f"{name} per night", unit, nights)


def _row(at: float, values: list[float]) -> StatisticData:
    return StatisticData(
        start=dt_util.utc_from_timestamp(at // HOUR * HOUR),
        mean=round(fmean(values), 2),
        min=min(values),
        max=max(values),
    )


@callback
def _async_add(
    hass: HomeAssistant, key: str, name: str, unit: str, rows: list[StatisticData]
) -> None:
    if rows:
        async_add_external_statistics(
            hass,
            StatisticMetaData(
                source=DOMAIN,
                statistic_id=f"{DOMAIN}:{key}",
                name=name,
                unit_of_measurement=unit,
                unit_class=_CONVERTERS.get(unit),
                mean_type=StatisticMeanType.ARITHMETIC,
                has_sum=False,
            ),
            rows,
        )
