#!/usr/bin/env python3
"""Find the key of your own Oura Ring in a backup of your own iPhone.

    python3 find_ring_key.py
    python3 find_ring_key.py --backup /Volumes/Disk/Backup

It reads a backup that the Finder, the Apple Devices app or iTunes made on this
computer. It changes nothing in the backup, sends nothing anywhere, and shows
the key only if you say so. If the backup is encrypted, it asks for the
password of the backup, and forgets it at the end.

It needs Python 3.9 or newer. Only for an encrypted backup, and only on a
computer that is not a Mac, it also needs the Python package "cryptography".
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import closing, suppress
import ctypes
from getpass import getpass
import hashlib
from importlib.util import find_spec
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import sys
import tempfile

# Where the app keeps its data inside an iPhone backup.
APP_DOMAIN = "AppDomain-com.ouraring.oura"
DATABASE = "assa.sqlite"
KEY_LENGTH = 16

# Python has no AES, but macOS does.
ON_A_MAC = sys.platform == "darwin"

NO_BACKUP = """\
There is no iPhone backup here. Make one first, or say where it is with --backup."""
NO_KEY = """\
There is no ring key in this backup. Is it a backup of the iPhone that the ring
is set up with?"""
SKIPPED = """\
No key was found, but a backup was skipped and not read. Start again and enter
its password."""
NO_AES = f"""\
This backup is encrypted. To read it, the Python package "cryptography" is
needed. Install it, and start again:

    "{sys.executable}" -m pip install cryptography"""
NO_ACCESS = """\
This computer does not let the terminal read the backups. On a Mac, open System
Settings > Privacy & Security > Full Disk Access, turn on the app you run this
in, and start that app again. Turn it off again when you are done."""


class KeyNotFoundError(Exception):
    """There is no key to show. The message says what to do about it."""


def usual_folders() -> list[Path]:
    """Return the folders in which computers keep iPhone backups."""
    home = Path.home()
    folders = [
        home / "Library" / "Application Support" / "MobileSync" / "Backup",
        home / "Apple" / "MobileSync" / "Backup",
    ]
    if appdata := os.environ.get("APPDATA"):
        folders.append(Path(appdata) / "Apple Computer" / "MobileSync" / "Backup")
    found = []
    for folder in folders:
        # is_dir() would not tell a missing folder from one that may not be read.
        with suppress(FileNotFoundError, NotADirectoryError):
            folder.stat()
            found.append(folder)
    return found


def find_backups(folders: list[Path]) -> list[Backup]:
    """Return the backups that are in these folders or are one, newest first."""
    found = [
        folder
        for parent in folders
        for folder in (parent, *parent.iterdir())
        if (folder / "Manifest.db").is_file()
    ]
    found.sort(key=lambda folder: -(folder / "Manifest.db").stat().st_mtime)
    return [Backup(folder) for folder in found]


class Backup:
    """The backup of one phone."""

    def __init__(self, folder: Path) -> None:
        """Read what the backup says about itself."""
        self.folder = folder
        self.manifest = _plist(folder / "Manifest.plist")
        self.encrypted = bool(self.manifest.get("IsEncrypted"))
        # An encrypted backup has a key for each class of files.
        self._class_keys: dict[int, bytes] = {}

    def __str__(self) -> str:
        """Return the name of the phone and the day of the backup."""
        info = _plist(self.folder / "Info.plist")
        name, day = info.get("Device Name", "iPhone"), info.get("Last Backup Date")
        return f'"{name}" from {day:%Y-%m-%d}' if day else f'"{name}"'

    def unlock(self, password: str) -> None:
        """Work out the keys of the backup from its password."""
        bag, classes = _key_bag(self.manifest["BackupKeyBag"])
        rounds = _number(bag["DPIC"]), _number(bag["ITER"])
        key = password.encode()
        key = hashlib.pbkdf2_hmac("sha256", key, bag["DPSL"], rounds[0], 32)
        key = hashlib.pbkdf2_hmac("sha1", key, bag["SALT"], rounds[1], 32)
        self._class_keys = {
            _number(each["CLAS"]): unwrap(key, each["WPKY"])
            for each in classes
            # The others only open on the phone itself.
            if "WPKY" in each and _number(each["WRAP"]) & 2
        }

    def databases(self, folder: Path) -> Iterator[Path]:
        """Copy the app's databases into a folder, without their encryption."""
        index = self.folder / "Manifest.db"
        if self.encrypted:
            wrapped = self.manifest["ManifestKey"]
            in_class = int.from_bytes(wrapped[:4], "little")
            stored, index = index, folder / "index"
            self._decrypt(stored, index, in_class, wrapped[4:])
        # immutable: SQLite then leaves no file of its own next to the backup's.
        address = f"{index.resolve().as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(address, uri=True)) as manifest:
            rows = manifest.execute(
                "SELECT relativePath, fileID, file FROM Files"
                " WHERE domain = ? AND relativePath LIKE ?",
                (APP_DOMAIN, f"%{DATABASE}%"),
            ).fetchall()
        files = {path: (file_id, about) for path, file_id, about in rows}
        for path in files:
            if not path.endswith(DATABASE):
                continue
            copy = Path(tempfile.mkdtemp(dir=folder)) / DATABASE
            # What the app stored last can still be in a file of its own.
            for suffix in ("", "-wal"):
                if path + suffix in files:
                    self._copy(*files[path + suffix], Path(f"{copy}{suffix}"))
            if copy.is_file():
                yield copy

    def _copy(self, file_id: str, about: bytes, target: Path) -> None:
        stored = self.folder / file_id[:2] / file_id
        if not stored.is_file():
            return
        if not self.encrypted:
            shutil.copyfile(stored, target)
            return
        archive = plistlib.loads(about)
        objects = archive["$objects"]
        file = objects[archive["$top"]["root"]]
        wrapped = objects[file["EncryptionKey"]]["NS.data"]
        self._decrypt(stored, target, file["ProtectionClass"], wrapped[4:])
        # It was filled up to a whole block.
        os.truncate(target, file["Size"])

    def _decrypt(
        self, stored: Path, target: Path, in_class: int, wrapped: bytes
    ) -> None:
        key, chain = unwrap(self._class_keys[in_class], wrapped), bytes(16)
        with stored.open("rb") as source, target.open("wb") as out:
            while chunk := source.read(1 << 20):
                out.write(aes(key, chunk, chain))
                chain = chunk[-16:]


