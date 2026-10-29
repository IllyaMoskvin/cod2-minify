import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

import helpers
from cod2minify.build import build_clear, build_remove, index_signature


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.src = root / "src"
        self.out = root / "out"
        self.src.mkdir()
        self.big = b"x" * 5000
        self.a = helpers.make_archive(self.src, "iw_00.iwd", {"keep/me.txt": b"kept", "drop/me.bin": self.big, "keep/too.txt": b"also"})
        self.b = helpers.make_archive(self.src, "iw_01.iwd", {"drop/all.bin": self.big})
        self.reports = build_clear([self.a, self.b], self.out, {"keep/me.txt", "keep/too.txt"})

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_is_unchanged(self):
        self.assertEqual(index_signature(self.out / "iw_00.iwd"), index_signature(self.a))

    def test_kept_data_is_intact(self):
        with zipfile.ZipFile(self.out / "iw_00.iwd") as z:
            self.assertEqual(z.read("keep/me.txt"), b"kept")
            self.assertEqual(z.read("keep/too.txt"), b"also")
            info = z.getinfo("drop/me.bin")
            self.assertEqual(info.compress_size, 0)
            self.assertEqual(info.CRC, zlib.crc32(self.big))
            self.assertEqual(info.file_size, len(self.big))

    def test_smaller(self):
        report = {r.name: r for r in self.reports}["iw_00.iwd"]
        self.assertLess(report.output_size, report.source_size)
        self.assertEqual(report.kept, 2)

    def test_archive_with_nothing_kept_is_deleted(self):
        self.assertFalse((self.out / "iw_01.iwd").exists())
        self.assertEqual({r.name: r for r in self.reports}["iw_01.iwd"].output_size, 0)

    def test_refuses_to_overwrite_sources(self):
        with self.assertRaises(ValueError):
            build_clear([self.a], self.src, set())

    def test_remove_mode_removes_entries(self):
        out = Path(self.tmp.name) / "removed"
        build_remove([self.a, self.b], out, {"keep/me.txt", "keep/too.txt"})
        with zipfile.ZipFile(out / "iw_00.iwd") as z:
            self.assertEqual(sorted(z.namelist()), ["keep/me.txt", "keep/too.txt"])
            self.assertIsNone(z.testzip())
        self.assertFalse((out / "iw_01.iwd").exists())


if __name__ == "__main__":
    unittest.main()
