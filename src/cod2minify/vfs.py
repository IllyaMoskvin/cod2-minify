"""A read-only view of the game's virtual filesystem.

The game loads every .iwd archive in a directory and resolves each file
name to a single archive. When a name exists in several archives, the one
with the highest priority wins:

- archives named localized_* have the lowest priority,
- otherwise, archives later in alphabetical order win.

Names are matched case-insensitively.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Entry:
    """One file inside an archive, as described by the archive's index."""

    archive: Path
    name: str
    crc: int
    compressed_size: int
    uncompressed_size: int
    header_offset: int

    @property
    def key(self) -> str:
        return self.name.lower()


def priority(archive: Path) -> tuple[bool, str]:
    """Sort key for archives: higher sorts later and wins."""
    name = archive.name.lower()
    return (not name.startswith("localized_"), name)


def read_index(archive: Path) -> list[Entry]:
    """Read the entries of an archive's index, skipping directories."""
    with zipfile.ZipFile(archive) as z:
        return [
            Entry(
                archive=archive,
                name=info.filename,
                crc=info.CRC,
                compressed_size=info.compress_size,
                uncompressed_size=info.file_size,
                header_offset=info.header_offset,
            )
            for info in z.infolist()
            if not info.is_dir()
        ]


class FileSystem:
    """Every entry of a set of archives, resolved in priority order."""

    def __init__(self, archives: list[Path]):
        self.archives = sorted(archives, key=priority)
        self._entries: dict[str, list[Entry]] = {}
        for archive in self.archives:
            for entry in read_index(archive):
                self._entries.setdefault(entry.key, []).append(entry)

    @classmethod
    def from_directory(cls, directory: Path) -> FileSystem:
        return cls([p for p in directory.iterdir() if p.suffix.lower() == ".iwd"])

    def __contains__(self, name: str) -> bool:
        return name.lower() in self._entries

    def __len__(self) -> int:
        return len(self._entries)

    def names(self) -> list[str]:
        """Every resolvable name, in the casing of the winning entry."""
        return sorted(entries[-1].name for entries in self._entries.values())

    def resolve(self, name: str) -> Entry | None:
        """The entry the game would load for this name, if any."""
        entries = self._entries.get(name.lower())
        return entries[-1] if entries else None

    def shadowed(self, name: str) -> list[Entry]:
        """Entries for this name that lose to a higher-priority archive."""
        return self._entries.get(name.lower(), [])[:-1]

    def duplicates(self) -> dict[str, list[Entry]]:
        """Names that exist in more than one archive, lowest priority first."""
        return {k: v for k, v in self._entries.items() if len(v) > 1}
