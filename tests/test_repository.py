"""What the files around the code say has to be true."""

import json
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys

import pytest

from custom_components.oura_ble.const import (
    BLUETOOTH_URL,
    DOMAIN,
    KEY_URL,
    PROJECT_URL,
    UNITS,
)
from custom_components.oura_ble.protocol import (
    BATTERY,
    CASE_SERVICE_UUID,
    CHALLENGE,
    COMPANY_ID,
    FIRMWARE,
    SERVICE_UUID,
    proof,
    request_records,
)
from custom_components.oura_ble.sensor import SENSORS

ROOT = Path(__file__).parent.parent
FOLDER = ROOT / "custom_components" / DOMAIN
README = (ROOT / "README.md").read_text("utf-8")
STRINGS = json.loads((FOLDER / "strings.json").read_text())
MANIFEST = json.loads((FOLDER / "manifest.json").read_text())
AUDIT = ROOT / "scripts" / "audit_private_data.py"


def table(heading: str) -> dict[str, list[str]]:
    """Return a table of the README by its first column."""
    part = README.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
    rows = [line.strip("| ").split(" | ") for line in part.splitlines() if "|" in line]
    return {name: rest for name, *rest in rows[2:]}


def test_the_english_texts_are_the_same() -> None:
    assert json.loads((FOLDER / "translations" / "en.json").read_text()) == STRINGS


def test_every_entity_has_a_name_and_an_icon() -> None:
    icons = json.loads((FOLDER / "icons.json").read_text())["entity"]
    names = STRINGS["entity"]
    keys = {each.translation_key for each in SENSORS if each.translation_key}
    assert set(names["sensor"]) == keys
    # The other icons come with the kind of the sensor.
    with_kind = {each.translation_key for each in SENSORS if each.device_class}
    assert keys - set(icons["sensor"]) <= with_kind
    for platform in ("binary_sensor", "button"):
        assert set(names[platform]) == set(icons[platform])


def test_what_is_measured_by_night_has_a_unit() -> None:
    """The statistics take their units from the same list as the sensors."""
    for each in SENSORS:
        if each.key in UNITS:
            assert each.native_unit_of_measurement == UNITS[each.key]


def test_the_readme_names_every_entity() -> None:
    rows = table("What you get")
    named = {name.strip() for row in rows for name in row.split(",")}
    platforms = STRINGS["entity"]
    assert named == {
        "Battery",
        *(each["name"] for each in platforms["sensor"].values()),
        *(each["name"] for each in platforms["binary_sensor"].values()),
    }
    for button in platforms["button"].values():
        assert f"**{button['name']}**" in README


def test_the_readme_shows_everything_that_is_sent() -> None:
    sent = [row[0] for row in table("What is sent to the ring").values()]
    request, answer = request_records(0, 64), proof(bytes(16), bytes(15))
    assert sent == [
        f"`{FIRMWARE.hex(' ')}`",
        f"`{CHALLENGE.hex(' ')}`",
        f"`{answer[:3].hex(' ')}` and {len(answer) - 3} bytes",
        f"`{BATTERY.hex(' ')}`",
        f"`{request[:2].hex(' ')}`, where to start, how many, `{request[-4:].hex(' ')}`",
    ]


def test_the_manifest() -> None:
    assert MANIFEST["documentation"] == PROJECT_URL
    assert MANIFEST["issue_tracker"] == f"{PROJECT_URL}/issues"
    assert list(MANIFEST) == [
        "domain",
        "name",
        *sorted(set(MANIFEST) - {"domain", "name"}),
    ]
    for matcher in MANIFEST["bluetooth"]:
        assert matcher["connectable"]
        assert matcher.get("service_uuid") != CASE_SERVICE_UUID
        assert matcher.get("service_uuid", SERVICE_UUID) == SERVICE_UUID
        assert matcher.get("manufacturer_id", COMPANY_ID) == COMPANY_ID


