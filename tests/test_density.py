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

    def test_scaled_materials_get_a_higher_target(self):
        sizes = {"images/gun.iwi": (512, 512)}
        plan = density.plan_sizes({"gun": 1 / 128}, {"images/gun.iwi": ["gun"]}, sizes, 1.0, scale={"gun": 2.0})
        self.assertEqual(plan, {"images/gun.iwi": 256})


if __name__ == "__main__":
    unittest.main()
