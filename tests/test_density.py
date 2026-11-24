import collections
import struct
import unittest

try:
    import numpy as np
    from cod2minify import density
except ImportError:
    np = None


def surfaces(corners, coords) -> bytes:
    """A rigid xmodelsurfs file with one triangle."""
    out = struct.pack("<HH", 20, 1) + struct.pack("<BHHh", 0, 3, 1, 0)
    for (x, y, z), (s, t) in zip(corners, coords):
        out += struct.pack("<3f", 0, 0, 1) + b"\xff" * 4 + struct.pack("<2f", s, t) + bytes(24) + struct.pack("<3f", x, y, z)
    return out + struct.pack("<3H", 0, 1, 2)


def bsp(entities: str) -> bytes:
    """A map with no materials and these entities."""
    text = entities.encode() + b"\0"
    lumps = [(0, 0)] * 39
    lumps[37] = (len(text), 8 + 8 * 39)
    return b"IBSP" + struct.pack("<I", 4) + b"".join(struct.pack("<II", *lump) for lump in lumps) + text


@unittest.skipIf(np is None, "numpy isn't installed")
class DensityTest(unittest.TestCase):
    def test_density_is_texture_units_per_world_unit(self):
        samples = density.Samples()
        corners = np.array([[[0, 0, 0], [128, 0, 0], [0, 128, 0]]])
        samples.add("wall", corners, np.array([[[0, 0], [1, 0], [0, 1]]]))
        self.assertAlmostEqual(samples.medians()["wall"], 1 / 128)

    def test_reads_rigid_surfaces(self):
        data = surfaces([(0, 0, 0), (64, 0, 0), (0, 64, 0)], [(0, 0), (0.5, 0), (0, 0.5)])
        [(coords, positions, bones, triangles)] = density.read_surfaces(data)
        self.assertEqual(positions[1].tolist(), [64, 0, 0])
        self.assertEqual(coords[2].tolist(), [0, 0.5])
        self.assertEqual(triangles.tolist(), [[0, 1, 2]])

    def test_plan_halves_to_the_target(self):
        # 512 px repeating every 128 units is 4 texels per unit.
        sizes = {"images/wall.iwi": (512, 512), "images/ground.iwi": (1024, 1024)}
        maps = {"images/wall.iwi": ["wall"], "images/ground.iwi": ["ground"]}
        plan = density.plan_sizes({"wall": 1 / 128, "ground": 1 / 2048}, maps, sizes, 1.0)
        self.assertEqual(plan, {"images/wall.iwi": 128, "images/ground.iwi": 1024})

    def test_plan_rounds_to_the_nearest_power_of_two(self):
        # 512 px at 1.5 texels per unit: 256 px gives 0.75, closer than 1.5. At 1.3, 0.65 is further.
        sizes = {"images/a.iwi": (512, 512), "images/b.iwi": (512, 512)}
        maps = {"images/a.iwi": ["a"], "images/b.iwi": ["b"]}
        plan = density.plan_sizes({"a": 1.5 / 512, "b": 1.3 / 512}, maps, sizes, 1.0)
        self.assertEqual(plan, {"images/a.iwi": 256, "images/b.iwi": 512})

    def test_shared_textures_follow_their_least_dense_use(self):
        # The crate maps it at half the wine crate's density: only 512 px gives it 1 texel per unit.
        sizes = {"images/crates.iwi": (512, 512)}
        plan = density.plan_sizes({"wine": 2 / 512, "crate": 1 / 512}, {"images/crates.iwi": ["wine", "crate"]},
                                  sizes, 1.0)
        self.assertEqual(plan, {"images/crates.iwi": 512})

    def test_counts_placed_model_scales(self):
        placed = collections.defaultdict(collections.Counter)
        density.placed_scales(bsp('{ "classname" "misc_model" "model" "xmodel/Bush" "modelscale" "0.5" }\n'
                                  '{ "classname" "misc_model" "model" "xmodel/bush" }\n'
                                  '{ "classname" "script_model" "model" "xmodel/bush" "modelscale" "3" }'), placed)
        self.assertEqual(placed, {"xmodel/bush": {0.5: 1, 1.0: 1}})

    def test_scaled_placements_change_density(self):
        samples = density.Samples()
        corners = np.array([[[0, 0, 0], [128, 0, 0], [0, 128, 0]]], dtype=float)
        coords = np.array([[[0, 0], [1, 0], [0, 1]]])
        samples.add("bush", corners * 0.5, coords, 3)
        samples.add("bush", corners * 2, coords, 1)
        # Three half-size copies (3/4 of the area of one double-size copy) lose the median to it.
        self.assertAlmostEqual(samples.medians()["bush"], 1 / 256)

    def test_scaled_materials_get_a_higher_target(self):
        sizes = {"images/gun.iwi": (512, 512)}
        plan = density.plan_sizes({"gun": 1 / 128}, {"images/gun.iwi": ["gun"]}, sizes, 1.0, scale={"gun": 2.0})
        self.assertEqual(plan, {"images/gun.iwi": 256})


if __name__ == "__main__":
    unittest.main()