def test_the_versions_agree() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text()
    assert re.search(r"^## ([\d.]+)", changelog, re.MULTILINE)[1] == MANIFEST["version"]
    # The releases that the README names are those that the tests run on.
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    current, oldest = re.findall(r'ha: "([\d.]+)', workflow)
    assert f"on Home Assistant {oldest} and {current}" in " ".join(README.split())
    assert f"=={current}\n" in (ROOT / "requirements_test.txt").read_text()
    needed = json.loads((ROOT / "hacs.json").read_text())["homeassistant"]
    assert needed == oldest.rpartition(".")[0] + ".0"


def test_the_setup_links_to_pages_that_exist() -> None:
    for url in (BLUETOOTH_URL, KEY_URL):
        assert (ROOT / url.removeprefix(f"{PROJECT_URL}/blob/main/")).is_file()


@pytest.mark.parametrize("name", ["README.md", "docs/bluetooth.md", "docs/key.md"])
def test_the_links_lead_somewhere(name: str) -> None:
    page = ROOT / name
    text = page.read_text("utf-8")
    links = re.findall(r'\]\(([^)\s]+)\)|src="([^"]+)"', text)
    for link in {one or other for one, other in links}:
        if link.startswith("https://"):
            continue
        path, _, heading = link.partition("#")
        target = page.parent / path if path else page
        assert target.is_file(), link
        if heading:
            headings = re.findall(r"^#+ (.+)$", target.read_text("utf-8"), re.MULTILINE)
            anchors = {
                re.sub(r"[^\w -]", "", each.lower()).replace(" ", "-")
                for each in headings
            }
            assert heading in anchors, link


def test_one_disclaimer_and_all_notices() -> None:
    assert README.count("not affiliated with") == 1
    code = (FOLDER / "protocol.py").read_text("utf-8")
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text("utf-8")
    vectors = json.loads((ROOT / "tests" / "vectors.json").read_text())
    for source in vectors["sources"].values():
        assert source["copyright"] in notices
        assert source["commit"] in notices
        assert source["url"] in README
    # An installation only has the folder of the integration.
    for holder in ("Sawyer Billings", "Thomas Marchand", "contributors"):
        assert re.search(rf"# Copyright \(c\) 2026 .*{holder}", code)


@pytest.mark.parametrize(("name", "size"), [("icon.png", 256), ("icon@2x.png", 512)])
def test_the_icon(name: str, size: int) -> None:
    picture = (FOLDER / "brand" / name).read_bytes()
    assert struct.unpack_from(">II", picture, 16) == (size, size)


def test_nothing_private_is_in_here() -> None:
    found = subprocess.run(
        [sys.executable, "-B", AUDIT], capture_output=True, text=True, check=False
    )
    assert found.returncode == 0, found.stdout


def test_private_data_would_be_found(tmp_path: Path) -> None:
    audit = runpy.run_path(str(AUDIT))
    # Taken apart here, so that this file does not contain them.
    for parts in (
        "/Us|ers/somebody/notes",
        "192.1|68.1.20",
        "my-proxy.lo|cal",
        "12:34:56:|78:9a:bc",
        "12345678-1234-1234-|1234-123456789abc",
        "9f9f9f9f9f9f9f9f|9f9f9f9f9f9f9f9f",
        "somebody|@example.org",
    ):
        text = parts.replace("|", "")
        assert audit["look_at_text"](f"found {text} here"), text
    assert not audit["look_at_text"]("4A:00:00:00:00:01 in a room at 192.0.2.1")
    for name in (
        "ring.key",
        "ring-key.txt",
        ".local-notes",
        "assa.sqlite-wal",
        "a.jpg",
    ):
        assert audit["look_at"](tmp_path / name), name
    picture = (FOLDER / "brand" / "icon.png").read_bytes()
    note = struct.pack(">I4s", 4, b"tEXt") + b"note" + bytes(4)
    assert not audit["look_at_png"](picture)
    assert audit["look_at_png"](picture[:33] + note + picture[33:])
