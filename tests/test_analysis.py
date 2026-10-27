import tempfile
import unittest
from pathlib import Path

import helpers
from cod2minify.aliases import AliasRow, AliasTable
from cod2minify.analysis import ALIAS, Analyzer
from cod2minify.roots import add_stock_roots
from cod2minify.vfs import FileSystem


class LoadspecTest(unittest.TestCase):
    def row(self, loadspec="", streamed=False):
        return AliasRow("a", "sound/a.wav", streamed, tuple(loadspec.split()), "", "t.csv")

    def test_blank_loads_everywhere(self):
        self.assertTrue(self.row().loaded_on("mp_toujane"))

    def test_named_maps(self):
        self.assertTrue(self.row("toujane all_mp").loaded_on("mp_toujane"))
        self.assertFalse(self.row("toujane eldaba").loaded_on("mp_toujane"))

    def test_leading_bang_negates_the_whole_list(self):
        r = self.row("!duhoc_assault duhoc_town trainyard")
        self.assertTrue(r.loaded_on("mp_toujane"))
        self.assertFalse(r.loaded_on("trainyard"))

    def test_streamed_never_loads(self):
        self.assertFalse(self.row(streamed=True).loaded_on("mp_toujane"))


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        aliases = helpers.ALIAS_HEADER + "".join([
            helpers.alias_row("mouse_over", "misc/mouse.wav"),
            helpers.alias_row("music_menu", "music/menu.mp3", "streamed", "menu"),
            helpers.alias_row("weap_fire", "weapons/fire.wav", "", "!eldaba", "weap_fire_far"),
            helpers.alias_row("weap_fire_far", "weapons/fire_far.wav", "streamed"),
            helpers.alias_row("sp_only", "misc/sp.wav", "", "eldaba"),
            helpers.alias_row("step_run_dirt", "step/dirt.wav", "", "eldaba"),
        ])
        helpers.make_archive(d, "iw_00.iwd", {
            "soundaliases/test.csv": aliases.encode(),
            "ui_mp/main.menu": b'menuDef { background "main_back" soundloop "music_menu" itemDef { play "mouse_over"; } }',
            "materials/main_back": helpers.material("main_back", "2d", [("colorMap", "main_back")]),
            "images/main_back.iwi": b"IWi",
            "images/hud_rifle.iwi": b"IWi",
            "images/compass_flag_british.iwi": b"IWi",
            "images/unused.iwi": b"IWi",
            "weapons/mp/rifle_mp": b"WEAPONFILE\\worldModel\\weapon_rifle\\hudIcon\\hud_rifle\\fireSound\\weap_fire",
            "xmodel/weapon_rifle": helpers.xmodel(["weapon_rifle_lod0"], [["mtl_rifle"]]),
            "xmodelsurfs/weapon_rifle_lod0": b"",
            "xmodelparts/weapon_rifle_lod0": b"",
            "materials/mtl_rifle": helpers.material("mtl_rifle", "phong", [("colorMap", "rifle_col")]),
            "images/rifle_col.iwi": b"IWi",
            "maps/mp/mp_test.d3dbsp": helpers.bsp(["wall"], '{\n"classname" "misc_model"\n"model" "xmodel/crate"\n}\n'),
            "maps/mp/mp_test.gsc": b'main()\n{\n\tmaps\\mp\\_load::main();\n\tlevel.flag = "compass_flag_" + game["allies"];\n}\n',
            "maps/mp/_load.gsc": b"main() {}\n",
            "materials/wall": helpers.material("wall", "phong", [("colorMap", "wall_col")]),
            "images/wall_col.iwi": b"IWi",
            "xmodel/crate": helpers.xmodel(["crate0"], [["wall"]]),
            "xmodelsurfs/crate0": b"",
            "xmodelparts/crate0": b"",
            "sound/misc/mouse.wav": b"RIFF",
            "sound/music/menu.mp3": b"ID3",
            "sound/weapons/fire.wav": b"RIFF",
            "sound/weapons/fire_far.wav": b"RIFF",
            "sound/misc/sp.wav": b"RIFF",
            "sound/step/dirt.wav": b"RIFF",
        })
        (d / "CoD2MP_s.exe").write_bytes(b"\0step_run\0")
        self.fs = FileSystem.from_directory(d)
        self.analyzer = Analyzer(self.fs, AliasTable(self.fs))
        add_stock_roots(self.analyzer, [d / "CoD2MP_s.exe"])
        self.result = self.analyzer.run()
        self.kept = set(self.result.keep)

    def tearDown(self):
        self.fs.close()
        self.tmp.cleanup()

    def test_menu_references(self):
        self.assertIn("images/main_back.iwi", self.kept)
        self.assertIn("sound/music/menu.mp3", self.kept)
        self.assertIn("sound/misc/mouse.wav", self.kept)

    def test_weapon_chain(self):
        for name in ("xmodel/weapon_rifle", "xmodelsurfs/weapon_rifle_lod0", "xmodelparts/weapon_rifle_lod0",
                     "materials/mtl_rifle", "images/rifle_col.iwi", "images/hud_rifle.iwi",
                     "sound/weapons/fire.wav", "sound/weapons/fire_far.wav"):
            self.assertIn(name, self.kept, name)

    def test_map_chain(self):
        for name in ("maps/mp/_load.gsc", "materials/wall", "images/wall_col.iwi", "xmodel/crate", "xmodelsurfs/crate0"):
            self.assertIn(name, self.kept, name)

    def test_runtime_names_expand_over_teams(self):
        self.assertIn("images/compass_flag_british.iwi", self.kept)

    def test_engine_surface_aliases(self):
        self.assertIn(ALIAS + "step_run_dirt", self.kept)

    def test_unreferenced_is_dropped(self):
        self.assertNotIn("images/unused.iwi", self.kept)
        self.assertNotIn("sound/misc/sp.wav", self.kept)

    def test_reason_chain(self):
        chain = self.result.chain("images/rifle_col.iwi")
        self.assertEqual(chain[0], "weapons/mp/rifle_mp")
        self.assertEqual(chain[-1], "images/rifle_col.iwi")


if __name__ == "__main__":
    unittest.main()
