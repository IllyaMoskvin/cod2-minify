import struct
import tempfile
import unittest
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
        build_clear([self.source], self.out, {"images/wall.iwi", "sound/step.wav", "tiny.cfg"}, compress="zstd")
        self.target = self.out / "iw_00.iwd"

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_is_unchanged(self):
        self.assertEqual(index_signature(self.target), index_signature(self.source))

    def test_compressible_entry_uses_zstd_with_stored_local_header(self):
        self.assertEqual(methods(self.target)["images/wall.iwi"], (METHOD_ZSTD, METHOD_STORED))

    def test_sounds_and_incompressible_entries_are_left_alone(self):
        m = methods(self.target)
        self.assertNotEqual(m["sound/step.wav"][0], METHOD_ZSTD)
        self.assertNotEqual(m["tiny.cfg"][0], METHOD_ZSTD)

    def test_cleared_entry_stays_cleared(self):
        self.assertNotEqual(methods(self.target)["drop/me.bin"][0], METHOD_ZSTD)


if __name__ == "__main__":
    unittest.main()
