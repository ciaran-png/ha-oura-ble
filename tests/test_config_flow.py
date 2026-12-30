"""Setting up a ring, by its card or by hand, and setting it up again."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import closing
from typing import Any
from unittest.mock import patch

import probatio as pb
import pytest

from custom_components.oura_ble import protocol
from custom_components.oura_ble.const import DOMAIN
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.api import _get_manager
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant

from .helpers import Clock, MockConfigEntry
from .invented import HOUR, MINUTE, Diary
from .simulated_ring import KEY, SimulatedAdapter, SimulatedClient, SimulatedRing

type SetUp = Callable[[SimulatedRing], Awaitable[MockConfigEntry]]
type Result = dict[str, Any]

OTHER_KEY = b"another-made-up!"
# The address that belongs to the ring, whatever others hear it under
OWN = "C6:05:04:03:02:01"


def cards(hass: HomeAssistant) -> list[tuple[str, str]]:
    """Return which rings are offered, and under which address."""
    return [
        (flow["context"]["unique_id"], flow["context"]["discovery_key"].key)
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if "discovery_key" in flow["context"]
    ]


async def settle(hass: HomeAssistant) -> None:
    """Let discovery do its work."""
    await hass.async_block_till_done(wait_background_tasks=True)


async def answer(hass: HomeAssistant, flow: Result, **answers: Any) -> Result:
    """Fill in a form. If something is going on after that, wait for its end."""
    configure = hass.config_entries.flow.async_configure
    result: Any = await configure(flow["flow_id"], answers)
    while result["type"] == "progress":
        await hass.async_block_till_done()
        # As the browser does when it hears that there is news.
        result = await configure(flow["flow_id"])
    return result


async def by_hand(hass: HomeAssistant) -> Result:
    """Press Add device."""
    result: Any = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return result


async def to_the_rings(
    hass: HomeAssistant, flow: Result, key: bytes | None = KEY
) -> Result:
    """Enter the key, and put the ring on its charger."""
    flow = await answer(hass, flow, **({"auth_key": key.hex()} if key else {}))
    assert (flow["step_id"], flow["errors"]) == ("place_ring", {})
    return await answer(hass, flow)


async def pick(hass: HomeAssistant, flow: Result, ring: SimulatedRing) -> Result:
    """Choose a ring from the list."""
    assert flow["step_id"] == "pick_ring"
    return await answer(hass, flow, address=ring.address)


def offered(flow: Result) -> list[str]:
    """Return the lines of the list of rings."""
    (selector,) = flow["data_schema"].schema.values()
    return [option["label"] for option in selector.config["options"]]


async def test_from_the_card(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    """One key, one confirmation, one choice."""
    adapter.hear(ring)
    await settle(hass)
    (flow,) = hass.config_entries.flow.async_progress()
    form: Any = await hass.config_entries.flow.async_configure(flow["flow_id"])
    assert form["step_id"] == "key"
    assert set(form["description_placeholders"]) >= {"key_url", "name"}
    # Nothing is sent before the owner has agreed.
    form = await to_the_rings(hass, form)
    assert offered(form) == ["On its charger, -50 dBm, heard by Bedroom proxy"]
    assert not ring.received
    assert not ring.paired
    done = await pick(hass, form, ring)
    assert done["type"] == "create_entry"
    assert done["title"] == "Oura Ring"
    entry = done["result"]
    assert entry.unique_id == "56fe45e153d40e93"
    assert dict(entry.data) == {
        "auth_key": KEY.hex(),
        "source": adapter.source,
        "addresses": ["4A:00:00:00:00:01", OWN],
        "ring": "0102030405c6",
        "ring_tag": 0xA5,
    }
    assert not entry.options
    # Its firmware, a challenge, the proof. It is read later.
    assert ring.received[:2] == [protocol.FIRMWARE, protocol.CHALLENGE]
    assert [frame[:3].hex() for frame in ring.received[2:3]] == ["2f112d"]
    assert len(ring.received) == 3
    assert list(ring.paired) == [adapter.source]
    assert ring.client is None
    await settle(hass)
    adapter.hear(ring)
    await settle(hass)
    assert entry.runtime_data.data.last_read


async def test_by_hand(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    """The ring can be put on its charger after the dialog was opened."""
    flow = await by_hand(hass)
    form = await to_the_rings(hass, flow)
    assert (form["step_id"], form["errors"]) == ("place_ring", {"base": "not_heard"})
    adapter.hear(ring)
    form = await answer(hass, form)
    done = await pick(hass, form, ring)
    assert done["type"] == "create_entry"
    await settle(hass)
    # Its card is gone.
    assert not hass.config_entries.flow.async_progress()


async def test_with_an_adapter_of_the_machine(
    hass: HomeAssistant, built_in: SimulatedAdapter, ring: SimulatedRing, clock: Clock
) -> None:
    """It hears the ring under another address than the one on its list."""
    built_in.hear(ring)
    form = await to_the_rings(hass, await by_hand(hass))
    assert offered(form) == ["On its charger, -50 dBm, heard by hci1"]
    entry = (await pick(hass, form, ring))["result"]
    assert entry.data["addresses"] == ["4A:00:00:00:00:01", OWN]
    await settle(hass)
    built_in.hear(ring)
    await settle(hass)
    assert entry.runtime_data.visits == 1

    ring.paired[built_in.source] = OWN
    listed = bluetooth.async_scanner_devices_by_address
    with patch.object(
        bluetooth,
        "async_scanner_devices_by_address",
        lambda hass, address: [] if address == OWN else listed(hass, address),
    ):
        clock.forward(HOUR)
        built_in.hear(ring)
        await settle(hass)
        assert entry.runtime_data.visits == 2
        assert entry.runtime_data.error is None
        flow: Any = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
        )
        done = await pick(hass, await to_the_rings(hass, flow, None), ring)
    assert (done["type"], done["reason"]) == ("abort", "reconfigure_successful")


@pytest.mark.parametrize("scanners", [0, 1])
async def test_without_bluetooth(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    enable_bluetooth: None,
    scanners: int,
) -> None:
    """A proxy that only listens cannot help."""
    with patch(
        "custom_components.oura_ble.config_flow.bluetooth.async_scanner_count",
        side_effect=lambda _hass, connectable: 0 if connectable else scanners,
    ):
        flow = await by_hand(hass)
    assert (flow["type"], flow["reason"]) == ("abort", "no_bluetooth")


@pytest.mark.parametrize(
    "key",
    [
        "",
        "0011",
        KEY.hex() + "00",
        KEY.hex()[:-1],
        "g" * 32,
        "the key of my ring, I think",
    ],
)
async def test_what_is_not_a_key(
    hass: HomeAssistant, adapter: SimulatedAdapter, key: str
) -> None:
    flow = await by_hand(hass)
    form = await answer(hass, flow, auth_key=key)
    assert (form["step_id"], form["errors"]) == ("key", {"auth_key": "invalid_key"})
    form = await answer(hass, form, auth_key=KEY.hex())
    assert form["step_id"] == "place_ring"


@pytest.mark.parametrize(
    "key",
    [
        KEY.hex().upper(),
        f" {KEY.hex()}\n",
        " ".join(KEY.hex()[i : i + 4] for i in range(0, 32, 4)),
    ],
)
async def test_other_ways_to_write_a_key(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, key: str
) -> None:
    adapter.hear(ring)
    form = await answer(hass, await by_hand(hass), auth_key=key)
    done = await pick(hass, await answer(hass, form), ring)
    assert done["result"].data["auth_key"] == KEY.hex()


@pytest.mark.parametrize(
    ("verdict", "error"),
    [
        (1, "wrong_key"),
        (2, "ring_reset"),
        (3, "other_device"),
        # Nobody has seen another one, but it is a refusal all the same.
        (9, "wrong_key"),
    ],
)
async def test_a_refused_key(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    verdict: int,
    error: str,
) -> None:
    """The dialog stays open and says why. The next key may be right."""
    adapter.hear(ring)
    ring.verdict = verdict
    form = await pick(hass, await to_the_rings(hass, await by_hand(hass)), ring)
    assert (form["step_id"], form["errors"]) == ("key", {"auth_key": error})
    assert not hass.config_entries.async_entries(DOMAIN)
    ring.verdict = None
    adapter.hear(ring)
    done = await pick(hass, await to_the_rings(hass, form), ring)
    assert done["type"] == "create_entry"


async def test_a_wrong_key(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    adapter.hear(ring)
    form = await to_the_rings(hass, await by_hand(hass), OTHER_KEY)
    form = await pick(hass, form, ring)
    assert (form["step_id"], form["errors"]) == ("key", {"auth_key": "wrong_key"})


async def test_a_ring_that_refuses_to_pair(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    caplog: pytest.LogCaptureFixture,
) -> None:
    adapter.hear(ring)
    ring.refuses_to_pair = True
    form = await pick(hass, await to_the_rings(hass, await by_hand(hass)), ring)
    assert (form["step_id"], form["errors"]) == ("place_ring", {"base": "not_paired"})
    assert form["description_placeholders"]["scanner"] == "Bedroom proxy"
    assert not ring.received
    assert "error: 85" in caplog.text
    # The key does not have to be entered again.
    ring.refuses_to_pair = False
    done = await pick(hass, await answer(hass, form), ring)
    assert done["type"] == "create_entry"


async def test_a_ring_that_cannot_be_reached(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    adapter.hear(ring)
    with patch.object(SimulatedClient, "connect", side_effect=TimeoutError):
        form = await pick(hass, await to_the_rings(hass, await by_hand(hass)), ring)
    assert (form["step_id"], form["errors"]) == ("place_ring", {"base": "not_reached"})
    ring.hangs = True
    form = await pick(hass, await answer(hass, form), ring)
    assert (form["step_id"], form["errors"]) == ("place_ring", {"base": "not_reached"})
    assert ring.client is None


@pytest.mark.parametrize("error", [BrokenPipeError, EOFError, AttributeError, KeyError])
async def test_an_error_of_another_kind(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
) -> None:
    """The Bluetooth service of the system has ended, or worse. The dialog goes on."""
    adapter.hear(ring)
    with patch.object(SimulatedClient, "connect", side_effect=error):
        form = await pick(hass, await to_the_rings(hass, await by_hand(hass)), ring)
    assert (form["step_id"], form["errors"]) == ("place_ring", {"base": "not_reached"})
    assert error.__name__ in caplog.text
    done = await pick(hass, await answer(hass, form), ring)
    assert done["type"] == "create_entry"


async def test_a_ring_that_is_gone_when_it_is_picked(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, clock: Clock
) -> None:
    adapter.hear(ring)
    form = await to_the_rings(hass, await by_hand(hass))
    clock.forward(2 * MINUTE)
    form = await pick(hass, form, ring)
    assert (form["step_id"], form["errors"]) == ("place_ring", {"base": "not_heard"})
    assert not ring.received


async def test_several_rings(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, clock: Clock
) -> None:
    """The owner chooses, and only that one is asked."""
    stranger = SimulatedRing(
        ring=b"other!", tag=0x5A, address="5B:00:00:00:00:02", on_charger=False
    )
    silent = SimulatedRing(ring=b"third!", tag=None, address="6C:00:00:00:00:03")
    left = SimulatedRing(ring=b"fourth", address="7D:00:00:00:00:04")
    adapter.hear(left)
    clock.forward(MINUTE)
    adapter.hear(ring, rssi=-70)
    adapter.hear(stranger, rssi=-40)
    adapter.hear(silent, rssi=-90)
    adapter.hear_device("01:00:00:00:00:05", bytes.fromhex("04a00b00"), ())
    with closing(
        SimulatedAdapter(
            hass, "02:00:00:00:00:02", "Kitchen proxy", monotonic=clock.monotonic
        )
    ) as other:
        other.hear(ring, rssi=-60)
        form = await to_the_rings(hass, await by_hand(hass))
        assert offered(form) == [
            "-40 dBm, heard by Bedroom proxy",
            "On its charger, -60 dBm, heard by Kitchen proxy",
            "-90 dBm, heard by Bedroom proxy",
        ]
        # Nothing is chosen for the owner.
        (marker,) = form["data_schema"].schema
        assert marker.default is pb.UNDEFINED
        done = await pick(hass, form, ring)
        assert done["type"] == "create_entry"
        assert list(ring.paired) == [other.source]
        assert not (stranger.received or silent.received or left.received)
        assert not (stranger.paired or silent.paired or left.paired)


async def test_the_card_tells_which_ring_it_is(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    """There may be several, and the ring next door is not the owner's."""
    adapter.hear(ring, rssi=-48)
    adapter.hear(SimulatedRing(tag=0x5A, address="5B:00:00:00:00:02"), rssi=-83)
    await settle(hass)
    assert {
        flow["context"]["title_placeholders"]["name"]
        for flow in hass.config_entries.flow.async_progress()
    } == {
        "Oura Ring, -48 dBm, heard by Bedroom proxy",
        "Oura Ring, -83 dBm, heard by Bedroom proxy",
    }


