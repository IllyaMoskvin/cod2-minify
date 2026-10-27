import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from cod2minify.vfs import FileSystem, priority  # noqa: E402


def make_archive(directory: Path, name: str, files: dict[str, bytes]) -> Path:
    path = directory / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for filename, data in files.items():
            z.writestr(filename, data)
    return path


class PriorityTest(unittest.TestCase):
    def test_localized_sorts_first(self):
        names = ["iw_15.iwd", "localized_english_iw10.iwd", "iw_06.iwd"]
        ordered = sorted((Path(n) for n in names), key=priority)
        self.assertEqual([p.name for p in ordered], ["localized_english_iw10.iwd", "iw_06.iwd", "iw_15.iwd"])


class FileSystemTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        make_archive(self.dir, "iw_06.iwd", {"ui_mp/main.menu": b"old", "images/a.iwi": b"a"})
        make_archive(self.dir, "iw_15.iwd", {"ui_mp/main.menu": b"new"})
        make_archive(self.dir, "localized_english_iw10.iwd", {"images/A.iwi": b"localized", "localizedstrings/x.str": b"x"})
        (self.dir / "notes.txt").write_text("not an archive")
        self.fs = FileSystem.from_directory(self.dir)

    def tearDown(self):
        self.tmp.cleanup()

    def test_later_archive_wins(self):
        self.assertEqual(self.fs.resolve("ui_mp/main.menu").archive.name, "iw_15.iwd")
        self.assertEqual([e.archive.name for e in self.fs.shadowed("ui_mp/main.menu")], ["iw_06.iwd"])

    def test_iw_beats_localized(self):
        entry = self.fs.resolve("images/a.iwi")
        self.assertEqual(entry.archive.name, "iw_06.iwd")
        self.assertEqual(entry.name, "images/a.iwi")

    def test_case_insensitive(self):
        self.assertIn("UI_MP/Main.MENU", self.fs)
        self.assertEqual(self.fs.resolve("LOCALIZEDSTRINGS/X.STR").archive.name, "localized_english_iw10.iwd")

    def test_missing(self):
        self.assertIsNone(self.fs.resolve("nope"))
        self.assertEqual(self.fs.shadowed("nope"), [])

    def test_counts(self):
        self.assertEqual(len(self.fs.archives), 3)
        self.assertEqual(len(self.fs), 3)
        self.assertEqual(set(self.fs.duplicates()), {"ui_mp/main.menu", "images/a.iwi"})

    def test_crc_matches_data(self):
        import zlib
        self.assertEqual(self.fs.resolve("ui_mp/main.menu").crc, zlib.crc32(b"new"))


if __name__ == "__main__":
    unittest.main()
