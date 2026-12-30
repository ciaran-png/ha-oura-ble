#!/usr/bin/env python3
"""Look for private data in the files of this repository, before they are public.

    python scripts/audit_private_data.py

It ends with 1 if it finds a file that only a person's computer should have, a
picture that says more than it shows, the key of a ring, the address of a
device or of a home network, or a folder of a person's computer. The rings,
keys and addresses in the tests are made up and listed here.
"""

from pathlib import Path
import re
import struct
import sys

ROOT = Path(__file__).resolve().parent.parent
# What .gitignore leaves out because a tool made it
SKIPPED = re.compile(
    r"\.git|\.DS_Store|\.idea|\.vscode|__pycache__|htmlcov"
    r"|\.?venv.*|\.(pytest_cache|ruff_cache|coverage).*"
)
# Keys, backups, databases, logs and captures
PRIVATE_FILES = re.compile(
    r"\.local-.*|ring-key.*"
    r"|.*\.(key|pem|realm|sqlite.*|db|log|jsonl|pcap.*|pklg|btsnoop|bin|zip)",
    re.IGNORECASE,
)
PICTURES = {".jpg", ".jpeg", ".gif", ".webp", ".heic"}
# What a PNG needs to be shown
PNG_PARTS = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}

PATTERNS = {
    "folder of a person": r"/(?:Users|home)/[\w.-]+|[A-Z]:\\Users\\[\w.-]+",
    "address in a home network": r"\b(?:192\.168|10\.\d+|172\.(?:1[6-9]|2\d|3[01])"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d+\.\d+\b",
    "name in a home network": r"\b[\w-]+\.(?:local|lan|ts\.net)\b",
    "address of a device": r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b",
    "identifier of a device": r"\b[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\b",
    "key of a ring": r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32}(?![0-9A-Fa-f])",
    "e-mail address": r"\b[\w.+-]+@[A-Za-z][\w-]*\.[a-z]{2,}\b",
}
MADE_UP = re.compile(
    # Adapters and rings of the tests and the demo
    r"[0-9A-F]{2}:00:00:00:00:[0-9A-F]{2}|(C6|D7):05:04:03:02:01"
    # Placeholders in the frames that other projects have published
    r"|aa:bb:cc:dd:ee:ff|11:22:33:44:55:66"
    # Keys of the tests and the demo
    r"|000102030405060708090a0b0c0d0e0f|101112131415161718191a1b1c1d1e1f"
    # What every ring and every charging case announces
    r"|98ed000[123]-a541-11e4-b6a0-0002a5d5c51b"
    r"|8bc5888f-c577-4f5d-857f-377354093f13",
    re.IGNORECASE,
)
# The keys in here were published by the projects it names.
PUBLISHED = ROOT / "tests" / "vectors.json"


def look_at_png(data: bytes) -> list[str]:
    """Return the parts of a picture that are not needed to show it."""
    found, at = [], 8
    while at < len(data):
        length, part = struct.unpack_from(">I4s", data, at)
        if part not in PNG_PARTS:
            found.append(f"more than a picture: {part.decode('ascii', 'replace')}")
        at += length + 12
    return found


def look_at_text(text: str, *, published: bool = False) -> list[str]:
    """Return what in a text points to a person, a ring or a home."""
    return [
        f"line {number}: {what}: {match[0]}"
        for number, line in enumerate(text.splitlines(), 1)
        for what, pattern in PATTERNS.items()
        for match in re.finditer(pattern, line)
        if not MADE_UP.fullmatch(match[0])
        and not (published and what == "key of a ring")
    ]


def look_at(file: Path) -> list[str]:
    """Return what is wrong with a file."""
    if PRIVATE_FILES.fullmatch(file.name) or file.suffix.lower() in PICTURES:
        return ["this kind of file does not belong here"]
    if file.suffix == ".png":
        return look_at_png(file.read_bytes())
    return look_at_text(file.read_text("utf-8"), published=file == PUBLISHED)


def main() -> int:
    """Look at every file."""
    files = [
        file
        for file in sorted(ROOT.rglob("*"))
        if file.is_file()
        and not any(map(SKIPPED.fullmatch, file.relative_to(ROOT).parts))
    ]
    found = [
        f"{file.relative_to(ROOT)}: {what}" for file in files for what in look_at(file)
    ]
    print("\n".join(found) if found else f"{len(files)} files, nothing private.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
