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


def archives_in(path: Path) -> list[Path]:
    """The .iwd archives at a path: the file itself, or those in a directory."""
    if path.is_file():
        return [path]
    return [p for p in path.iterdir() if p.suffix.lower() == ".iwd"]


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
    """Every entry of a set of archives, resolved in priority order.

    Overlay archives (a mod directory, or custom maps) take priority over
    every base archive, the way a mod directory does over the main one.
    """

    def __init__(self, archives: list[Path], overlays: list[Path] = ()):
        self.base = sorted(archives, key=priority)
        self.overlays = sorted(overlays, key=priority)
        self.archives = self.base + self.overlays
        self._entries: dict[str, list[Entry]] = {}
        self._zips: dict[Path, zipfile.ZipFile] = {}
        for archive in self.archives:
            for entry in read_index(archive):
                self._entries.setdefault(entry.key, []).append(entry)

    def __getstate__(self) -> dict:
        # Open archives stay behind when this is sent to a worker process; read() reopens them.
        return {**self.__dict__, "_zips": {}}

    def is_overlay(self, entry: Entry) -> bool:
        return entry.archive in self.overlays

    def read(self, name: str) -> bytes:
        """The contents the game would load for this name."""
        entry = self.resolve(name)
        if entry is None:
            raise KeyError(name)
        z = self._zips.get(entry.archive)
        if z is None:
            z = self._zips[entry.archive] = zipfile.ZipFile(entry.archive)
        return z.read(entry.name)

    def close(self) -> None:
        for z in self._zips.values():
            z.close()
        self._zips.clear()

    def with_prefix(self, prefix: str) -> list[str]:
        """Resolvable names starting with a prefix, in the casing of the winning entry."""
        prefix = prefix.lower()
        return sorted(e[-1].name for k, e in self._entries.items() if k.startswith(prefix))

    @classmethod
    def from_directory(cls, directory: Path, overlays: list[Path] = ()) -> FileSystem:
        """Archives in a directory, plus overlays given as archives or directories of them."""
        return cls(archives_in(directory), [a for o in overlays for a in archives_in(o)])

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
