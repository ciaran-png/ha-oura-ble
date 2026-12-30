"""The key finder, on made-up backups."""

import ast
from datetime import datetime
import hashlib
import importlib.util
import os
from pathlib import Path
import plistlib
import sqlite3
import sys
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.keywrap import aes_key_wrap
import pytest

TOOL = Path(__file__).resolve().parent.parent / "tools" / "find_ring_key.py"
spec = importlib.util.spec_from_file_location("find_ring_key", TOOL)
assert spec
assert spec.loader
find_ring_key = importlib.util.module_from_spec(spec)
spec.loader.exec_module(find_ring_key)

OLD_KEY, NEW_KEY = "00" * 16, "0123456789abcdef" * 2
OLD, NEW = bytes.fromhex(OLD_KEY), bytes.fromhex(NEW_KEY)
COLUMNS = "id TEXT, auth_key BLOB, in_active_use INTEGER"
PASSWORD = "a made-up pässword"
DOMAIN = "AppDomain-com.ouraring.oura"

type Rows = list[tuple[Any, ...]]


class Vault:
    """Encrypts a backup the way a phone does it."""

    # Protection classes. The first one only opens on the phone.
    CLASSES = (11, 3, 4)

    def __init__(self, password: str) -> None:
        """Make up the keys."""
        self.keys = {number: bytes([number]) * 32 for number in self.CLASSES}
        key = hashlib.pbkdf2_hmac("sha256", password.encode(), b"pepper", 20, 32)
        key = hashlib.pbkdf2_hmac("sha1", key, b"salt", 10, 32)

        def field(name: str, value: bytes | int) -> bytes:
            if isinstance(value, int):
                value = value.to_bytes(4, "big")
            return name.encode() + len(value).to_bytes(4, "big") + value

        self.bag = b"".join(
            (
                *(field("VERS", 5), field("TYPE", 1), field("UUID", bytes(16))),
                *(field("HMCK", bytes(40)), field("WRAP", 0), field("SALT", b"salt")),
                *(field("ITER", 10), field("DPWT", 1), field("DPIC", 20)),
                field("DPSL", b"pepper"),
                *(
                    field("UUID", bytes([number]) * 16)
                    + field("CLAS", number)
                    + field("WRAP", 1 if number == 11 else 2)
                    + field("KTYP", 0)
                    + field("WPKY", aes_key_wrap(key, self.keys[number]))
                    for number in self.CLASSES
                ),
            )
        )

    def close(self, data: bytes, in_class: int, key: bytes) -> tuple[bytes, bytes]:
        """Return data encrypted with a key, and that key wrapped for its class."""
        encryptor = Cipher(algorithms.AES(key), modes.CBC(bytes(16))).encryptor()
        data += bytes([16 - len(data) % 16]) * (16 - len(data) % 16)
        wrapped = aes_key_wrap(self.keys[in_class], key)
        return encryptor.update(data), in_class.to_bytes(4, "little") + wrapped


def database(folder: Path, rows: Rows, columns: str, later: Rows) -> dict[str, bytes]:
    """Return the files of a database. What was written later is in the second."""
    file = folder / "work.sqlite"
    app = sqlite3.connect(file)
    app.execute("PRAGMA journal_mode=WAL")
    app.execute(f"CREATE TABLE ringconfiguration ({columns})")
    insert = f"INSERT INTO ringconfiguration VALUES ({','.join('?' * len(columns.split(',')))})"
    app.executemany(insert, rows)
    app.commit()
    app.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    app.execute("PRAGMA wal_autocheckpoint=0")
    if later:
        app.execute("UPDATE ringconfiguration SET in_active_use = 0")
        app.executemany(insert, later)
        app.commit()
    files = {
        suffix: Path(f"{file}{suffix}").read_bytes() for suffix in ("", "-wal", "-shm")
    }
    app.close()
    file.unlink()
    return files


