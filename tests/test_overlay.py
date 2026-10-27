import tempfile
import unittest
from pathlib import Path

import helpers
from cod2minify import overlay, report
from cod2minify.analysis import Analyzer
from cod2minify.roots import add_stock_roots
from cod2minify.vfs import FileSystem


def analyze(main: Path, overlays=()):
    fs = FileSystem.from_directory(main, list(overlays))
    analyzer = Analyzer(fs)
    add_stock_roots(analyzer)
    return fs, analyzer.run()


class OverlayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.main = root / "main"
        self.mod = root / "mod"
        self.main.mkdir()
        self.mod.mkdir()
        helpers.make_archive(self.main, "iw_00.iwd", {
            "soundaliases/a.csv": helpers.ALIAS_HEADER.encode(),
            "maps/mp/mp_stock.d3dbsp": helpers.bsp(["stock_wall"], ""),
            "materials/stock_wall": helpers.material("stock_wall", "phong", [("colorMap", "stock_wall_col")]),
            "images/stock_wall_col.iwi": b"IWi",
            "materials/sp_rock": helpers.material("sp_rock", "phong", [("colorMap", "sp_rock_col")]),
            "images/sp_rock_col.iwi": b"IWi",
            "ui_mp/main.menu": b"menuDef {}",
        })
        helpers.make_archive(self.mod, "mp_custom.iwd", {
            "maps/mp/mp_custom.d3dbsp": helpers.bsp(["stock_wall", "sp_rock", "custom_floor", "missing_mat"], ""),
            "materials/custom_floor": helpers.material("custom_floor", "phong", [("colorMap", "custom_floor_col")]),
            "images/custom_floor_col.iwi": b"IWi",
            "ui_mp/main.menu": b"menuDef { custom }",
        })

    def tearDown(self):
        self.tmp.cleanup()

    def test_overlay_wins(self):
        fs = FileSystem.from_directory(self.main, [self.mod])
        self.assertEqual(fs.resolve("ui_mp/main.menu").archive.name, "mp_custom.iwd")
        self.assertTrue(fs.is_overlay(fs.resolve("ui_mp/main.menu")))
        self.assertEqual(fs.base, [self.main / "iw_00.iwd"])
        fs.close()

    def test_groups(self):
        base_fs, base = analyze(self.main)
        fs, result = analyze(self.main, [self.mod])
        c = overlay.compare(fs, result, set(report.kept_files(base_fs, base)), set(base.unresolved))
        self.assertIn("images/custom_floor_col.iwi", c.provided)
        self.assertIn("images/stock_wall_col.iwi", c.covered)
        self.assertIn("images/sp_rock_col.iwi", c.new)
        self.assertIn("materials/missing_mat", c.unresolved)
        self.assertNotIn("images/sp_rock_col.iwi", set(report.kept_files(base_fs, base)))
        base_fs.close()
        fs.close()


if __name__ == "__main__":
    unittest.main()
