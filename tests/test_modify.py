import struct
import unittest

from cod2minify import modify


def iwi(fmt: int, width: int, height: int) -> bytes:
    """A texture whose every level is filled with its own level number."""
    sizes = modify._mip_sizes(fmt, width, height)
    levels = [bytes([n]) * size for n, size in enumerate(sizes)]
    header = b"IWi\x05" + bytes([fmt, 0]) + bytes(22)
    return modify._write_iwi(header, width, height, levels)


class TextureTest(unittest.TestCase):
    def test_cap_drops_top_levels(self):
        data = iwi(0x0B, 64, 32)
        capped = modify.cap_texture(data, 16)
        fmt, width, height, levels = modify._iwi_levels(capped)
        self.assertEqual((fmt, width, height), (0x0B, 16, 8))
        self.assertEqual([lv[0] for lv in levels], [2, 3, 4, 5, 6])
        self.assertEqual(struct.unpack_from("<I", capped, 0x0C)[0], len(capped))

    def test_cap_keeps_dxt_textures_at_least_4_px(self):
        capped = modify.cap_texture(iwi(0x0B, 256, 32), 4)
        self.assertEqual(modify._iwi_levels(capped)[1:3], (32, 4))

    def test_small_textures_are_left_alone(self):
        self.assertIsNone(modify.cap_texture(iwi(0x0D, 16, 16), 256))

    def test_solid_texture(self):
        flat = modify.solid_texture(iwi(0x0D, 512, 512), modify.FLAT_NORMAL)
        fmt, width, height, levels = modify._iwi_levels(flat)
        self.assertEqual((width, height, len(levels)), (4, 4, 3))
        self.assertEqual(levels[0], modify.FLAT_NORMAL[0x0D])


def material(textures: list[tuple], scale: float | tuple[float, float] | None) -> bytes:
    """A material with the given (slot, image) or (slot, image, flags) textures and an optional detailScale.

    flags is the entry's middle word: sampler in byte 0, semantic in byte 1 (color, no sampler, if left out).
    detailScale is x, y, or both.
    """
    strings = bytearray()
    def string(text: str) -> int:
        strings.extend(text.encode() + b"\0")
        return 0x100 + len(strings) - len(text) - 1
    entries = b"".join(struct.pack("<III", string(t[0]), t[2] if len(t) > 2 else 0x200, string(t[1])) for t in textures)
    x, y = scale if isinstance(scale, tuple) else (scale, scale)
    constant = struct.pack("<I4f", string("detailScale"), x, y, 0, 0) if scale else b""
    head = bytearray(0x44)
    struct.pack_into("<HHIII", head, 0x34, len(textures), 1 if scale else 0, 0, 0x44, 0x44 + len(entries))
    body = bytes(head) + entries + constant
    return body + bytes(0x100 - len(body)) + bytes(strings)


def samplers(data: bytes) -> list[int]:
    """Each texture entry's flags (sampler and semantic) in a material."""
    count, _, _, table = struct.unpack_from("<HHII", data, 0x34)
    return [struct.unpack_from("<I", data, table + 12 * i + 4)[0] for i in range(count)]


