import unittest

import helpers
from cod2minify.formats import FormatError, read_bsp, read_light, read_material, read_xmodel


class MaterialTest(unittest.TestCase):
    def test_images_and_techset(self):
        data = helpers.material("wall", "phong_replace", [("colorMap", "wall_col"), ("normalMap", "~wall_nml"), ("specularMap", "$identitynormalmap")])
        m = read_material(data)
        self.assertEqual(m.name, "wall")
        self.assertEqual(m.techset, "phong_replace")
        self.assertEqual(m.images, ["wall_col", "~wall_nml"])  # built-ins and duplicates dropped

    def test_too_short(self):
        with self.assertRaises(FormatError):
            read_material(b"\0" * 8)


class XModelTest(unittest.TestCase):
    def test_lods_and_materials(self):
        data = helpers.xmodel(["crate_high", "crate_low"], [["mtl_crate", "mtl_crate_trim"], ["mtl_crate"]])
        x = read_xmodel(data)
        self.assertEqual(x.lods, ["crate_high", "crate_low"])
        self.assertEqual(x.materials, ["mtl_crate", "mtl_crate_trim"])

    def test_collision_surfaces_are_skipped(self):
        data = helpers.xmodel(["barrel"], [["mtl_barrel"]], collision_triangles=[3, 1])
        self.assertEqual(read_xmodel(data).materials, ["mtl_barrel"])

    def test_wrong_version(self):
        with self.assertRaises(FormatError):
            read_xmodel(b"\x13\x00" + bytes(64))


class BspTest(unittest.TestCase):
    def test_materials_and_entities(self):
        entities = '{\n"classname" "worldspawn"\n}\n{\n"model" "xmodel/crate"\n"classname" "misc_model"\n}\n'
        b = read_bsp(helpers.bsp(["sky_day", "wall", "wall"], entities))
        self.assertEqual(b.materials, ["sky_day", "wall"])
        self.assertEqual(b.entities[1], {"model": "xmodel/crate", "classname": "misc_model"})

    def test_not_a_bsp(self):
        with self.assertRaises(FormatError):
            read_bsp(b"PK\x03\x04" + bytes(400))


class LightTest(unittest.TestCase):
    def test_falloff_image(self):
        self.assertEqual(read_light(b"\x020\x000falloff_linear\x00"), "falloff_linear")


if __name__ == "__main__":
    unittest.main()