def _plist(file: Path) -> dict:
    return plistlib.loads(file.read_bytes()) if file.is_file() else {}


def _number(value: bytes) -> int:
    return int.from_bytes(value, "big")


def _key_bag(data: bytes) -> tuple[dict[str, bytes], list[dict[str, bytes]]]:
    """Return what a key bag says about itself, and its classes.

    Every field has a name of four letters, a length and a value. The first
    UUID begins the bag, each further one a class.
    """
    parts: list[dict[str, bytes]] = [{}]
    while data:
        name, end = data[:4].decode(), 8 + _number(data[4:8])
        if name == "UUID":
            parts.append({})
        parts[-1][name] = data[8:end]
        data = data[end:]
    return parts[1], parts[2:]


def unwrap(key: bytes, wrapped: bytes) -> bytes:
    """Return a key that was wrapped with another key, see RFC 3394."""
    first = wrapped[:8]
    rest = [wrapped[i : i + 8] for i in range(8, len(wrapped), 8)]
    for step in range(6 * len(rest), 0, -1):
        i = (step - 1) % len(rest)
        first = (_number(first) ^ step).to_bytes(8, "big")
        block = aes(key, first + rest[i])
        first, rest[i] = block[:8], block[8:]
    if first != b"\xa6" * 8:
        raise KeyNotFoundError("This password does not open the backup.")
    return b"".join(rest)


