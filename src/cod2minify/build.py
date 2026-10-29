"""Write minified copies of the game's archives.

The default build keeps every archive's name and the order of its entries.
Files that aren't needed are cleared: they keep their index entry (name,
CRC, size) but lose their data, so each archive still describes the same
set of files. Archives with nothing needed are deleted. The source archives
are never modified.
"""

from __future__ import annotations

import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path

_EOCD = b"PK\x05\x06"
_CENTRAL = 0x02014B50
_LOCAL = 0x04034B50


@dataclass
class ArchiveReport:
    name: str
    entries: int
    kept: int
    source_size: int
    output_size: int  # 0 when the archive was deleted


def _central_directory(data: bytes) -> tuple[int, int, bytes]:
    """Entry count, offset and the trailing comment of an archive's index."""
    end = data.rfind(_EOCD)
    if end < 0:
        raise ValueError("no end of central directory record")
    _, _, _, _, count, _, offset, comment_length = struct.unpack_from("<IHHHHIIH", data, end)
    return count, offset, data[end + 22:end + 22 + comment_length]


def minify_archive(source: Path, dest: Path, keep: set[str], remove: bool = False) -> ArchiveReport:
    """Copy an archive, keeping data only for entries whose lowercase name is in keep.

    Entries not kept are cleared, or with remove, removed from the index entirely.
    """
    data = source.read_bytes()
    count, offset, comment = _central_directory(data)
    local = bytearray()
    central = bytearray()
    kept = 0
    for _ in range(count):
        (signature,) = struct.unpack_from("<I", data, offset)
        if signature != _CENTRAL:
            raise ValueError(f"bad central directory entry at {offset:#x}")
        record = bytearray(data[offset:offset + 46])
        name_length, extra_length, comment_length = struct.unpack_from("<HHH", record, 28)
        tail = data[offset + 46:offset + 46 + name_length + extra_length + comment_length]
        offset += 46 + len(tail)
        name = tail[:name_length].decode("latin-1")
        compressed_size, = struct.unpack_from("<I", record, 20)
        header_offset, = struct.unpack_from("<I", record, 42)

        if struct.unpack_from("<I", data, header_offset)[0] != _LOCAL:
            raise ValueError(f"bad local header for {name}")
        local_name_length, local_extra_length = struct.unpack_from("<HH", data, header_offset + 26)
        header = bytearray(data[header_offset:header_offset + 30 + local_name_length + local_extra_length])

        struct.pack_into("<I", record, 42, len(local))
        is_dir = name.endswith("/")
        if is_dir or name.lower() in keep:
            kept += not is_dir
            local += header + data[header_offset + len(header):header_offset + len(header) + compressed_size]
        elif remove:
            continue
        else:
            # Same name, CRC and uncompressed size, no data.
            struct.pack_into("<I", record, 20, 0)
            struct.pack_into("<I", header, 18, 0)
            local += header
        central += record + tail

    if not kept:
        return ArchiveReport(source.name, count, 0, len(data), 0)
    entries = central_count(central)
    eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, entries, entries, len(central), len(local), len(comment))
    out = bytes(local + central + eocd + comment)
    dest.write_bytes(out)
    return ArchiveReport(source.name, count, kept, len(data), len(out))


def central_count(central: bytes) -> int:
    """How many records a central directory holds."""
    count, offset = 0, 0
    while offset < len(central):
        name_length, extra_length, comment_length = struct.unpack_from("<HHH", central, offset + 28)
        offset += 46 + name_length + extra_length + comment_length
        count += 1
    return count


def build_remove(sources: list[Path], dest: Path, keep: set[str]) -> list[ArchiveReport]:
    """Like build_clear, but entries that aren't needed are removed entirely.

    Smaller, but every archive's index changes, so the result only works
    where everyone (the server included) uses the same build.
    """
    dest = dest.resolve()
    if any(s.resolve().parent == dest for s in sources):
        raise ValueError("refusing to write over the source archives")
    dest.mkdir(parents=True, exist_ok=True)
    reports = []
    for source in sorted(sources):
        target = dest / source.name
        report = minify_archive(source, target, keep, remove=True)
        if report.output_size:
            with zipfile.ZipFile(target) as z:
                names = {i.filename.lower() for i in z.infolist() if not i.is_dir()}
                if z.testzip() is not None or not names <= keep:
                    raise ValueError(f"{source.name}: archive is inconsistent after removing entries")
        reports.append(report)
    return reports


def index_signature(archive: Path) -> list[tuple[str, int, int]]:
    """What an archive's index says about its files, in order."""
    with zipfile.ZipFile(archive) as z:
        return [(i.filename, i.CRC, i.file_size) for i in z.infolist()]


def build_clear(sources: list[Path], dest: Path, keep: set[str]) -> list[ArchiveReport]:
    """Clear unneeded data from every source archive into dest, checking each index is unchanged."""
    dest = dest.resolve()
    if any(s.resolve().parent == dest for s in sources):
        raise ValueError("refusing to write over the source archives")
    dest.mkdir(parents=True, exist_ok=True)
    reports = []
    for source in sorted(sources):
        target = dest / source.name
        report = minify_archive(source, target, keep)
        if report.output_size and index_signature(target) != index_signature(source):
            raise ValueError(f"{source.name}: index changed during the build")
        reports.append(report)
    return reports
