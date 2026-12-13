import importlib.util
import struct
import unittest

import helpers  # noqa: F401  (puts src on the path)
import numpy as np

from cod2minify import bake, modify

HAS_QUICKTEX = importlib.util.find_spec("quicktex") is not None


def dxt_iwi(fmt: int, rgba: np.ndarray) -> bytes:
    """An IWI whose full-size level is rgba, encoded; smaller levels are zeros."""
    height, width = rgba.shape[:2]
    sizes = modify._mip_sizes(fmt, width, height)
    levels = [bake.encode(fmt, rgba)] + [bytes(size) for size in sizes[1:]]
    header = b"IWi\x05" + bytes([fmt, 0]) + bytes(22)
    return modify._write_iwi(header, width, height, levels)


def dome(size: int, depth: float) -> np.ndarray:
    """A normal map (x in alpha, y in green) of a bump in the middle, or a pit if depth < 0."""
    yy, xx = np.mgrid[0:size, 0:size] - (size - 1) / 2
    height = depth * np.exp(-(xx**2 + yy**2) / (2 * (size / 8) ** 2))
    dy, dx = np.gradient(height)
    n = np.stack([-dx, -dy, np.ones_like(dx)], axis=-1)
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    rgba = np.zeros((size, size, 4), np.uint8)
    rgba[..., 1] = np.round((n[..., 1] + 1) / 2 * 255)
    rgba[..., 3] = np.round((n[..., 0] + 1) / 2 * 255)
    return rgba


class DecodeTest(unittest.TestCase):
    def test_dxt1_colors(self):
        block = struct.pack("<HHI", 0xF800, 0x001F, 0x55555555)  # red, blue; every texel index 1
        image = bake.decode(0x0B, 4, 4, block)
        self.assertEqual(image.shape, (4, 4, 4))
        self.assertEqual(image[0, 0].tolist(), [0, 0, 255, 255])

    def test_dxt1_cut_out(self):
        block = struct.pack("<HHI", 0x001F, 0xF800, 0xFFFFFFFF)  # c0 <= c1: index 3 is transparent
        self.assertEqual(bake.decode(0x0B, 4, 4, block)[3, 3].tolist(), [0, 0, 0, 0])

    def test_dxt5_alpha(self):
        alpha = bytes([255, 0]) + (0x249249249249).to_bytes(6, "little")  # every index 1: a1
        image = bake.decode(0x0D, 4, 4, alpha + struct.pack("<HHI", 0xFFFF, 0xFFFF, 0))
        self.assertTrue((image[..., 3] == 0).all())
        self.assertTrue((image[..., :3] == 255).all())

    def test_dxt3_alpha(self):
        image = bake.decode(0x0C, 4, 4, b"\x0f" * 8 + struct.pack("<HHI", 0, 0, 0))
        self.assertEqual(image[0, :, 3].tolist(), [255, 0, 255, 0])


class CurvatureTest(unittest.TestCase):
    def test_bumps_are_convex_and_pits_concave(self):
        bump = bake.curvature(dome(64, 10).astype(np.float64) / 255)
        pit = bake.curvature(dome(64, -10).astype(np.float64) / 255)
        self.assertGreater(bump[32, 32], 0.5)
        self.assertLess(pit[32, 32], -0.5)

    def test_flat_is_zero(self):
        flat = np.zeros((16, 16, 4))
        flat[..., 1] = flat[..., 3] = 0.5
        self.assertTrue(np.allclose(bake.curvature(flat), 0))


class SourcesTest(unittest.TestCase):
    def test_first_real_normal_map_wins(self):
        from test_modify import material
        materials = [
            material([("colorMap", "wall"), ("normalMap", "$identitynormalmap")], None),
            material([("colorMap", "wall"), ("normalMap", "wall_n"), ("specularMap", "wall_s")], None),
            material([("colorMap", "wall"), ("normalMap", "wall_n2")], None),
            material([("colorMap", "crate"), ("normalMap", "missing_n")], None),
        ]
        exists = {"images/wall_n.iwi", "images/wall_s.iwi", "images/wall_n2.iwi"}.__contains__
        self.assertEqual(bake.bake_sources(materials, exists),
                         {"images/wall.iwi": bake.Bake("images/wall_n.iwi", "images/wall_s.iwi")})

    def test_most_common_detail_wins(self):
        from test_modify import material
        materials = [
            material([("colorMap", "floor"), ("detailMap", "grit")], 8.0),
            material([("colorMap", "floor"), ("detailMap", "grit")], (16.0, 8.0)),
            material([("colorMap", "floor"), ("detailMap", "grit")], (16.0, 8.0)),
            material([("colorMap", "floor")], None),
            material([("colorMap", "sign"), ("detailMap", "grit")], (4.0, 0.5)),  # can't line up: no bake
        ]
        sources = bake.bake_sources(materials, {"images/grit.iwi"}.__contains__)
        self.assertEqual(sources, {"images/floor.iwi": bake.Bake(detail="images/grit.iwi", scale=(16.0, 8.0))})


class TileTest(unittest.TestCase):
    def test_repeats_and_averages_fine_detail(self):
        stripes = np.zeros((8, 8, 4))
        stripes[:, 1::2] = 1  # one-texel columns
        tiled = bake._tile(stripes, 16, 16, (4, 2))
        self.assertTrue(np.allclose(tiled, 0.5))  # 32 columns across 16 px: averaged to gray
        self.assertEqual(tiled.shape, (16, 16, 4))
        rows = np.zeros((8, 8, 4))
        rows[4:] = 1
        tiled = bake._tile(rows, 16, 16, (1, 2))
        self.assertEqual(tiled[:, 0, 0].tolist(), [0, 0, 0, 0, 1, 1, 1, 1] * 2)  # coarse detail repeats as is


