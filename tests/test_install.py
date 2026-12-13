import argparse
import contextlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

import helpers
from cod2minify import cli, install


def game(root: Path) -> Path:
    """A small installation: the game's files, what a build leaves behind, and one archive."""
    root.mkdir()
    for name in ("CoD2MP_s.exe", "gfx_d3d_mp_x86_s.dll", "mss32.dll", "cod.bmp", "codlogo.bmp", "localization.txt",
                 "CoD2SP_s.exe", "gfx_d3d_x86_s.dll", "version.inf", "cod2patch.ini", "ddraw.dll"):
        (root / name).write_bytes(b"x")
    for folder in ("miles", "pb", "Docs"):
        (root / folder).mkdir()
        (root / folder / "file").write_bytes(b"x")
    main = root / "main"
    main.mkdir()
    helpers.make_archive(main, "iw_00.iwd", {
        "soundaliases/a.csv": helpers.ALIAS_HEADER.encode(),
        "ui_mp/main.menu": b"menuDef {}",
        "sp/only.txt": b"x" * 1000,
    })
    (main / "console_mp.log").write_bytes(b"")
    (main / "players").mkdir()
    return root


def build(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["build", *args])
    return code, out.getvalue(), err.getvalue()


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.game = game(self.root / "COD2")
        self.out = self.root / "minified"

    def tearDown(self):
        self.tmp.cleanup()

    def files(self, path: Path) -> set[str]:
        return {p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file()}

    def test_copies_only_what_multiplayer_runs_on(self):
        code, out, _ = build("-i", str(self.game), "-o", str(self.out), "--compress", "none")
        self.assertEqual(code, 0)
        self.assertEqual(self.files(self.out), {
            "CoD2MP_s.exe", "gfx_d3d_mp_x86_s.dll", "mss32.dll", "cod.bmp", "codlogo.bmp", "localization.txt",
            "miles/file", "main/iw_00.iwd", "cod2minify.ini",
        })
        self.assertIn("preset=lossless", (self.out / "cod2minify.ini").read_text())
        self.assertIn("not copied: cod2patch.ini, CoD2SP_s.exe, ddraw.dll, Docs/, gfx_d3d_x86_s.dll, pb/, version.inf", out)
        self.assertIn("main/console_mp.log, main/players/", out)
        self.assertFalse(install.staging_for(self.out.resolve()).exists())

    def test_installs_the_hook_when_the_build_needs_it(self):
        hook = self.root / "cod2minify.asi"
        hook.write_bytes(b"hook")
        self.assertEqual(build("-i", str(self.game), "-o", str(self.out), "--hook", str(hook))[0], 0)
        self.assertEqual((self.out / "cod2minify.asi").read_bytes(), b"hook")

    def test_a_missing_hook_stops_the_build_before_it_starts(self):
        code, _, err = build("-i", str(self.game), "-o", str(self.out), "--hook", str(self.root / "missing.asi"))
        self.assertEqual(code, 2)
        self.assertIn("needs cod2minify.asi", err)
        self.assertFalse(self.out.exists())

    def test_replaces_only_a_previous_build(self):
        self.assertEqual(build("-i", str(self.game), "-o", str(self.out), "--compress", "none")[0], 0)
        code, _, err = build("-i", str(self.game), "-o", str(self.out), "--compress", "none")
        self.assertEqual(code, 2)
        self.assertIn("--replace", err)
        (self.out / "stale").write_bytes(b"x")
        self.assertEqual(build("-i", str(self.game), "-o", str(self.out), "--compress", "none", "--replace")[0], 0)
        self.assertFalse((self.out / "stale").exists())

    def test_refuses_to_replace_anything_else(self):
        other = self.root / "documents"
        other.mkdir()
        (other / "thesis.doc").write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "isn't a cod2minify build"):
            install.prepare(self.game, other, replace=True)
        self.assertTrue((other / "thesis.doc").exists())

    def test_refuses_folders_inside_each_other(self):
        for dest in (self.game, self.game / "minified", self.root):
            with self.assertRaisesRegex(ValueError, "inside"):
                install.prepare(self.game, dest, replace=True)

    def test_needs_an_installation(self):
        with self.assertRaisesRegex(ValueError, "isn't a Call of Duty 2 installation"):
            install.prepare(self.game / "main", self.out)

    def test_recognizes_stock_archives(self):
        for name in ("iw_00.iwd", "IW_15.IWD", "localized_english_iw11.iwd", "localized_french_iw03.iwd"):
            self.assertTrue(install.is_stock_archive(Path(name)), name)
        for name in ("zzz_shotmod.iwd", "mp_borisovka.iwd", "iw_00_fix.iwd"):
            self.assertFalse(install.is_stock_archive(Path(name)), name)

    def test_crispy_launcher_lists_the_settings(self):
        text = install.launcher_text()
        self.assertIn("+set r_textureMode anisotropic ^\r\n", text)
        self.assertTrue(text.endswith("  %*\r\n"))


