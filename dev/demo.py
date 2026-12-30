#!/usr/bin/env python3
"""A throwaway Home Assistant with two rings that do not exist.

    python dev/demo.py 8765

It runs in a temporary folder, only answers on this computer, and is gone when
you press Ctrl-C. The first ring is set up and has two weeks of measurements,
all of them made up. The second one is waiting to be set up. No Bluetooth
adapter and no other device of this computer is used.

It needs what requirements_test.txt installs, and Home Assistant's frontend.
"""

import argparse
import asyncio
from datetime import timedelta
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
import random
import sys
import tempfile
import time
from unittest.mock import patch

from bluetooth_adapters import BluetoothAdapters

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from custom_components.oura_ble.const import DOMAIN
from homeassistant import bootstrap
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components import frontend, onboarding
from homeassistant.components.http.config import async_get_and_load_store
from homeassistant.components.onboarding.const import STEPS
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.runner import RuntimeConfig, create_event_loop
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from tests.invented import believable_days
from tests.simulated_ring import SimulatedAdapter, SimulatedRing

DAYS = 14
HERE = "127.0.0.1"
FIRST = {"tag": 0xA5, "address": "4A:00:00:00:00:01"}
SECOND = {
    "tag": 0x5A,
    "address": "4A:00:00:00:00:02",
    "ring": bytes.fromhex("0102030405d7"),
    "key": bytes(range(16, 32)),
}


class NoAdapters(BluetoothAdapters):
    """The Bluetooth of this computer is left alone."""

    adapters = {}
    default_adapter = ""


def time_zone() -> str:
    """Return the time zone of this computer, which the browser goes by."""
    return str(Path("/etc/localtime").resolve()).partition("zoneinfo/")[2] or "UTC"


def dashboard(ring: SimulatedRing) -> dict:
    """Return a dashboard with the last night, and what the statistics have."""
    ring_id = sha256(ring.ring).hexdigest()[:16]
    tiles = {
        "time_asleep": "Asleep",
        "awake": "Awake",
        "deep_sleep": "Deep sleep",
        "rem_sleep": "REM sleep",
        "average_sleeping_heart_rate": "Average pulse",
        "lowest_sleeping_heart_rate": "Lowest pulse",
        "heart_rate_variability": "Variability",
        "respiratory_rate": "Breathing",
        "blood_oxygen": "Blood oxygen",
        "skin_temperature": "Skin",
        "sleep_start": "Fell asleep",
        "sleep_end": "Woke up",
    }

    def graph(title: str, shown: dict[str, str], days: int, **more: str) -> dict:
        return {
            "type": "statistics-graph",
            "title": title,
            "entities": [
                {"entity": f"{DOMAIN}:{ring_id}_{key}", "name": name}
                for key, name in shown.items()
            ],
            "days_to_show": days,
            "stat_types": ["mean"],
            "grid_options": {"columns": "full"},
        } | more

    def section(title: str, *cards: dict) -> dict:
        return {
            "type": "grid",
            "cards": [{"type": "heading", "heading": title}, *cards],
        }

    return {
        "views": [
            {
                "title": "Oura Ring",
                "type": "sections",
                "max_columns": 3,
                "sections": [
                    section(
                        "Last night",
                        *(
                            {
                                "type": "tile",
                                "entity": f"sensor.oura_ring_{key}",
                                "name": name,
                            }
                            for key, name in tiles.items()
                        ),
                    ),
                    section(
                        "Night by night",
                        graph(
                            "Sleep",
                            {"night_time_asleep": "Asleep"},
                            DAYS,
                            period="day",
                            chart_type="bar",
                        ),
                        graph(
                            "Sleeping heart rate",
                            {
                                "night_average_sleeping_heart_rate": "Average",
                                "night_lowest_sleeping_heart_rate": "Lowest",
                            },
                            DAYS,
                            period="day",
                        ),
                    ),
                    section(
                        "Hour by hour",
                        graph("Heart rate", {"heart_rate": "Heart rate"}, 3),
                        graph("Skin temperature", {"skin_temperature": "Skin"}, 3),
                    ),
                ],
            }
        ]
    }


