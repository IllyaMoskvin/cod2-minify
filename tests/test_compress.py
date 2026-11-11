import random
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

import helpers
from cod2minify.build import METHOD_STORED, METHOD_ZSTD, build_clear, index_signature

try:
    import zstandard
except ImportError:
    zstandard = None


def methods(archive: Path) -> dict[str, tuple[int, int]]:
    """name -> (central directory method, local header method)."""
    data = archive.read_bytes()
    end = data.rfind(b"PK\x05\x06")
    count, = struct.unpack_from("<H", data, end + 10)
    offset, = struct.unpack_from("<I", data, end + 16)
    out = {}
    for _ in range(count):
        method, = struct.unpack_from("<H", data, offset + 10)
        name_length, extra_length, comment_length = struct.unpack_from("<HHH", data, offset + 28)
        header_offset, = struct.unpack_from("<I", data, offset + 42)
        name = data[offset + 46:offset + 46 + name_length].decode()
        local_method, = struct.unpack_from("<H", data, header_offset + 8)
        out[name] = (method, local_method)
        offset += 46 + name_length + extra_length + comment_length
    return out


@unittest.skipIf(zstandard is None, "zstandard isn't installed")
class ZstdBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        src = root / "src"
        src.mkdir()
        text = b"".join(b"materials/wall_%04d\n" % i for i in range(2000))
        self.source = helpers.make_archive(src, "iw_00.iwd", {
            "images/wall.iwi": text,
            "sound/step.wav": text,
            "tiny.cfg": b"x",
            "drop/me.bin": b"y" * 500,
        })
        self.out = root / "out"
        build_clear([self.source], self.out, {"images/wall.iwi", "sound/step.wav", "tiny.cfg"}, profile="zstd")
        self.target = self.out / "iw_00.iwd"

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_is_unchanged(self):
        self.assertEqual(index_signature(self.target), index_signature(self.source))

    def test_compressible_entry_uses_zstd_with_stored_local_header(self):
        self.assertEqual(methods(self.target)["images/wall.iwi"], (METHOD_ZSTD, METHOD_STORED))

    def test_sounds_use_zstd_too(self):
        self.assertEqual(methods(self.target)["sound/step.wav"], (METHOD_ZSTD, METHOD_STORED))

    def test_entry_never_grows_past_its_uncompressed_size(self):
        from cod2minify import build, compress
        # Incompressible, and deflated as many small stored blocks, so zstd
        # beats the deflated size but still comes out larger than the file.
        raw = random.Random(0).randbytes(724)
        deflate = zlib.compressobj(0, zlib.DEFLATED, -15)
        payload = b"".join(deflate.compress(raw[i:i + 16]) + deflate.flush(zlib.Z_FULL_FLUSH) for i in range(0, len(raw), 16))
        payload += deflate.flush()
        self.assertGreater(len(payload), len(compress.zstd_encode(raw)))
        self.assertGreater(len(compress.zstd_encode(raw)), len(raw))
        record, header = bytearray(46), bytearray(30)
        struct.pack_into("<H", record, 10, 8)
        self.assertEqual(build._recompress(record, header, payload, "images/noise.iwi", "zstd"), payload)

    def test_incompressible_entry_is_left_alone(self):
        self.assertNotEqual(methods(self.target)["tiny.cfg"][0], METHOD_ZSTD)

    def test_cleared_entry_stays_cleared(self):
        self.assertNotEqual(methods(self.target)["drop/me.bin"][0], METHOD_ZSTD)


class CandidatesTest(unittest.TestCase):
    def test_lzma_profile(self):
        from cod2minify import compress
        self.assertEqual(compress.candidates("images/wall.iwi", "lzma"), [compress.METHOD_LZMA])
        self.assertEqual(compress.candidates("sound/beep.wav", "lzma"), [compress.METHOD_LZMA])
        self.assertEqual(compress.candidates("sound/music.mp3", "lzma"), [])

    def test_best_profile_sounds(self):
        from cod2minify import compress
        self.assertEqual(compress.candidates("sound/beep.wav", "best"), [compress.METHOD_FLAC_WAV])
        self.assertEqual(compress.candidates("sound/music.mp3", "best"), [])


class CodecRoundTripTest(unittest.TestCase):
    def round_trip(self, method, raw):
        from cod2minify import compress
        encoded = compress.ENCODERS[method](raw)
        self.assertIsNotNone(encoded)
        self.assertEqual(compress.DECODERS[method](encoded, len(raw)), raw)

    def test_lzma(self):
        from cod2minify.compress import METHOD_LZMA
        self.round_trip(METHOD_LZMA, b"".join(b"brush %d\n" % i for i in range(5000)))

    @unittest.skipIf(zstandard is None, "zstandard isn't installed")
    def test_dxt_split(self):
        from cod2minify.compress import METHOD_ZSTD_DXT
        for fmt, block in ((0x0B, 8), (0x0D, 16)):
            header = b"IWi\x06" + bytes([fmt]) + bytes(0x1C - 5)
            body = bytes((i * 7) % 251 for i in range(block * 300 + 3))  # odd tail
            self.round_trip(METHOD_ZSTD_DXT, header + body)

    def test_flac_wav(self):
        try:
            import numpy, soundfile  # noqa: F401
        except ImportError:
            self.skipTest("numpy or soundfile isn't installed")
        from cod2minify.compress import METHOD_FLAC_WAV
        samples = b"".join(struct.pack("<hh", (i * 37) % 2000 - 1000, -i % 300) for i in range(4000))
        fmt = struct.pack("<HHIIHH", 1, 2, 22050, 22050 * 4, 4, 16)
        body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(samples)) + samples + b"LIST\x04\x00\x00\x00abcd"
        self.round_trip(METHOD_FLAC_WAV, b"RIFF" + struct.pack("<I", len(body)) + body)


if __name__ == "__main__":
    unittest.main()
