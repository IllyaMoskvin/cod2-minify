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
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

Modify = Callable[[str, bytes], "bytes | None"]

from cod2minify import compress
from cod2minify.compress import METHOD_ZSTD  # noqa: F401 (re-exported for callers)

_EOCD = b"PK\x05\x06"
_CENTRAL = 0x02014B50
_LOCAL = 0x04034B50
METHOD_STORED = 0
METHOD_DEFLATE = 8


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


def _recompress(record: bytearray, header: bytearray, payload: bytes, name: str, profile: str, flac_ok: bool) -> bytes:
    """Recompress one entry with whichever codec makes it smallest, if any.

    The central directory gets the codec's method; the local header says
    "stored", which the hook relies on. CRC and uncompressed size don't
    change, so neither does the archive's checksum.
    """
    method, = struct.unpack_from("<H", record, 10)
    flags, = struct.unpack_from("<H", record, 8)
    if flags & 0x08 or method not in (METHOD_STORED, METHOD_DEFLATE):
        return payload  # sizes in a data descriptor, or an unknown method: leave it alone
    tries = compress.candidates(name, flac_ok, profile)
    if not tries:
        return payload
    raw = zlib.decompress(payload, -15) if method == METHOD_DEFLATE else payload
    best_method, best = None, payload
    for candidate in tries:
        encoded = compress.ENCODERS[candidate](raw)
        if encoded is not None and len(encoded) < len(best):
            best_method, best = candidate, encoded
    if best_method is None:
        return payload
    struct.pack_into("<H", record, 10, best_method)
    struct.pack_into("<I", record, 20, len(best))
    struct.pack_into("<H", header, 8, METHOD_STORED)
    struct.pack_into("<I", header, 18, len(best))
    return best


def _modify(record: bytearray, header: bytearray, payload: bytes, name: str, modify: Modify) -> bytes:
    """Apply a lossy change to one entry, storing the result with deflate."""
    method, = struct.unpack_from("<H", record, 10)
    flags, = struct.unpack_from("<H", record, 8)
    if flags & 0x08 or method not in (METHOD_STORED, METHOD_DEFLATE):
        return payload
    raw = zlib.decompress(payload, -15) if method == METHOD_DEFLATE else payload
    changed = modify(name.lower(), raw)
    if changed is None:
        return payload
    deflate = zlib.compressobj(9, zlib.DEFLATED, -15)
    payload = deflate.compress(changed) + deflate.flush()
    crc = zlib.crc32(changed)
    struct.pack_into("<HHHIII", record, 10, METHOD_DEFLATE, *struct.unpack_from("<HH", record, 12), crc, len(payload), len(changed))
    struct.pack_into("<HHHIII", header, 8, METHOD_DEFLATE, *struct.unpack_from("<HH", header, 10), crc, len(payload), len(changed))
    return payload


def minify_archive(source: Path, dest: Path, keep: set[str], remove: bool = False,
                   profile: str | None = None, flac_files: frozenset[str] = frozenset(),
                   modify: Modify | None = None) -> ArchiveReport:
    """Copy an archive, keeping data only for entries whose lowercase name is in keep.

    Entries not kept are cleared, or with remove, removed from the index
    entirely. With a compression profile ("zstd" or "best"), kept entries are
    recompressed where that's smaller (the game needs the cod2minify hook to
    read them). flac_files lists sounds that are never streamed. modify
    makes lossy changes to kept entries first (see the modify module).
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
            payload = data[header_offset + len(header):header_offset + len(header) + compressed_size]
            if modify and not is_dir:
                payload = _modify(record, header, payload, name, modify)
            if profile and not is_dir:
                payload = _recompress(record, header, payload, name, profile, name.lower() in flac_files)
            local += header + payload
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


def verify_compressed(archive: Path) -> int:
    """Decode every recompressed entry and check it against its CRC. Returns how many were checked."""
    data = archive.read_bytes()
    count, offset, _ = _central_directory(data)
    checked = 0
    for _ in range(count):
        method, = struct.unpack_from("<H", data, offset + 10)
        crc, compressed_size, size = struct.unpack_from("<III", data, offset + 16)
        name_length, extra_length, comment_length = struct.unpack_from("<HHH", data, offset + 28)
        header_offset, = struct.unpack_from("<I", data, offset + 42)
        name = data[offset + 46:offset + 46 + name_length].decode("latin-1")
        offset += 46 + name_length + extra_length + comment_length
        if method not in compress.DECODERS:
            continue
        local_name_length, local_extra_length = struct.unpack_from("<HH", data, header_offset + 26)
        start = header_offset + 30 + local_name_length + local_extra_length
        raw = compress.DECODERS[method](data[start:start + compressed_size], size)
        if len(raw) != size or zlib.crc32(raw) != crc:
            raise ValueError(f"{archive.name}: {name} doesn't decode to its original contents")
        checked += 1
    return checked


def build_clear(sources: list[Path], dest: Path, keep: set[str], profile: str | None = None,
                flac_files: frozenset[str] = frozenset(), modify: Modify | None = None) -> list[ArchiveReport]:
    """Clear unneeded data from every source archive into dest, checking each index is unchanged.

    With a compression profile, kept entries are recompressed too, and each
    one is checked to decode to its original contents. With modify, kept
    entries may change, so only the names and their order are checked.
    """
    dest = dest.resolve()
    if any(s.resolve().parent == dest for s in sources):
        raise ValueError("refusing to write over the source archives")
    dest.mkdir(parents=True, exist_ok=True)
    reports = []
    for source in sorted(sources):
        target = dest / source.name
        report = minify_archive(source, target, keep, profile=profile, flac_files=flac_files, modify=modify)
        if report.output_size:
            fields = (lambda sig: [n for n, _, _ in sig]) if modify else (lambda sig: sig)
            if fields(index_signature(target)) != fields(index_signature(source)):
                raise ValueError(f"{source.name}: index changed during the build")
            if profile:
                verify_compressed(target)
        reports.append(report)
    return reports