async def test_the_card_follows_the_ring(
    hass: HomeAssistant, adapter: SimulatedAdapter
) -> None:
    """There is one card, however often the ring changes its address."""
    for tag, unique_id in ((0xA5, "ring_a5"), (None, "ring")):
        addresses = [f"4A:00:00:00:{tag or 0:02X}:{n:02X}" for n in range(3)]
        for address in addresses:
            adapter.hear(SimulatedRing(tag=tag, address=address))
            await settle(hass)
            assert cards(hass) == [(unique_id, address)]
            for old in addresses:
                if old != address:
                    _get_manager(hass)._address_disappeared(old)
            await settle(hass)
            assert cards(hass) == [(unique_id, address)]
        _get_manager(hass)._address_disappeared(address)
        await settle(hass)
        assert not cards(hass)


async def test_an_open_dialog_stays(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    """Even if the ring changes its address meanwhile."""
    adapter.hear(ring)
    await settle(hass)
    (flow,) = hass.config_entries.flow.async_progress()
    form = await answer(hass, flow, auth_key="no")
    ring.address = "4A:00:00:00:00:02"
    adapter.hear(ring)
    await settle(hass)
    assert cards(hass) == [("ring_a5", "4A:00:00:00:00:01")]
    form = await to_the_rings(hass, form)
    done = await pick(hass, form, ring)
    assert done["type"] == "create_entry"
    assert done["result"].data["addresses"] == ["4A:00:00:00:00:02", OWN]


@pytest.mark.parametrize("tag", [0xA5, None])
async def test_ignoring_a_ring(
    hass: HomeAssistant, adapter: SimulatedAdapter, tag: int | None
) -> None:
    """It holds for every address. By hand the ring can still be added."""
    ring = SimulatedRing(tag=tag)
    adapter.hear(ring)
    await settle(hass)
    (flow,) = hass.config_entries.flow.async_progress()
    await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IGNORE},
        data={"unique_id": flow["context"]["unique_id"], "title": "Oura Ring"},
    )
    for number in range(3):
        ring.address = f"5B:00:00:00:00:{number:02X}"
        adapter.hear(ring)
        await settle(hass)
        assert not cards(hass)
    done = await pick(hass, await to_the_rings(hass, await by_hand(hass)), ring)
    assert done["type"] == "create_entry"