class TwoDTest(unittest.TestCase):
    def test_2d_textures_sample_linearly_without_mips(self):
        # HUD (clamped, default filter), loading screen (anisotropic, point mips), and a debug default.
        data = material([("colorMap", "hud", 0x30), ("colorMap", "loadscreen", 0x37), ("colorMap", "debug", 0x00),
                         ("colorMap", "wall", 0x200)], None)
        self.assertEqual(samplers(modify.linear_2d(data)), [0x32, 0x32, 0x02, 0x200])

    def test_3d_materials_are_left_alone(self):
        self.assertIsNone(modify.linear_2d(material([("colorMap", "wall", 0x207)], None)))

    def test_drop_mips_keeps_the_top_level(self):
        for fmt, width, height in ((0x0D, 64, 32), (0x01, 8, 4)):
            dropped = modify.drop_mips(iwi(fmt, width, height))
            top = modify._mip_sizes(fmt, width, height)[0]
            self.assertEqual(len(dropped), modify.IWI_HEADER + top)
            self.assertEqual(dropped[modify.IWI_HEADER:], bytes(top))  # level 0 is filled with zeros
            self.assertTrue(dropped[5] & modify.IWI_NO_MIPMAPS)
            self.assertEqual(struct.unpack_from("<II", dropped, 0x0C), (len(dropped), modify.IWI_HEADER))

    def test_drop_mips_skips_what_it_cant_or_neednt_change(self):
        flagged = bytearray(iwi(0x0B, 16, 16))
        flagged[5] |= modify.IWI_NO_MIPMAPS
        cube = bytearray(iwi(0x0B, 16, 16))
        cube[5] |= modify.IWI_CUBE
        unknown = b"IWi\x05\x06" + bytes(23 + 64)
        for data in (bytes(flagged), bytes(cube), unknown):
            self.assertIsNone(modify.drop_mips(data))

    def test_crispy_treats_only_2d_only_images_as_2d(self):
        crispy = modify.Crispy({"images/hud.iwi": {modify.SEMANTIC_2D},
                                "images/white.iwi": {modify.SEMANTIC_2D, modify.SEMANTIC_COLOR}})
        self.assertTrue(crispy("images/hud.iwi", iwi(0x0D, 64, 64))[5] & modify.IWI_NO_MIPMAPS)
        self.assertIsNone(crispy("images/white.iwi", iwi(0x0D, 64, 64)))
        self.assertEqual(samplers(crispy("materials/fonts/gamefonts", material([("colorMap", "fonts", 0x30)], None))), [0x32])

    def test_materials_at_any_depth(self):
        self.assertTrue(modify.is_material("materials/fonts/gamefonts"))
        self.assertTrue(modify.is_material("materials/mtl_dak_crate"))
        self.assertFalse(modify.is_material("materials/techniques/l_sm_b0c0.tech"))
        self.assertFalse(modify.is_material("images/hud.iwi"))


class DetailTest(unittest.TestCase):
    def test_detail_scale_comes_from_the_constants(self):
        data = material([("colorMap", "ground"), ("detailMap", "pebbles")], (16.0, 8.0))
        self.assertEqual(modify.detail_scale(data), (16.0, 8.0))
        self.assertIsNone(modify.detail_scale(material([("colorMap", "ground")], None)))

    def test_detail_scale_ignores_stray_copies_of_its_name_offset(self):
        data = bytearray(material([("colorMap", "ground"), ("detailMap", "pebbles")], 8.0))
        name = data.index(b"detailScale\0")
        struct.pack_into("<I", data, 0x20, name)  # the offset, by chance, earlier in the header
        self.assertEqual(modify.detail_scale(bytes(data)), (8.0, 8.0))

    def test_detail_maps_skip_images_also_used_as_color(self):
        materials = [
            material([("colorMap", "ground"), ("detailMap", "pebbles")], 16.0),
            material([("colorMap", "wall"), ("detailMap", "ground")], 8.0),
        ]
        self.assertEqual(modify.detail_maps(materials), {"images/pebbles.iwi"})

    def test_neutral_detail_is_mid_gray(self):
        from cod2minify import bake
        for fmt, block in modify.NEUTRAL_DETAIL.items():
            image = bake.decode(fmt, 4, 4, block)
            self.assertAlmostEqual(image[..., :3].mean(), 127.5, delta=0.5, msg=hex(fmt))


def xmodel(lods: list[tuple[float, str]], materials: list[list[str]], tail: bytes = b"bounds") -> bytes:
    """A model with the given LOD slots, no collision data and a material list per named LOD."""
    out = struct.pack("<H", 20) + bytes(25)
    out += b"".join(struct.pack("<f", d) + n.encode() + b"\0" for d, n in lods)
    out += struct.pack("<iI", 0, 0)
    for names in materials:
        out += struct.pack("<H", len(names)) + b"".join(m.encode() + b"\0" for m in names)
    return out + tail


class ModelTest(unittest.TestCase):
    def test_single_lod_keeps_the_finest(self):
        data = xmodel([(300.0, "crate_hi"), (2000.0, "crate_lo"), (0.0, ""), (0.0, "")], [["wood", "metal"], ["wood"]])
        out = modify.single_lod(data)
        self.assertEqual(modify.xmodel_lod_names(out), ["crate_hi"])
        slots, _, _, lists = modify._xmodel_layout(out)
        self.assertEqual(slots[0], (2000.0, "crate_hi"))
        self.assertEqual(out[lists[0][0]:lists[0][1]], struct.pack("<H", 2) + b"wood\0metal\0")
        self.assertTrue(out.endswith(b"bounds"))

    def test_single_lod_models_are_left_alone(self):
        self.assertIsNone(modify.single_lod(xmodel([(0.0, "a"), (0.0, ""), (0.0, ""), (0.0, "")], [["m"]])))

    def test_drop_model_tangents_keeps_the_rest_of_each_vertex(self):
        head = bytes(range(24))  # normal, color, texture coordinates
        rigid = struct.pack("<BHHh", 0, 2, 1, 3) + (head + b"T" * 24 + b"P" * 12) * 2 + struct.pack("<3H", 0, 1, 1)
        blended = head + b"T" * 24 + struct.pack("<BH", 1, 5) + b"P" * 12 + b"W" * 17
        single = head + b"T" * 24 + struct.pack("<BH", 0, 6) + b"P" * 12
        skinned = struct.pack("<BHHhH", 0, 2, 1, -1, 1) + blended + single + struct.pack("<3H", 0, 1, 1)
        data = struct.pack("<HH", 20, 2) + rigid + skinned
        out = modify.drop_model_tangents(data)
        self.assertEqual(len(out), len(data))
        self.assertEqual(out, data.replace(b"T" * 24, bytes(24)))

    def test_drop_model_tangents_skips_what_it_cant_read(self):
        self.assertIsNone(modify.drop_model_tangents(struct.pack("<HH", 19, 0)))
        self.assertIsNone(modify.drop_model_tangents(struct.pack("<HH", 20, 1) + bytes(3)))