def aes(key: bytes, data: bytes, chain: bytes | None = None) -> bytes:
    """Decrypt AES: every block for itself, or in a chain that begins with ``chain``."""
    if ON_A_MAC:
        text, size = ctypes.c_char_p, ctypes.c_size_t
        length, out = size(len(data)), ctypes.create_string_buffer(len(data))
        failed = ctypes.CDLL("/usr/lib/libSystem.B.dylib").CCCrypt(
            *(1, 0, 0 if chain else 2),  # Decrypt, AES, 2 for every block for itself
            *(text(key), size(len(key)), text(chain)),
            *(text(data), length, out, length, ctypes.byref(size())),
        )
        if failed:
            raise OSError("The backup is damaged.")
        return out.raw
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: PLC0415

    mode = modes.CBC(chain) if chain else modes.ECB()
    decryptor = Cipher(algorithms.AES(key), mode).decryptor()
    return decryptor.update(data) + decryptor.finalize()


def as_key(value: object) -> str | None:
    """Return a stored value as 32 characters, if it can be a key."""
    if isinstance(value, str):
        try:
            value = bytes.fromhex(value.replace("-", ""))
        except ValueError:
            return None
    if isinstance(value, bytes) and len(value) == KEY_LENGTH:
        return value.hex()
    return None


def read_keys(database: Path) -> list[tuple[bool, str]]:
    """Return the keys in a database, and for each whether that ring is in use."""
    with closing(sqlite3.connect(database)) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(ringconfiguration)")}
        if "auth_key" not in columns:
            return []
        in_use = "in_active_use" if "in_active_use" in columns else "0"
        rows = db.execute(f"SELECT {in_use}, auth_key FROM ringconfiguration")
        return [(bool(used), key) for used, value in rows if (key := as_key(value))]


def keys_in(backup: Backup) -> list[str]:
    """Return the key of the ring in use, or all keys if the app does not say."""
    # SQLite writes next to a database while it reads it, so it gets copies.
    with tempfile.TemporaryDirectory() as folder:
        found = [
            each
            for database in backup.databases(Path(folder))
            for each in read_keys(database)
        ]
    in_use = [key for used, key in found if used]
    return list(dict.fromkeys(in_use or [key for _, key in found]))


def find_keys(folders: list[Path]) -> tuple[Backup, list[str]]:
    """Return the newest backup that has a key, and what it has."""
    if not (backups := find_backups(folders)):
        raise KeyNotFoundError(NO_BACKUP)
    skipped = False
    for backup in backups:
        print(f"Reading the backup of {backup}.")
        if backup.encrypted:
            if not ON_A_MAC and not find_spec("cryptography"):
                raise KeyNotFoundError(NO_AES)
            password = getpass("Password of this backup (press Enter to skip it): ")
            if not password:
                skipped = True
                continue
            print("This takes a moment.")
            backup.unlock(password)
        if keys := keys_in(backup):
            return backup, keys
        print("There is no ring key in it.")
    raise KeyNotFoundError(SKIPPED if skipped else NO_KEY)


def main() -> int:
    """Find the key, and show it if that is wanted."""
    parser = argparse.ArgumentParser(
        description="Find the key of your own Oura Ring in a backup of your own iPhone."
    )
    parser.add_argument(
        "--backup", type=Path, help="folder of the backup, if it is not the usual one"
    )
    options = parser.parse_args()
    try:
        backup, keys = find_keys(
            [options.backup] if options.backup else usual_folders()
        )
        answer = input("Found it. Show the key on this screen? [y/N] ")
    except PermissionError:
        print(NO_ACCESS, file=sys.stderr)
        return 1
    except (KeyNotFoundError, OSError, sqlite3.Error) as err:
        print(err, file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print()
        return 1
    if answer.strip().lower() not in ("y", "yes"):
        return 0
    if len(keys) > 1:
        print("\nThe backup has several keys. If one does not fit, try the next.")
    print("\n" + "".join(f"    {key}\n" for key in keys))
    print("Whoever has the key and is near the ring can read it: treat it like a")
    print("password.")
    if not backup.encrypted:
        print("The backup is not encrypted. Delete it if you do not need it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