@pytest.mark.parametrize(
    ("data", "uuids"),
    [
        # The charging case of a Ring 5
        ("04a00b00", ()),
        ("04a00b00", ("8bc5888f-c577-4f5d-857f-377354093f13",)),
        ("0462a501", ("8bc5888f-c577-4f5d-857f-377354093f13",)),
        # Whatever else may come from the maker
        ("0401", ()),
        ("0462a50100", ()),
    ],
)
async def test_what_is_not_a_ring(
    hass: HomeAssistant, adapter: SimulatedAdapter, data: str, uuids: tuple[str, ...]
) -> None:
    adapter.hear_device("01:00:00:00:00:05", bytes.fromhex(data), uuids)
    await settle(hass)
    assert not hass.config_entries.flow.async_progress()
    form = await to_the_rings(hass, await by_hand(hass))
    assert form["errors"] == {"base": "not_heard"}


@pytest.mark.parametrize("data", ["0362a501", "0440", "0462a5010203", "0562a501"])
async def test_a_ring_that_announces_itself_in_another_way(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, data: str
) -> None:
    """How a Gen 3 writes its company data is not known. Its service is."""
    adapter.rings[ring.address] = ring
    adapter.hear_device(ring.address, bytes.fromhex(data))
    await settle(hass)
    assert len(cards(hass)) == 1
    adapter.hear_device(ring.address, bytes.fromhex(data))
    form = await to_the_rings(hass, await by_hand(hass))
    assert form["step_id"] == "pick_ring"


