import tempfile
import unittest
from pathlib import Path

import helpers
from cod2minify.build import build_clear
from cod2minify.check import check, cleared_entries


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        src = root / "src"
        src.mkdir()
        source = helpers.make_archive(src, "iw_00.iwd", {"keep/me.txt": b"kept", "drop/me.bin": b"x" * 100})
        self.build = root / "build"
        build_clear([source], self.build / "main", {"keep/me.txt"})
        self.log = root / "console_mp.log"

    def tearDown(self):
        self.tmp.cleanup()

    def write_log(self, *paths):
        lines = [f"FS_FOpenFileRead: {p} (found in 'C:\\Games\\COD2\\main\\iw_00.iwd')\n" for p in paths]
        self.log.write_text("logfile opened\n" + "".join(lines) + "FS_FOpenFileRead: players/active.txt (found in 'C:\\Games\\COD2/main')\n")

    def test_cleared_entries(self):
        self.assertEqual(cleared_entries(self.build), {("iw_00.iwd", "drop/me.bin")})

    def test_clean_log(self):
        self.write_log("keep/me.txt")
        hits, checked = check(self.build, [self.log])
        self.assertEqual(hits, [])
        self.assertEqual(checked, 1)

    def test_cleared_file_opened(self):
        self.write_log("keep/me.txt", "DROP/Me.bin", "drop/me.bin")
        hits, checked = check(self.build, [self.log])
        self.assertEqual([(h.archive, h.name) for h in hits], [("iw_00.iwd", "drop/me.bin")])
        self.assertEqual(checked, 3)


if __name__ == "__main__":
    unittest.main()