def write_config(folder: Path, port: int, ring: SimulatedRing) -> None:
    """Write what Home Assistant finds when it starts."""
    config = {
        "homeassistant": {
            "name": "Demo",
            "country": "US",
            "time_zone": time_zone(),
            "unit_system": "metric",
            "auth_providers": [
                {
                    "type": "trusted_networks",
                    "trusted_networks": [HERE],
                    "allow_bypass_login": True,
                }
            ],
        },
        "http": {"server_host": HERE, "server_port": port},
        "history": {},
        "lovelace": {
            "dashboards": {
                "oura-ring": {
                    "mode": "yaml",
                    "title": "Oura Ring",
                    "icon": "mdi:ring",
                    "filename": "dashboard.yaml",
                }
            }
        },
    }
    # JSON is YAML too.
    (folder / "configuration.yaml").write_text(json.dumps(config))
    (folder / "dashboard.yaml").write_text(json.dumps(dashboard(ring)))
    (folder / ".storage").mkdir()
    (folder / ".storage" / onboarding.DOMAIN).write_text(
        json.dumps(
            {
                "version": onboarding.STORAGE_VERSION,
                "key": onboarding.DOMAIN,
                "data": {"done": STEPS},
            }
        )
    )


async def set_up(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    """Set up a ring the way its owner does: key, charger, ring."""
    answers = {
        "key": {"auth_key": ring.key.hex()},
        "place_ring": {},
        "pick_ring": {"address": ring.address},
    }
    flow = hass.config_entries.flow
    step = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    while step["type"] is not FlowResultType.CREATE_ENTRY:
        adapter.hear(ring)
        await asyncio.sleep(0.1)
        asked = step["type"] is FlowResultType.FORM
        answer = answers.pop(step["step_id"]) if asked else None
        step = await flow.async_configure(step["flow_id"], answer)


async def run(folder: Path, port: int) -> int:
    """Run Home Assistant until somebody stops it."""
    zone = dt_util.get_time_zone(time_zone()) or dt_util.UTC
    now = time.time()
    first = SimulatedRing(believable_days(now, DAYS, zone).records, **FIRST)
    second = SimulatedRing(believable_days(now, 2, zone, seed=8).records, **SECOND)
    write_config(folder, port, first)

    async def begin(hass: HomeAssistant) -> None:
        await async_setup_component(hass, "bluetooth", {})
        adapter = SimulatedAdapter(hass)

        @callback
        def hear(_now: object) -> None:
            for ring in (first, second):
                adapter.hear(ring, random.randint(-62, -52))

        await set_up(hass, adapter, first)
        async_track_time_interval(
            hass, hear, timedelta(seconds=1), cancel_on_shutdown=True
        )
        # Two notes that are about the demo and not about the ring
        ir.async_delete_issue(hass, "http", "deprecated_yaml")
        ir.async_delete_issue(hass, "homeassistant", "deprecated_method")
        print(f"\nOpen http://{HERE}:{port}/oura-ring")
        print(f"The key of the second ring is {second.key.hex()}")
        print("Press Ctrl-C to end it.\n", flush=True)

    hass = await bootstrap.async_setup_hass(
        RuntimeConfig(config_dir=str(folder), skip_pip=True)
    )
    if hass is None or hass.config.recovery_mode:
        return 1
    # Home Assistant takes a new port for a trial, and leaves it after a while.
    await (await async_get_and_load_store(hass)).async_promote_pending()
    await hass.auth.async_create_user("Demo", group_ids=[GROUP_ID_ADMIN])
    async_at_started(hass, begin)
    return await hass.async_run()


def main() -> int:
    """Start the demo."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("port", type=int, help="port on this computer, such as 8765")
    port = parser.parse_args().port
    if not find_spec("hass_frontend"):
        manifest = Path(frontend.__file__).with_name("manifest.json")
        needed = json.loads(manifest.read_text())["requirements"][0]
        print(f'Install the frontend first: pip install "{needed}"', file=sys.stderr)
        return 1
    with (
        tempfile.TemporaryDirectory(prefix="oura-demo-") as folder,
        patch.object(bootstrap, "DEFAULT_INTEGRATIONS", {"brands", "frontend"}),
        patch("homeassistant.components.bluetooth.get_adapters", NoAdapters),
        patch("homeassistant.components.usb.scan_serial_ports", list),
        # The rings are heard every second, so there is no need to search longer.
        patch("custom_components.oura_ble.config_flow.SEARCH", 2),
    ):
        return asyncio.run(run(Path(folder), port), loop_factory=create_event_loop)


if __name__ == "__main__":
    sys.exit(main())