def stock_with_sp_rock(main: Path) -> None:
    """A stock archive with a material that no stock map uses."""
    helpers.make_archive(main, "iw_01.iwd", {
        "materials/sp_rock": helpers.material("sp_rock", "phong", [("colorMap", "sp_rock_col")]),
        "images/sp_rock_col.iwi": b"IWi" + bytes(1000),
    })


def custom_map(folder: Path, name: str) -> Path:
    """An archive with a map that uses the stock sp_rock material."""
    return helpers.make_archive(folder, name, {"maps/mp/mp_custom.d3dbsp": helpers.bsp(["sp_rock"], "")})


def kept(archive: Path, name: str) -> bool:
    if not archive.exists():
        return False  # nothing in it was kept
    with zipfile.ZipFile(archive) as z:
        return z.getinfo(name).compress_size > 0


class ModTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.game = game(self.root / "COD2")
        stock_with_sp_rock(self.game / "main")
        self.out = self.root / "minified"

    def tearDown(self):
        self.tmp.cleanup()

    def test_stock_data_follows_custom_archives_in_main(self):
        self.assertEqual(build("-i", str(self.game), "-o", str(self.out), "--compress", "none")[0], 0)
        self.assertFalse(kept(self.out / "main" / "iw_01.iwd", "images/sp_rock_col.iwi"))
        custom = custom_map(self.game / "main", "zzz_custom.iwd")
        self.assertEqual(build("-i", str(self.game), "-o", str(self.out), "--compress", "none", "--replace")[0], 0)
        self.assertTrue(kept(self.out / "main" / "iw_01.iwd", "images/sp_rock_col.iwi"))
        self.assertEqual((self.out / "main" / "zzz_custom.iwd").read_bytes(), custom.read_bytes())

    def test_lossless_copies_mods_as_they_are(self):
        mod = self.game / "meow"
        mod.mkdir()
        archive = custom_map(mod, "mp_custom.iwd")
        (mod / "meow.cfg").write_bytes(b"x")
        (mod / "console_mp.log").write_bytes(b"x")
        other = self.game / "other"
        other.mkdir()
        custom_map(other, "other.iwd")
        code, out, _ = build("-i", str(self.game), "-o", str(self.out), "--compress", "none", "--mod", "meow")
        self.assertEqual(code, 0)
        self.assertTrue(kept(self.out / "main" / "iw_01.iwd", "images/sp_rock_col.iwi"))
        self.assertEqual((self.out / "meow" / "mp_custom.iwd").read_bytes(), archive.read_bytes())
        self.assertTrue((self.out / "meow" / "meow.cfg").exists())
        self.assertFalse((self.out / "meow" / "console_mp.log").exists())
        self.assertFalse((self.out / "other").exists())
        self.assertIn("--mod other", out)

    def test_needs_the_mod_folder(self):
        code, _, err = build("-i", str(self.game), "-o", str(self.out), "--mod", "missing")
        self.assertEqual(code, 2)
        self.assertIn("no mod folder missing", err)


class PresetTest(unittest.TestCase):
    def options(self, **overrides):
        args = argparse.Namespace(preset="lossless", compress=None, texel_density=None, mode="clear")
        vars(args).update(overrides)
        return cli.build_options(args)

    def test_defaults(self):
        self.assertEqual(self.options(), ("zstd", False, None))
        self.assertEqual(self.options(preset="crispy"), ("best", True, 2.0))

    def test_overrides(self):
        self.assertEqual(self.options(compress="none"), (None, False, None))
        self.assertEqual(self.options(preset="crispy", compress="lzma", texel_density=1.0), ("lzma", True, 1.0))
        self.assertEqual(self.options(compress="none", mode="remove"), (None, False, None))

    def test_refuses_options_that_dont_apply(self):
        with self.assertRaises(ValueError):
            self.options(texel_density=1.0)
        with self.assertRaises(ValueError):
            self.options(mode="remove")


if __name__ == "__main__":
    unittest.main()