class MapTest(unittest.TestCase):
    def setUp(self):
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest("numpy isn't installed")

    def test_flatten_lightmaps_blends_coefficients(self):
        page = bytearray(modify.LIGHTMAP_PAGE)
        page[0:4] = bytes([200, 10, 10, 10])  # first red texel
        page[modify.LIGHTMAP_PAGE // 4:modify.LIGHTMAP_PAGE // 4 + 4] = bytes([0, 255, 255, 255])  # first green texel
        page[-1] = 255  # sun visibility
        lumps = [(0, 0)] * 39
        lumps[modify.BSP_LIGHTMAPS] = (len(page), 8 + 8 * 39)
        data = b"IBSP" + struct.pack("<I", 4) + b"".join(struct.pack("<II", *lump) for lump in lumps) + page
        out = modify.flatten_lightmaps(data)
        self.assertEqual(len(out), len(data))
        lightmaps = out[8 + 8 * 39:]
        self.assertEqual(lightmaps[0:4], bytes([191]) * 4)
        self.assertEqual(lightmaps[modify.LIGHTMAP_PAGE // 4:modify.LIGHTMAP_PAGE // 4 + 4], bytes([12]) * 4)
        self.assertEqual(lightmaps[3 * modify.LIGHTMAP_PAGE // 4:], page[3 * modify.LIGHTMAP_PAGE // 4:])

    def test_drop_tangents_keeps_the_rest_of_each_vertex(self):
        vertices = bytes(range(modify.BSP_VERTEX)) * 2
        lumps = [(0, 0)] * 39
        lumps[modify.BSP_VERTICES] = (len(vertices), 8 + 8 * 39)
        data = b"IBSP" + struct.pack("<I", 4) + b"".join(struct.pack("<II", *lump) for lump in lumps) + vertices
        out = modify.drop_tangents(data)[8 + 8 * 39:]
        self.assertEqual(out, (bytes(range(44)) + bytes(24)) * 2)

    def test_flatten_lightmaps_skips_other_files(self):
        self.assertIsNone(modify.flatten_lightmaps(b"RIFF" + bytes(400)))


class SoundTest(unittest.TestCase):
    def setUp(self):
        try:
            import numpy, soxr  # noqa: F401
        except ImportError:
            self.skipTest("numpy or soxr isn't installed")

    def test_resample_scales_rate_and_cue_points(self):
        fmt = struct.pack("<HHIIHH", 1, 1, 44100, 88200, 2, 16)
        cue = struct.pack("<I", 1) + struct.pack("<II4sIII", 1, 4410, b"data", 0, 0, 4410)
        pcm = b"".join(struct.pack("<h", (i * 50) % 3000) for i in range(44100))
        chunks = [(b"fmt ", fmt), (b"LIST", b"junk"), (b"cue ", cue), (b"data", pcm)]
        body = b"WAVE" + b"".join(c + struct.pack("<I", len(d)) + d for c, d in chunks)
        out = modify.resample_wav(b"RIFF" + struct.pack("<I", len(body)) + body, 22050)
        parsed = dict(modify._chunks(out))
        self.assertNotIn(b"LIST", parsed)
        self.assertEqual(struct.unpack_from("<I", parsed[b"fmt "], 4)[0], 22050)
        self.assertEqual(struct.unpack_from("<I", parsed[b"cue "], 8)[0], 2205)
        self.assertAlmostEqual(len(parsed[b"data"]) / 2, 22050, delta=2)


if __name__ == "__main__":
    unittest.main()