@pytest.mark.parametrize(
    ("rssi", "said"), [(-85, None), (-86, "weak_signal"), (-94, "weak_signal")]
)
async def test_a_ring_that_is_too_far_away(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    rssi: int,
    said: str | None,
) -> None:
    """It can be set up, but it would not be read by itself."""
    adapter.hear(ring, rssi)
    form = await to_the_rings(hass, await by_hand(hass))
    done = await pick(hass, form, ring)
    assert (done["type"], done["description"]) == ("create_entry", said)
    if said:
        assert done["description_placeholders"]["signal"] == f"{rssi} dBm"


async def test_two_cards_for_two_models(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    adapter.hear(ring)
    adapter.hear(SimulatedRing(tag=0x5A, address="5B:00:00:00:00:02"))
    await settle(hass)
    assert sorted(unique_id for unique_id, _ in cards(hass)) == ["ring_5a", "ring_a5"]


async def test_a_second_ring(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, set_up: SetUp
) -> None:
    """One that looks the same is not offered, but can be added by hand."""
    await set_up(ring)
    second = SimulatedRing(
        key=OTHER_KEY, ring=b"other!", address="5B:00:00:00:00:02", on_charger=False
    )
    adapter.hear(ring)
    adapter.hear(second)
    await settle(hass)
    assert not cards(hass)
    form = await to_the_rings(hass, await by_hand(hass), OTHER_KEY)
    # The first one is not in the list.
    assert offered(form) == ["-50 dBm, heard by Bedroom proxy"]
    done = await pick(hass, form, second)
    # The graphs of the two have different names.
    assert (done["type"], done["title"]) == ("create_entry", "Oura Ring 2")
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


@pytest.mark.parametrize("disabled", [False, True])
async def test_only_rings_that_are_known_already(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    disabled: bool,
) -> None:
    """It is not Bluetooth that is to blame."""
    entry = await set_up(ring)
    if disabled:
        await hass.config_entries.async_set_disabled_by(
            entry.entry_id, ConfigEntryDisabler.USER
        )
    adapter.hear(ring)
    await settle(hass)
    form = await to_the_rings(hass, await by_hand(hass))
    assert (form["step_id"], form["errors"]) == ("place_ring", {"base": "only_known"})
    second = SimulatedRing(ring=b"other!", address="5B:00:00:00:00:02")
    adapter.hear(second)
    form = await answer(hass, form)
    assert (await pick(hass, form, second))["type"] == "create_entry"


@pytest.mark.parametrize("disabled", [False, True])
@pytest.mark.parametrize("key", [KEY, OTHER_KEY])
async def test_the_same_ring_twice(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
    key: bytes,
    disabled: bool,
) -> None:
    """It was reset, or another adapter hears it under an address nobody knows.

    The ring has accepted the key and paired, so that is not thrown away.
    """
    entry = await set_up(ring)
    ring.refuses_to_pair = True
    ring.paired.clear()
    adapter.hear(ring)
    await settle(hass)
    assert entry.runtime_data.data.unpaired
    if disabled:
        await hass.config_entries.async_set_disabled_by(
            entry.entry_id, ConfigEntryDisabler.USER
        )
    ring.refuses_to_pair = False
    ring.key = key
    ring.address = "5B:00:00:00:00:02"
    adapter.hear(ring)
    form = await to_the_rings(hass, await by_hand(hass), key)
    done = await pick(hass, form, ring)
    assert (done["type"], done["reason"]) == ("abort", "already_configured_updated")
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.data["addresses"] == ["5B:00:00:00:00:02", OWN]
    assert entry.data["auth_key"] == key.hex()
    await settle(hass)
    if disabled:
        assert entry.state is ConfigEntryState.NOT_LOADED
        await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    adapter.hear(ring)
    await settle(hass)
    assert entry.runtime_data.data.last_read


@pytest.mark.parametrize("step", ["form", "searching", "checking_key"])
async def test_a_ring_that_is_removed_meanwhile(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    caplog: pytest.LogCaptureFixture,
    step: str,
) -> None:
    """In another window. The dialog ends and says so."""
    entry = await set_up(ring)
    adapter.hear(ring)
    configure = hass.config_entries.flow.async_configure
    flow: Any = await entry.start_reconfigure_flow(hass)
    form: Any = await answer(hass, flow)
    if step == "checking_key":
        form = await answer(hass, form)
    given = {"address": ring.address} if step == "checking_key" else {}
    if step != "form":
        form = await configure(flow["flow_id"], given)
        assert (form["type"], form["step_id"]) == ("progress", step)
    await hass.config_entries.async_remove(entry.entry_id)
    if step == "form":
        form = await configure(flow["flow_id"], {})
    while form["type"] == "progress":
        await hass.async_block_till_done()
        form = await configure(flow["flow_id"])
    assert (form["type"], form["reason"]) == ("abort", "ring_removed")
    assert "Unexpected error" not in caplog.text


async def test_closing_the_dialog_ends_the_link(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing
) -> None:
    adapter.hear(ring)
    form = await to_the_rings(hass, await by_hand(hass))
    ring.hangs = True
    with patch("custom_components.oura_ble.session.REPLY", 3600):
        await hass.config_entries.flow.async_configure(
            form["flow_id"], {"address": ring.address}
        )
        async with asyncio.timeout(5):
            await ring.asked.wait()
        assert ring.client
        hass.config_entries.flow.async_abort(form["flow_id"])
        async with asyncio.timeout(5):
            await ring.left.wait()


async def test_a_new_key(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The ring was reset and set up again in the app."""
    diary = Diary(clock.time() - 9 * HOUR)
    diary.clock(clock.time() - 8 * HOUR)
    diary.beats(clock.time() - HOUR, 60)
    ring.records = diary.records
    entry = await set_up(ring)
    adapter.hear(ring)
    await settle(hass)
    assert entry.runtime_data.data.position

    ring.key = OTHER_KEY
    ring.paired.clear()
    ring.address = "5B:00:00:00:00:02"
    ring.records = []
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"
    form: Any = await hass.config_entries.flow.async_configure(flow["flow_id"])
    assert form["description_placeholders"]["name"] == "Oura Ring"
    adapter.hear(ring)
    # A typing error, and the old key once more
    form = await answer(hass, form, auth_key="no")
    assert form["errors"] == {"auth_key": "invalid_key"}
    form = await pick(hass, await to_the_rings(hass, form, KEY), ring)
    assert form["errors"] == {"auth_key": "wrong_key"}
    done = await pick(hass, await to_the_rings(hass, form, OTHER_KEY), ring)
    assert (done["type"], done["reason"]) == ("abort", "reauth_successful")
    # The text is the integration's own.
    assert "translation_domain" not in done
    await settle(hass)
    assert entry.data["auth_key"] == OTHER_KEY.hex()
    assert entry.data["addresses"] == ["5B:00:00:00:00:02", OWN]
    # Its counter began anew. What was shown is still there.
    memory = entry.runtime_data.data
    assert memory.position == 0
    assert memory.heart_rate
    adapter.hear(ring)
    await settle(hass)
    assert ring.client is None
    assert entry.runtime_data.visits == 1


async def test_a_new_place(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    ring: SimulatedRing,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The saved key stays, and never travels to the browser."""
    diary = Diary(clock.time() - 9 * HOUR)
    diary.clock(clock.time() - 8 * HOUR)
    ring.records = diary.records
    entry = await set_up(ring)
    adapter.hear(ring)
    await settle(hass)
    position = entry.runtime_data.data.position
    assert position
    with closing(
        SimulatedAdapter(
            hass, "02:00:00:00:00:02", "Kitchen proxy", monotonic=clock.monotonic
        )
    ) as other:
        clock.forward(MINUTE)
        ring.address = "5B:00:00:00:00:02"
        other.hear(ring)
        form = await entry.start_reconfigure_flow(hass)
        assert form["step_id"] == "reconfigure"
        assert KEY.hex() not in str(form)
        form = await to_the_rings(hass, form, None)
        assert offered(form) == ["On its charger, -50 dBm, heard by Kitchen proxy"]
        done = await pick(hass, form, ring)
        assert (done["type"], done["reason"]) == ("abort", "reconfigure_successful")
        assert "translation_domain" not in done
        await settle(hass)
        assert entry.data["source"] == other.source
        assert entry.data["addresses"] == ["5B:00:00:00:00:02", OWN]
        assert entry.data["auth_key"] == KEY.hex()
        assert entry.runtime_data.data.position == position


async def test_reconfigure_with_another_key(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, set_up: SetUp
) -> None:
    entry = await set_up(ring)
    ring.key = OTHER_KEY
    adapter.hear(ring)
    await settle(hass)
    form = await entry.start_reconfigure_flow(hass)
    done = await pick(hass, await to_the_rings(hass, form, OTHER_KEY), ring)
    assert done["reason"] == "reconfigure_successful"
    assert entry.data["auth_key"] == OTHER_KEY.hex()


async def test_another_ring_is_not_taken_for_this_one(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, set_up: SetUp
) -> None:
    """And it gets no answer made with the key."""
    entry = await set_up(ring)
    before = dict(entry.data)
    stranger = SimulatedRing(ring=b"other!", address="5B:00:00:00:00:02")
    adapter.hear(stranger)
    form = await to_the_rings(hass, await entry.start_reconfigure_flow(hass), None)
    done = await pick(hass, form, stranger)
    assert (done["type"], done["reason"]) == ("abort", "wrong_ring")
    assert stranger.received == [protocol.FIRMWARE]
    assert dict(entry.data) == before
    # The ring goes on being read.
    adapter.hear(ring)
    await settle(hass)
    assert entry.runtime_data.data.last_read


async def test_the_dialog_goes_before_a_visit(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, set_up: SetUp
) -> None:
    """The ring takes one connection at a time."""
    entry = await set_up(ring)
    adapter.hear(ring)
    form = await to_the_rings(hass, await entry.start_reconfigure_flow(hass), None)
    await settle(hass)
    ring.hangs = True
    ring.asked.clear()
    entry.runtime_data.data.next_visit = 0
    adapter.hear(ring)
    async with asyncio.timeout(5):
        await ring.asked.wait()
    # A visit is going on.
    assert ring.client
    ring.hangs = False
    done = await pick(hass, form, ring)
    assert done["reason"] == "reconfigure_successful"


async def test_a_ring_whose_entry_is_not_loaded(
    hass: HomeAssistant, adapter: SimulatedAdapter, ring: SimulatedRing, set_up: SetUp
) -> None:
    entry = await set_up(ring)
    assert await hass.config_entries.async_unload(entry.entry_id)
    adapter.hear(ring)
    form = await to_the_rings(hass, await entry.start_reconfigure_flow(hass), None)
    done = await pick(hass, form, ring)
    assert done["reason"] == "reconfigure_successful"
