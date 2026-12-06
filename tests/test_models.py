import struct
import unittest

try:
    import numpy as np
    from cod2minify import models
except ImportError:
    np = None


def rigid(corners, coords, normals, triangles) -> bytes:
    """A one-surface rigid xmodelsurfs file."""
    out = struct.pack("<HH", 20, 1) + struct.pack("<BHHh", 0, len(corners), len(triangles), 0)
    for p, uv, n in zip(corners, coords, normals):
        out += struct.pack("<3f", *n) + b"\xff" * 4 + struct.pack("<2f", *uv) + bytes(24) + struct.pack("<3f", *p)
    return out + b"".join(struct.pack("<3H", *t) for t in triangles)


def grid(n: int, double_sided: bool = False):
    """A flat n x n grid of quads on z = 0, optionally with back faces."""
    corners, coords, normals, triangles = [], [], [], []
    for y in range(n + 1):
        for x in range(n + 1):
            corners.append((x * 8.0, y * 8.0, 0.0)); coords.append((x / n, y / n)); normals.append((0, 0, 1))
    for y in range(n):
        for x in range(n):
            a = y * (n + 1) + x
            triangles += [(a, a + 1, a + n + 2), (a, a + n + 2, a + n + 1)]
    if double_sided:
        base = len(corners)
        corners += corners[:base]; coords += coords[:base]; normals += [(0, 0, -1)] * base
        triangles += [(a + base, c + base, b + base) for a, b, c in triangles]
    return corners, coords, normals, triangles


@unittest.skipIf(np is None, "numpy isn't installed")
class ModelsTest(unittest.TestCase):
    def test_round_trip(self):
        data = rigid(*grid(3))
        self.assertEqual(models.write(models.read(data)), data)

    def test_weld_keeps_back_faces_apart(self):
        [surface] = models.read(rigid(*grid(2, double_sided=True)))
        welded = models.weld(surface)
        self.assertEqual(len(set(welded.tolist())), len(surface.records))

    @unittest.skipUnless(models.simplifier_path().exists(), "simplify.exe isn't built")
    def test_flat_grid_simplifies_and_keeps_its_records(self):
        data = rigid(*grid(8))
        simplifier = models.Simplifier()
        try:
            out = simplifier.simplify_file(data, 1.0)
        finally:
            simplifier.close()
        [before], [after] = models.read(data), models.read(out)
        self.assertLess(len(after.triangles), len(before.triangles))
        self.assertTrue(set(after.records) <= set(before.records))

    @unittest.skipUnless(models.simplifier_path().exists(), "simplify.exe isn't built")
    def test_small_parts_are_kept(self):
        # A big grid plus a separate tiny quad far smaller than the error.
        corners, coords, normals, triangles = grid(8)
        base = len(corners)
        corners += [(200, 200, 0), (200.1, 200, 0), (200.1, 200.1, 0), (200, 200.1, 0)]
        coords += [(0, 0), (1, 0), (1, 1), (0, 1)]
        normals += [(0, 0, 1)] * 4
        triangles += [(base, base + 1, base + 2), (base, base + 2, base + 3)]
        simplifier = models.Simplifier()
        try:
            out = models.read(simplifier.simplify_file(rigid(corners, coords, normals, triangles), 4.0))[0]
        finally:
            simplifier.close()
        self.assertTrue((out.positions[:, 0] >= 200).any())

    def simplify(self, data: bytes, *args) -> models.Surface:
        simplifier = models.Simplifier()
        try:
            return models.read(simplifier.simplify_file(data, *args))[0]
        finally:
            simplifier.close()

    @unittest.skipUnless(models.simplifier_path().exists(), "simplify.exe isn't built")
    def test_small_parts_keep_their_shape(self):
        # A big flat grid, and a separate dome 8 units wide and 1 unit high.
        corners, coords, normals, triangles = grid(8)
        base = len(corners)
        small, small_coords, small_normals, small_triangles = grid(8)
        corners += [(500 + x / 8, y / 8, np.sin(np.pi * x / 64) * np.sin(np.pi * y / 64)) for x, y, _ in small]
        coords += small_coords
        normals += small_normals
        triangles += [tuple(v + base for v in t) for t in small_triangles]
        data = rigid(corners, coords, normals, triangles)
        uncapped, capped = self.simplify(data, 2.0), self.simplify(data, 2.0, 0.02)
        bumpy = lambda s: int((s.positions[s.triangles[:, 0], 0] >= 500).sum())
        self.assertGreater(bumpy(capped), bumpy(uncapped))
        self.assertLessEqual(len(capped.triangles) - bumpy(capped), len(uncapped.triangles) - bumpy(uncapped))

    def test_part_width_is_the_middle_extent(self):
        bar = np.array([[x, y, z] for x in (0, 60) for y in (0, 5) for z in (0, 2)], float)
        self.assertAlmostEqual(models.part_width(bar), 5.0)

    @unittest.skipUnless(models.simplifier_path().exists(), "simplify.exe isn't built")
    def test_normals_count_towards_the_error(self):
        # A flat grid with bumpy shading.
        corners, coords, _, triangles = grid(8)
        normals = np.random.default_rng(1).normal(size=(len(corners), 3))
        data = rigid(corners, coords, normals / np.linalg.norm(normals, axis=1, keepdims=True), triangles)
        self.assertGreater(len(self.simplify(data, 1.0, 0.0, 1.0).triangles), len(self.simplify(data, 1.0).triangles))

    def test_error_is_divided_by_the_largest_placed_scale(self):
        from cod2minify import cli
        from helpers import bsp, xmodel

        class Files(dict):
            read = dict.__getitem__

        fs = Files({
            "maps/mp/a.d3dbsp": bsp([], '{ "classname" "misc_model" "model" "xmodel/crate" "modelscale" "2" }\n'
                                        '{ "classname" "misc_model" "model" "xmodel/crate" "modelscale" "0.5" }\n'
                                        '{ "classname" "misc_model" "model" "xmodel/barrel" "modelscale" "0.5" }'),
            "xmodel/crate": xmodel(["crate0"], [["crate"]]),
            "xmodel/crate_static": xmodel(["crate0"], [["crate"]]),
            "xmodel/barrel": xmodel(["barrel0"], [["barrel"]]),
            "xmodel/lamp": xmodel(["lamp0"], [["lamp"]]),
        })
        keep = set(fs) | {"xmodelsurfs/crate0", "xmodelsurfs/barrel0", "xmodelsurfs/lamp0"}
        self.assertEqual(cli.model_errors(fs, keep, 2.0),
                         {"xmodelsurfs/crate0": 1.0, "xmodelsurfs/barrel0": 4.0, "xmodelsurfs/lamp0": 2.0})

    def test_compact_recounts_skinned_weights(self):
        record = lambda weights: bytes(48) + bytes([weights]) + bytes(2 + 12) + (bytes(1 + 16 * weights) if weights else b"")
        surface = models.Surface(0, -1, struct.pack("<H", 3), [record(1), record(2), record(0)],
                                 np.zeros((3, 3)), np.zeros((3, 2)), np.zeros((3, 3)), np.zeros(3, int),
                                 np.array([True, True, False]), np.array([[0, 1, 2]]))
        kept = models.compact(surface, np.array([[1, 2, 2]]))
        self.assertEqual(struct.unpack("<H", kept.extra)[0], 2)


if __name__ == "__main__":
    unittest.main()
