"""Lossless codecs for archive entries, beyond the game's deflate.

The game needs the cod2minify hook to read any of these. Each codec has an
encoder (used by the build) and a decoder (used to verify the build).

Method IDs live in the central directory; the local header always says
"stored", which the hook relies on.

    93   zstd (the zip spec's ID)
    14   LZMA (the zip spec's layout: version, properties size, properties, raw LZMA)
    200  DXT textures: block fields split into separate streams, then zstd
    201  16-bit PCM WAV: everything but the samples kept verbatim, samples as FLAC
"""

from __future__ import annotations

import io
import lzma
import struct

METHOD_ZSTD = 93
METHOD_LZMA = 14
METHOD_ZSTD_DXT = 200
METHOD_FLAC_WAV = 201

DXT_BLOCK = {0x0B: 8, 0x0C: 16, 0x0D: 16}  # IWI format byte -> bytes per 4x4 block
IWI_HEADER = 0x1C


def _need(module: str, extra: str):
    try:
        return __import__(module)
    except ImportError as e:
        raise SystemExit(f"this codec needs the {module} package: python -m pip install -e .[{extra}]") from e


# zstd

_zstd_c = _zstd_d = None


def zstd_encode(raw: bytes) -> bytes:
    global _zstd_c
    if _zstd_c is None:
        _zstd_c = _need("zstandard", "compress").ZstdCompressor(level=19)
    return _zstd_c.compress(raw)


def zstd_decode(data: bytes, size: int) -> bytes:
    global _zstd_d
    if _zstd_d is None:
        _zstd_d = _need("zstandard", "compress").ZstdDecompressor()
    return _zstd_d.decompress(data, max_output_size=size)


# LZMA

def lzma_encode(raw: bytes) -> bytes:
    dict_size = 1 << max(16, min(26, (len(raw) - 1).bit_length()))
    # Game data is mostly 4-byte values (floats, DXT blocks): tell LZMA to
    # model positions within them instead of the previous byte. The decoder
    # reads these from the properties, so the plugin doesn't change.
    lc, lp, pb = 0, 2, 2
    stream = lzma.compress(raw, format=lzma.FORMAT_RAW, filters=[{
        "id": lzma.FILTER_LZMA1, "preset": 9 | lzma.PRESET_EXTREME,
        "dict_size": dict_size, "lc": lc, "lp": lp, "pb": pb,
    }])
    props = bytes([(pb * 5 + lp) * 9 + lc]) + struct.pack("<I", dict_size)
    return bytes([9, 20]) + struct.pack("<H", len(props)) + props + stream


def lzma_decode(data: bytes, size: int) -> bytes:
    props_size, = struct.unpack_from("<H", data, 2)
    props = data[4:4 + props_size]
    lc_lp_pb, dict_size = props[0], struct.unpack_from("<I", props, 1)[0]
    lc, rest = lc_lp_pb % 9, lc_lp_pb // 9
    lp, pb = rest % 5, rest // 5
    d = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[{
        "id": lzma.FILTER_LZMA1, "dict_size": dict_size, "lc": lc, "lp": lp, "pb": pb,
    }])
    return d.decompress(data[4 + props_size:], max_length=size)


# DXT split

def _dxt_fields(block: int) -> list[tuple[int, int]]:
    # DXT1: color endpoints, color indices. DXT3/5: alpha endpoints, alpha
    # indices (or explicit alpha), color endpoints, color indices.
    return [(0, 4), (4, 8)] if block == 8 else [(0, 2), (2, 8), (8, 12), (12, 16)]


def dxt_split(raw: bytes) -> bytes | None:
    """Group each DXT block's fields into separate streams, or None if not DXT."""
    if len(raw) < IWI_HEADER or raw[:3] != b"IWi" or raw[4] not in DXT_BLOCK:
        return None
    np = _need("numpy", "compress")
    block = DXT_BLOCK[raw[4]]
    body = raw[IWI_HEADER:]
    count = len(body) // block
    blocks = np.frombuffer(body, dtype=np.uint8, count=count * block).reshape(count, block)
    streams = b"".join(blocks[:, a:b].tobytes() for a, b in _dxt_fields(block))
    return raw[:IWI_HEADER] + streams + body[count * block:]


def dxt_join(data: bytes) -> bytes:
    np = _need("numpy", "compress")
    block = DXT_BLOCK[data[4]]
    body = data[IWI_HEADER:]
    count = len(body) // block
    out = np.empty((count, block), dtype=np.uint8)
    offset = 0
    for a, b in _dxt_fields(block):
        width = b - a
        out[:, a:b] = np.frombuffer(body, dtype=np.uint8, count=count * width, offset=offset).reshape(count, width)
        offset += count * width
    return data[:IWI_HEADER] + out.tobytes() + body[offset:]


