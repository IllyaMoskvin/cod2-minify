"""Check a minified build against what the game actually opened.

Run the game with `+set fs_debug 1 +set logfile 1`, and it logs every file
it opens from an archive:

    FS_FOpenFileRead: images/default.iwi (found in 'C:\\Games\\COD2\\main\\iw_08.iwd')

A cleared file still has its index entry, so the game can open it, but it
reads garbage. Any cleared file in the log means the build dropped
something the game needed.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from cod2minify.vfs import archives_in

_OPEN = re.compile(r"^FS_FOpenFileRead: (.+) \(found in '.*[\\/]([^\\/]+\.iwd)'\)\s*$", re.I)


@dataclass(frozen=True)
class Hit:
    archive: str
    name: str
    log: Path


def cleared_entries(build: Path) -> set[tuple[str, str]]:
    """(archive, name) for every cleared entry in an installation's main and mod folders, lowercased."""
    cleared = set()
    for archive in [a for folder in sorted(build.iterdir()) if folder.is_dir() for a in archives_in(folder)]:
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                if not info.is_dir() and info.compress_size == 0 and info.file_size > 0:
                    cleared.add((archive.name.lower(), info.filename.lower()))
    return cleared


def opened_files(log: Path) -> list[tuple[str, str]]:
    """(archive, name) for every file the log says was opened from an archive."""
    opened = []
    with open(log, encoding="latin-1") as f:
        for line in f:
            match = _OPEN.match(line)
            if match:
                opened.append((match[2].lower(), match[1].lower()))
    return opened


def check(build: Path, logs: list[Path]) -> tuple[list[Hit], int]:
    """Cleared files that any log opened, and how many opens were checked."""
    cleared = cleared_entries(build)
    hits, seen, checked = [], set(), 0
    for log in logs:
        for archive, name in opened_files(log):
            checked += 1
            if (archive, name) in cleared and (archive, name) not in seen:
                seen.add((archive, name))
                hits.append(Hit(archive, name, log))
    return hits, checked