def make_backup(
    folder: Path,
    rows: Rows,
    *,
    columns: str = COLUMNS,
    later: Rows = [],  # noqa: B006
    password: str | None = None,
    day: int = 1,
) -> Path:
    """Write what the tool reads of a backup."""
    folder.mkdir(parents=True)
    vault = Vault(password) if password else None
    about: dict[str, Any] = {"IsEncrypted": bool(vault)}
    index = sqlite3.connect(folder / "Manifest.db")
    index.execute(
        "CREATE TABLE Files (fileID TEXT, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
    )
    path = "Documents/EXAMPLE/assa.sqlite"
    for suffix, data in database(folder, rows, columns, later).items():
        file_id = hashlib.sha1(f"{DOMAIN}-{path}{suffix}".encode()).hexdigest()
        file: dict[str, Any] = {"Size": len(data), "ProtectionClass": 3}
        objects: list[Any] = ["$null", file]
        if vault:
            data, wrapped = vault.close(data, 3, os.urandom(32))
            file["EncryptionKey"] = plistlib.UID(2)
            objects.append({"NS.data": wrapped})
        record = plistlib.dumps(
            {"$top": {"root": plistlib.UID(1)}, "$objects": objects},
            fmt=plistlib.FMT_BINARY,
        )
        (folder / file_id[:2]).mkdir(exist_ok=True)
        (folder / file_id[:2] / file_id).write_bytes(data)
        index.execute(
            "INSERT INTO Files VALUES (?, ?, ?, 1, ?)",
            (file_id, DOMAIN, path + suffix, record),
        )
    index.execute(
        "INSERT INTO Files VALUES ('ff', 'AppDomain-com.example.other', 'assa.sqlite', 1, NULL)"
    )
    index.commit()
    index.close()
    if vault:
        data = (folder / "Manifest.db").read_bytes()
        data, about["ManifestKey"] = vault.close(
            data, 4, b"made up, 32 bytes long, for this"
        )
        (folder / "Manifest.db").write_bytes(data)
        about["BackupKeyBag"] = vault.bag
    (folder / "Manifest.plist").write_bytes(plistlib.dumps(about))
    (folder / "Info.plist").write_bytes(
        plistlib.dumps(
            {"Device Name": folder.name, "Last Backup Date": datetime(2026, 12, day)}
        )
    )
    os.utime(folder / "Manifest.db", (day, day))
    return folder


class Terminal:
    """Runs the tool, and types what it asks for."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Say no to everything."""
        self.show = "n"
        self.passwords: list[str] = []
        self._monkeypatch = monkeypatch
        self._capsys = capsys

    def run(self, *arguments: object) -> tuple[int, str, str]:
        """Return the exit code, and what was printed."""
        with self._monkeypatch.context() as patch:
            patch.setattr(sys, "argv", ["find_ring_key.py", *map(str, arguments)])
            patch.setattr("builtins.input", lambda _: self.show)
            patch.setattr(
                find_ring_key, "getpass", lambda _: self.passwords.pop(0), raising=True
            )
            code = find_ring_key.main()
        shown = self._capsys.readouterr()
        return code, shown.out, shown.err


@pytest.fixture
def terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Terminal:
    return Terminal(monkeypatch, capsys)


def snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    return {
        str(path.relative_to(folder)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in folder.rglob("*")
    }


def test_the_key_is_only_shown_when_that_is_wanted(
    tmp_path: Path, terminal: Terminal
) -> None:
    backup = make_backup(tmp_path / "all" / "My phone", [("a", NEW, 1)])
    before = snapshot(backup)
    code, out, err = terminal.run("--backup", tmp_path / "all")
    assert (code, err) == (0, "")
    assert 'Reading the backup of "My phone" from 2026-12-01.' in out
    assert NEW_KEY not in out
    terminal.show = " Yes "
    code, out, err = terminal.run("--backup", tmp_path / "all")
    assert (code, err) == (0, "")
    assert f"    {NEW_KEY}\n" in out
    assert "not encrypted" in out
    assert snapshot(backup) == before


@pytest.mark.parametrize("password", [None, PASSWORD])
def test_the_ring_in_use_wins(
    tmp_path: Path, terminal: Terminal, password: str | None
) -> None:
    """What the app stored last can still be in a file beside the database."""
    first = make_backup(
        tmp_path / "1", [("new", NEW, 1), ("old", OLD, 0)], password=password
    )
    second = make_backup(
        tmp_path / "2", [("old", OLD, 1)], later=[("new", NEW, 1)], password=password
    )
    for backup in (first, second):
        terminal.show, terminal.passwords = "y", [PASSWORD]
        code, out, err = terminal.run("--backup", backup)
        assert (code, err) == (0, "")
        assert NEW_KEY in out
        assert OLD_KEY not in out


@pytest.mark.parametrize(
    "on_a_mac",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS"),
        ),
    ],
)
def test_an_encrypted_backup(
    tmp_path: Path,
    terminal: Terminal,
    monkeypatch: pytest.MonkeyPatch,
    on_a_mac: bool,
) -> None:
    monkeypatch.setattr(find_ring_key, "ON_A_MAC", on_a_mac)
    backup = make_backup(tmp_path / "phone", [("a", NEW, 1)], password=PASSWORD)
    before = snapshot(backup)
    terminal.show, terminal.passwords = "y", ["wrong", PASSWORD]
    code, out, err = terminal.run("--backup", backup)
    assert (code, err) == (1, "This password does not open the backup.\n")
    code, out, err = terminal.run("--backup", backup)
    assert (code, err) == (0, "")
    assert NEW_KEY in out
    assert "not encrypted" not in out
    assert PASSWORD not in out
    assert snapshot(backup) == before