def zstd_dxt_encode(raw: bytes) -> bytes | None:
    split = dxt_split(raw)
    return None if split is None else zstd_encode(split)


def zstd_dxt_decode(data: bytes, size: int) -> bytes:
    return dxt_join(zstd_decode(data, size))


# FLAC for WAV

def _wav_samples(raw: bytes) -> tuple[int, int, int, int] | None:
    """(channels, rate, data start, data length) for 16-bit PCM WAV, else None."""
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        return None
    offset, fmt = 12, None
    while offset + 8 <= len(raw):
        chunk, length = raw[offset:offset + 4], struct.unpack_from("<I", raw, offset + 4)[0]
        if chunk == b"fmt ":
            fmt = struct.unpack_from("<HHIIHH", raw, offset + 8)
        elif chunk == b"data":
            if not fmt or fmt[0] != 1 or fmt[5] != 16 or fmt[1] not in (1, 2):
                return None
            start = offset + 8
            length = min(length, len(raw) - start) // (2 * fmt[1]) * (2 * fmt[1])
            return fmt[1], fmt[2], start, length
        offset += 8 + length + (length & 1)
    return None


def flac_wav_encode(raw: bytes) -> bytes | None:
    found = _wav_samples(raw)
    if not found:
        return None
    sf = _need("soundfile", "compress")
    np = _need("numpy", "compress")
    channels, rate, start, length = found
    if length == 0 or rate > 655350:
        return None
    samples = np.frombuffer(raw, dtype="<i2", count=length // 2, offset=start).reshape(-1, channels)
    out = io.BytesIO()
    sf.write(out, samples, rate, format="FLAC", subtype="PCM_16", compression_level=1.0)
    prefix, suffix = raw[:start], raw[start + length:]
    return struct.pack("<I", len(prefix)) + prefix + struct.pack("<I", len(suffix)) + suffix + out.getvalue()


def flac_wav_decode(data: bytes, size: int) -> bytes:
    sf = _need("soundfile", "compress")
    prefix_length, = struct.unpack_from("<I", data, 0)
    prefix = data[4:4 + prefix_length]
    offset = 4 + prefix_length
    suffix_length, = struct.unpack_from("<I", data, offset)
    suffix = data[offset + 4:offset + 4 + suffix_length]
    samples, _ = sf.read(io.BytesIO(data[offset + 4 + suffix_length:]), dtype="int16", always_2d=True)
    return prefix + samples.astype("<i2").tobytes() + suffix


ENCODERS = {
    METHOD_ZSTD: zstd_encode,
    METHOD_LZMA: lzma_encode,
    METHOD_ZSTD_DXT: zstd_dxt_encode,
    METHOD_FLAC_WAV: flac_wav_encode,
}

DECODERS = {
    METHOD_ZSTD: zstd_decode,
    METHOD_LZMA: lzma_decode,
    METHOD_ZSTD_DXT: zstd_dxt_decode,
    METHOD_FLAC_WAV: flac_wav_decode,
}


def candidates(name: str, profile: str) -> list[int]:
    """Methods worth trying for an entry, by its name."""
    n = name.lower()
    if profile == "zstd":
        return [METHOD_ZSTD]
    if profile == "lzma":
        if n.startswith("sound/"):
            return [METHOD_LZMA] if n.endswith(".wav") else []
        return [METHOD_LZMA]
    if n.startswith("sound/"):
        return [METHOD_FLAC_WAV] if n.endswith(".wav") else []
    if n.endswith(".d3dbsp"):
        return [METHOD_LZMA, METHOD_ZSTD]
    if n.endswith(".iwi"):
        return [METHOD_ZSTD_DXT, METHOD_ZSTD]
    return [METHOD_ZSTD]


def memory_estimate(name: str, size: int, profile: str) -> int:
    """Rough peak memory to try an entry's candidate codecs, by its uncompressed size, for scheduling."""
    estimate = 0
    for method in candidates(name, profile):
        if method == METHOD_LZMA:
            dict_size = 1 << max(16, min(26, (size - 1).bit_length()))
            cost = 10 * dict_size + 2 * size  # the match finder's tables and the dictionary
        elif method == METHOD_FLAC_WAV:
            cost = 12 * size  # the samples as arrays
        else:  # zstd at level 19, with or without splitting DXT blocks
            cost = min(100 << 20, 8 * size) + 4 * size
        estimate = max(estimate, cost)  # candidates run one after another
    return estimate