@unittest.skipUnless(HAS_QUICKTEX, "quicktex isn't installed")
class BakeTest(unittest.TestCase):
    def setUp(self):
        self.color = dxt_iwi(0x0B, np.full((64, 64, 4), [128, 128, 128, 255], np.uint8))
        self.normal = dxt_iwi(0x0D, dome(64, 10))

    def test_relief_lightens_bumps(self):
        baked = bake.bake_color(self.color, 256, self.normal)
        fmt, width, height, levels = modify._iwi_levels(baked)
        self.assertEqual((width, height, len(levels)), (64, 64, 7))
        image = bake.decode(fmt, width, height, levels[0]).astype(int)
        self.assertGreater(image[32, 32, 0], 150)  # the top of the bump
        self.assertLess(abs(image[2, 2, 0] - 128), 8)  # flat surroundings keep their color

    def test_shrinks_to_side(self):
        baked = bake.bake_color(self.color, 16, self.normal)
        self.assertEqual(modify._iwi_levels(baked)[1:3], (16, 16))
        self.assertEqual(struct.unpack_from("<I", baked, 0x0C)[0], len(baked))

    def test_glints_need_shine(self):
        dull = dxt_iwi(0x0D, np.zeros((64, 64, 4), np.uint8))
        shiny = dxt_iwi(0x0D, np.full((64, 64, 4), 255, np.uint8))
        def level(spec):
            baked = bake.bake_color(self.color, 256, self.normal, spec)
            return bake.decode(0x0B, 64, 64, modify._iwi_levels(baked)[3][0])[30:35, 30:35, 0].astype(int).mean()
        self.assertGreater(level(shiny), level(dull) + 20)

    def test_detail_is_added_less_half(self):
        detail = np.full((16, 16, 4), 128, np.uint8)
        detail[:8] = 192  # top half lighter by a quarter
        baked = bake.bake_color(self.color, 64, detail=dxt_iwi(0x0B, detail), scale=(1, 2))
        image = bake.decode(0x0B, 64, 64, modify._iwi_levels(baked)[3][0]).astype(int)
        self.assertLess(abs(image[4, 4, 0] - 192), 8)  # 128 + 192 - 128
        self.assertLess(abs(image[20, 4, 0] - 128), 8)
        self.assertLess(abs(image[36, 4, 0] - 192), 8)  # the second repeat

    def test_crispy_bakes_color_maps(self):
        crispy = modify.Crispy({"images/wall.iwi": {modify.SEMANTIC_COLOR}}, texture_cap=32)
        crispy.bakes = {"images/wall.iwi": bake.Bake("images/wall_n.iwi")}
        crispy.read = {"images/wall_n.iwi": self.normal}.__getitem__
        baked = crispy("images/wall.iwi", self.color)
        self.assertEqual(modify._iwi_levels(baked)[1:3], (32, 32))
        self.assertNotEqual(baked, modify.cap_texture(self.color, 32))

    def test_blocks_average_dense_parts(self):
        rgba = np.zeros((16, 16, 4), np.uint8)
        rgba[..., 3] = 255
        rgba[::2, :, 0] = 255  # red stripes on every other row
        blocks = np.zeros((16, 16), np.uint8)
        blocks[:, :8] = 1
        blocks[:, 8:] = 2
        crispy = modify.Crispy({"images/face.iwi": {modify.SEMANTIC_COLOR}}, texture_blocks={"images/face.iwi": blocks})
        image = bake.decode(0x0B, 16, 16, modify._iwi_levels(crispy("images/face.iwi", dxt_iwi(0x0B, rgba)))[3][0])
        self.assertEqual(image[:2, 0, 0].tolist(), [255, 0])  # untouched stripes
        self.assertLess(abs(int(image[0, 12, 0]) - 128), 8)  # 2 x 2 blocks of red and black
        self.assertLess(abs(int(image[1, 12, 0]) - 128), 8)

    def test_pixelate_keeps_tiles_with_finer_texels(self):
        image = np.random.default_rng(0).random((8, 8, 4))
        blocks = np.full((8, 8), 4, np.uint8)
        blocks[0, 0] = 1  # one texel in the first 4 x 4 tile must stay
        blocks[4:, :] = 0  # uncovered
        out = bake.pixelate(image, blocks)
        self.assertTrue(np.allclose(out[:2, :2], image[:2, :2]))  # its 2 x 2 tile too
        self.assertTrue(np.allclose(out[2:4, 2:4], image[2:4, 2:4].mean((0, 1))))  # the rest of it in 2 x 2
        self.assertTrue(np.allclose(out[:4, 4:], image[:4, 4:].mean((0, 1))))  # the next tile in 4 x 4
        self.assertTrue(np.allclose(out[4:], image[4:]))

    def test_crispy_flattens_detail_maps(self):
        crispy = modify.Crispy({"images/grit.iwi": {modify.SEMANTIC_COLOR}}, flat_details={"images/grit.iwi"})
        flat = crispy("images/grit.iwi", dxt_iwi(0x0B, np.zeros((64, 64, 4), np.uint8)))
        self.assertEqual(modify._iwi_levels(flat)[3][0], modify.NEUTRAL_DETAIL[0x0B])