def test_without_the_package_for_encrypted_backups(
    tmp_path: Path, terminal: Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It says so before it asks for a password."""
    monkeypatch.setattr(find_ring_key, "ON_A_MAC", False)
    monkeypatch.setattr(find_ring_key, "find_spec", lambda _: None)
    make_backup(tmp_path / "phone", [("a", NEW, 1)], password=PASSWORD)
    code, _, err = terminal.run("--backup", tmp_path)
    assert code == 1
    assert "-m pip install cryptography" in err


def test_the_newest_backup_with_a_key_is_used(
    tmp_path: Path, terminal: Terminal
) -> None:
    """No password: that backup is left out."""
    make_backup(tmp_path / "old", [("a", OLD, 1)], day=1)
    make_backup(tmp_path / "new", [("a", NEW, 1)], day=2)
    make_backup(tmp_path / "newer, without a ring", [], day=3)
    make_backup(tmp_path / "newest", [("a", OLD, 1)], day=4, password=PASSWORD)
    (tmp_path / "something else").mkdir()
    terminal.show, terminal.passwords = "y", [""]
    code, out, _ = terminal.run("--backup", tmp_path)
    assert code == 0
    assert NEW_KEY in out
    assert OLD_KEY not in out


def test_an_app_that_does_not_say_which_ring_is_in_use(
    tmp_path: Path, terminal: Terminal
) -> None:
    rows: Rows = [
        ("a", NEW_KEY.upper()),
        ("b", OLD_KEY),
        ("c", None),
        ("d", "nothing"),
        ("e", b"short"),
        ("f", NEW_KEY),
    ]
    make_backup(tmp_path / "phone", rows, columns="id TEXT, auth_key TEXT")
    terminal.show = "y"
    code, out, _ = terminal.run("--backup", tmp_path)
    assert code == 0
    assert "several keys" in out
    assert out.count(NEW_KEY) == out.count(OLD_KEY) == 1


def test_what_to_do_when_there_is_no_key(tmp_path: Path, terminal: Terminal) -> None:
    code, _, err = terminal.run("--backup", tmp_path)
    assert code == 1
    assert "no iPhone backup" in err
    make_backup(tmp_path / "1", [])
    make_backup(tmp_path / "2", [("x",)], columns="id TEXT")
    code, out, err = terminal.run("--backup", tmp_path)
    assert code == 1
    assert out.count("There is no ring key in it.") == 2
    assert "no ring key" in err
    code, _, err = terminal.run("--backup", tmp_path / "nowhere")
    assert code == 1
    assert "nowhere" in err
    # Nobody has looked into this one.
    make_backup(tmp_path / "3", [("a", NEW, 1)], password=PASSWORD)
    terminal.passwords = [""]
    code, _, err = terminal.run("--backup", tmp_path)
    assert code == 1
    assert "skipped and not read" in err
    assert "no ring key" not in err


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="needs a folder that is locked"
)
@pytest.mark.parametrize("folder", ["MobileSync", "MobileSync/Backup"])
def test_a_folder_that_may_not_be_read(
    tmp_path: Path, terminal: Terminal, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("APPDATA", raising=False)
    support = tmp_path / "Library" / "Application Support"
    (support / "MobileSync" / "Backup").mkdir(parents=True)
    (support / folder).chmod(0)
    try:
        code, _, err = terminal.run()
    finally:
        (support / folder).chmod(0o700)
    assert code == 1
    assert "Full Disk Access" in err


def test_giving_up(
    tmp_path: Path, terminal: Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_backup(tmp_path / "phone", [("a", NEW, 1)])

    def interrupt(_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(find_ring_key, "find_backups", interrupt)
    code, out, _ = terminal.run("--backup", tmp_path)
    assert code == 1
    assert NEW_KEY not in out


def test_the_usual_folders(
    tmp_path: Path, terminal: Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert find_ring_key.usual_folders() == []
    folders = [
        tmp_path / "Library/Application Support/MobileSync/Backup",
        tmp_path / "Apple/MobileSync/Backup",
        tmp_path / "Roaming/Apple Computer/MobileSync/Backup",
    ]
    for folder in folders:
        folder.mkdir(parents=True)
    assert find_ring_key.usual_folders() == folders
    make_backup(folders[1] / "phone", [("a", NEW, 1)])
    terminal.show = "y"
    code, out, _ = terminal.run()
    assert code == 0
    assert NEW_KEY in out


def test_it_cannot_send_anything() -> None:
    """And it runs with the Python of a Mac."""
    tree = ast.parse(TOOL.read_text(), feature_version=(3, 9))
    imported = {
        name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for name in (
            [node.module]
            if isinstance(node, ast.ImportFrom)
            else [alias.name for alias in node.names]
        )
    }
    assert imported == {
        "__future__",
        "argparse",
        "collections.abc",
        "contextlib",
        "cryptography.hazmat.primitives.ciphers",
        "ctypes",
        "getpass",
        "hashlib",
        "importlib.util",
        "os",
        "pathlib",
        "plistlib",
        "shutil",
        "sqlite3",
        "sys",
        "tempfile",
    }
