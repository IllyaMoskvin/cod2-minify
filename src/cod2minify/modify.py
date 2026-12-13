"""Lossy changes to kept files, for a simpler look and a smaller build.

Modified files have new CRCs, so archive checksums change: everyone who
plays together (the server included) needs the same build.

The "crispy" profile:

  textures  World and model textures, found through the materials that use
            them. Color maps lose mip levels until one texel covers about the
            same world size everywhere (see the density module), or above
            256 px where that can't be measured; parts of model textures
            that stay denser are averaged into blocks of texels. Normal maps become flat,
            specular maps black and detail maps neutral gray, at 4 px,
            after their relief, shine and detail are baked into the color
            maps (see the bake module).
  models    Each model keeps only its finest level of detail, and its
            vertices lose their tangents and binormals: with flat normal
            maps, they don't change the shading.
  maps      Directional lightmaps become plain ones, and vertices lose their
            tangents: with flat normal maps, both look the same.
  sounds    WAVs above 22,050 Hz are resampled to it; MP3s are re-encoded as
            mono at 22,050 Hz (needs ffmpeg on PATH).
  2D        Images drawn on screen (menus, fonts, the HUD, loading screens)
            lose their mip levels, and their materials sample them with
            linear filtering whatever r_textureMode says, so they stay
            readable at any resolution.

Skies are left alone.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    import numpy as np

    from cod2minify.bake import Bake

IWI_HEADER = 0x1C
DXT_BLOCK = {0x0B: 8, 0x0C: 16, 0x0D: 16}

# Material texture semantics (byte 1 of each texture's flags).
SEMANTIC_2D = 0  # drawn on screen: menus, fonts, the HUD
SEMANTIC_COLOR = 2  # color and detail maps on 3D surfaces
SEMANTIC_NORMAL = 3
SEMANTIC_SPECULAR = 4

# A texture's sampler (byte 0 of its flags): bits 0-1 the min/mag filter (1 point, 2 linear,
# 3 anisotropic), bits 2-3 the mip filter (0 none, 1 point, 2 linear), bits 4-5 addressing.
# A texture with no filter bits set takes the r_textureMode default.
SAMPLER_FILTER = 0x0F
SAMPLER_LINEAR = 0x02  # linear min/mag, no mipmaps

# IWI header flags (byte 5).
IWI_NO_MIPMAPS = 0x02  # the file holds only its top level
IWI_CUBE = 0x04

# Bytes per pixel of the uncompressed IWI formats: ARGB, RGB, and luminance with alpha.
UNCOMPRESSED_BPP = {0x01: 4, 0x02: 3, 0x03: 2}

# Files under materials/ that aren't materials.
NOT_MATERIALS = ("materials/techniques/", "materials/techniquesets/", "materials/shaders/", "materials/statemaps/")


def is_material(name: str) -> bool:
    """Whether a path names a material, at any depth (e.g. materials/fonts/gamefonts)."""
    return name.startswith("materials/") and not name.startswith(NOT_MATERIALS)


def _cstr(data: bytes, offset: int) -> str:
    return data[offset:data.index(b"\0", offset)].decode("latin-1")


def _texture_table(data: bytes) -> tuple[int, int]:
    """(count, offset) of a material's 12-byte texture entries, or (0, 0) if it has none that fit."""
    if len(data) < 0x40:
        return 0, 0
    count, _, _, table = struct.unpack_from("<HHII", data, 0x34)
    if table + 12 * count > len(data):
        return 0, 0
    return count, table


def material_textures(data: bytes) -> list[tuple[str, str]]:
    """(slot name, image path) for each texture a material samples, e.g. ("detailMap", "images/x.iwi")."""
    count, table = _texture_table(data)
    out = []
    for i in range(count):
        slot, _, image = struct.unpack_from("<III", data, table + 12 * i)
        name = _cstr(data, image).lower()
        if not name.startswith("$"):
            out.append((_cstr(data, slot), f"images/{name}.iwi"))
    return out


def material_constants(data: bytes) -> dict[str, tuple[float, float, float, float]]:
    """A material's shader constants by name, e.g. detailScale."""
    if len(data) < 0x44:
        return {}
    _, count, _, _, table = struct.unpack_from("<HHIII", data, 0x34)
    out = {}
    for i in range(count):
        name, *value = struct.unpack_from("<I4f", data, table + 20 * i)
        out[_cstr(data, name)] = tuple(value)
    return out


def detail_scale(data: bytes) -> tuple[float, float] | None:
    """How many times the detail map repeats across the color map, in x and y."""
    value = material_constants(data).get("detailScale")
    return value[:2] if value else None


def detail_maps(materials: list[bytes]) -> set[str]:
    """Images that materials use only as detail maps."""
    details: set[str] = set()
    colors: set[str] = set()
    for data in materials:
        for slot, image in material_textures(data):
            if slot == "detailMap":
                details.add(image)
            elif slot == "colorMap":
                colors.add(image)
    return details - colors


def texture_size(data: bytes) -> int | None:
    """The larger side of a texture, from its header."""
    if len(data) < IWI_HEADER or data[:3] != b"IWi":
        return None
    return max(struct.unpack_from("<HH", data, 6))


def texture_roles(materials: list[bytes]) -> dict[str, set[int]]:
    """images/<name>.iwi -> the semantics materials use it with."""
    roles: dict[str, set[int]] = {}
    for data in materials:
        count, table = _texture_table(data)
        for i in range(count):
            _, flags, image = struct.unpack_from("<III", data, table + 12 * i)
            name = _cstr(data, image).lower()
            if not name.startswith("$"):
                roles.setdefault(f"images/{name}.iwi", set()).add((flags >> 8) & 0xFF)
    return roles


# IWI textures: a 28-byte header, then mip levels from smallest to largest.
# The header holds the file size and the offsets of the three largest levels.

def _mip_sizes(fmt: int, width: int, height: int) -> list[int]:
    """Byte size of each level, largest first, down to 1x1."""
    sizes, level = [], 0
    while True:
        w, h = max(1, width >> level), max(1, height >> level)
        if fmt in DXT_BLOCK:
            sizes.append(((w + 3) // 4) * ((h + 3) // 4) * DXT_BLOCK[fmt])
        else:
            sizes.append(w * h * UNCOMPRESSED_BPP[fmt])
        if w == 1 and h == 1:
            return sizes
        level += 1


def _write_iwi(header: bytes, width: int, height: int, levels: list[bytes]) -> bytes:
    """An IWI with the given levels (largest first) and the rest of the header kept."""
    body = b"".join(reversed(levels))
    offsets, end = [], IWI_HEADER + len(body)
    for level in levels:
        end -= len(level)
        offsets.append(end)
    while len(offsets) < 3:
        offsets.append(offsets[-1])
    out = bytearray(header[:IWI_HEADER])
    struct.pack_into("<HH", out, 6, width, height)
    struct.pack_into("<IIII", out, 0x0C, IWI_HEADER + len(body), *offsets[:3])
    return bytes(out) + body


def _iwi_levels(data: bytes, uncompressed: bool = False) -> tuple[int, int, int, list[bytes]] | None:
    """(format, width, height, levels largest first), or None if this isn't a plain DXT texture.

    uncompressed: also read ARGB, RGB and luminance-alpha textures.
    """
    formats = {**DXT_BLOCK, **UNCOMPRESSED_BPP} if uncompressed else DXT_BLOCK
    if len(data) < IWI_HEADER or data[:3] != b"IWi" or data[4] not in formats:
        return None
    fmt = data[4]
    width, height = struct.unpack_from("<HH", data, 6)
    if not width or not height:
        return None
    sizes = _mip_sizes(fmt, width, height)
    largest, = struct.unpack_from("<I", data, 0x10)
    start = largest - (sum(sizes) - sizes[0])
    if start < IWI_HEADER or largest + sizes[0] != len(data):
        return None
    levels, offset = [], len(data)
    for size in sizes:
        offset -= size
        levels.append(data[offset:offset + size])
    return fmt, width, height, levels


def cap_texture(data: bytes, cap: int) -> bytes | None:
    """Drop mip levels until the texture is at most cap px on each side."""
    parsed = _iwi_levels(data)
    if not parsed:
        return None
    _, width, height, levels = parsed
    # DXT textures need at least 4x4 at the top level.
    drop = 0
    while max(width >> drop, height >> drop) > cap and min(width >> drop, height >> drop) >= 8:
        drop += 1
    if not drop:
        return None
    return _write_iwi(data, max(1, width >> drop), max(1, height >> drop), levels[drop:])


def solid_texture(data: bytes, block: dict[int, bytes], size: int = 4) -> bytes | None:
    """Replace a texture with a size x size one made of a single repeated block."""
    parsed = _iwi_levels(data)
    if not parsed or parsed[0] not in block:
        return None
    fmt = parsed[0]
    levels = [block[fmt] * (n // DXT_BLOCK[fmt]) for n in _mip_sizes(fmt, size, size)]
    return _write_iwi(data, size, size, levels)


def drop_mips(data: bytes) -> bytes | None:
    """The texture's top level alone, flagged as having no mipmaps, or None if there's nothing to drop."""
    if len(data) < IWI_HEADER or data[5] & (IWI_NO_MIPMAPS | IWI_CUBE):
        return None
    parsed = _iwi_levels(data, uncompressed=True)
    if not parsed or len(parsed[3]) == 1:
        return None
    _, width, height, levels = parsed
    out = bytearray(_write_iwi(data, width, height, levels[:1]))
    out[5] |= IWI_NO_MIPMAPS
    return bytes(out)


def linear_2d(data: bytes) -> bytes | None:
    """The material with its 2D textures sampled linearly without mipmaps, or None if nothing changes.

    A material's own filter overrides r_textureMode, so 2D draws look the same in every mode. The
    addressing bits are kept.
    """
    count, table = _texture_table(data)
    out = bytearray(data)
    for i in range(count):
        at = table + 12 * i + 4  # flags: sampler, then semantic
        if out[at + 1] == SEMANTIC_2D:
            out[at] = (out[at] & ~SAMPLER_FILTER & 0xFF) | SAMPLER_LINEAR
    return bytes(out) if out != data else None


# Flat normal: x = y = 0.5. Normal maps keep x in alpha and y in green.
_GRAY = struct.pack("<HHI", 0x8410, 0x8410, 0)
FLAT_NORMAL = {0x0B: _GRAY, 0x0C: b"\x88" * 8 + _GRAY, 0x0D: b"\x80\x80" + bytes(6) + _GRAY}
BLACK = {0x0B: bytes(8), 0x0C: bytes(16), 0x0D: bytes(16)}
# Neutral detail: shaders add the detail map less 0.5. DXT1's 3-color mode (c0 <= c1) has the exact
# midpoint of two grays a step apart; DXT3/5 colors are always 4-color, so they alternate the two
# thirds between, which average to it.
_MID_GRAY = struct.pack("<HHI", 0x8410, 0x7BEF, 0xBBEEBBEE)
NEUTRAL_DETAIL = {0x0B: struct.pack("<HHI", 0x7BEF, 0x8410, 0xAAAAAAAA),
                  0x0C: b"\xff" * 8 + _MID_GRAY, 0x0D: b"\xff\xff" + bytes(6) + _MID_GRAY}


# Models

def _xmodel_layout(data: bytes) -> tuple[list[tuple[float, str]], int, int, list[tuple[int, int]]]:
    """(LOD slots as (distance, name), end of the slots, end of the collision data,
    (start, end) of each named LOD's material list)."""
    offset, slots = 27, []
    for _ in range(4):
        (distance,) = struct.unpack_from("<f", data, offset)
        end = data.index(b"\0", offset + 4)
        slots.append((distance, data[offset + 4:end].decode("latin-1")))
        offset = end + 1
    slots_end = offset
    _, count = struct.unpack_from("<iI", data, offset)
    offset += 8
    for _ in range(count):
        (triangles,) = struct.unpack_from("<I", data, offset)
        offset += 4 + 48 * triangles + 36
    collision_end, lists = offset, []
    for _ in [name for _, name in slots if name]:
        start = offset
        (materials,) = struct.unpack_from("<H", data, offset)
        offset += 2
        for _ in range(materials):
            offset = data.index(b"\0", offset) + 1
        lists.append((start, offset))
    return slots, slots_end, collision_end, lists


def xmodel_lod_names(data: bytes) -> list[str]:
    """The geometry (xmodelsurfs) names of a model's levels of detail, finest first."""
    return [name for _, name in _xmodel_layout(data)[0] if name]


def single_lod(data: bytes) -> bytes | None:
    """Keep only a model's finest level of detail.

    The game is played with every model at its finest LOD (the community
    patch's ForceMaxDetail), so the others are never drawn. The remaining LOD
    takes over the last one's distance, so models that fade out at a
    distance still do.
    """
    if len(data) < 40 or struct.unpack_from("<H", data, 0)[0] != 20:
        return None
    slots, slots_end, collision_end, lists = _xmodel_layout(data)
    named = [(d, n) for d, n in slots if n]
    if len(named) < 2:
        return None
    header = struct.pack("<f", named[-1][0]) + named[0][1].encode("latin-1") + b"\0" + (bytes(4) + b"\0") * 3
    return (data[:27] + header + data[slots_end:collision_end] + data[lists[0][0]:lists[0][1]] + data[lists[-1][1]:])


XMODELSURFS_VERSION = 20
MODEL_VERTEX_TANGENTS = slice(24, 48)  # binormal, tangent: after the normal, color and texture coordinates


def drop_model_tangents(data: bytes) -> bytes | None:
    """Zero the binormals and tangents of a model's vertices (an xmodelsurfs file).

    As for maps, the shaders only use them to bend the vertex normal by the
    normal map, so with flat normal maps the shading is the same, and the
    zeros compress far better.
    """
    if len(data) < 4 or struct.unpack_from("<H", data, 0)[0] != XMODELSURFS_VERSION:
        return None
    out = bytearray(data)
    offset = 4
    try:
        for _ in range(struct.unpack_from("<H", data, 2)[0]):
            _, vertex_count, triangle_count, bone = struct.unpack_from("<BHHh", data, offset)
            offset += 7 + (2 if bone == -1 else 0)  # skinned surfaces: a count of extra bone weights
            for _ in range(vertex_count):
                # normal, color, texture coordinates, binormal, tangent; then (if skinned) weights and bone; then position
                out[offset + MODEL_VERTEX_TANGENTS.start:offset + MODEL_VERTEX_TANGENTS.stop] = bytes(24)
                offset += 48
                weights = 0
                if bone == -1:
                    weights = data[offset]
                    offset += 3
                offset += 12
                if weights:
                    offset += 1 + 16 * weights
            offset += 6 * triangle_count
    except (struct.error, IndexError):
        return None
    return bytes(out) if offset == len(data) else None


# Maps

BSP_LIGHTMAPS = 1  # lump index
LIGHTMAP_PAGE = 4 << 20  # R, G and B coefficients (512 x 512 x 4 each), then sun visibility (1024 x 1024)
# What the shader weighs the four coefficients by for a flat normal: the
# engine's $lightmapweights texture, sampled at its center.
FLAT_WEIGHTS = (0.9537, 0.0154, 0.0154, 0.0154)


def flatten_lightmaps(data: bytes) -> bytes | None:
    """Collapse a map's directional lightmaps to plain ones.

    Each lightmap texel stores four coefficients per color channel, and the
    shader blends them by the normal map. With flat normal maps the blend is
    the same everywhere, so every coefficient can take the blended value: the
    weights add up to one, so the result is the same whatever the normal, and
    the repeated bytes compress far better.
    """
    if data[:4] != b"IBSP" or len(data) < 16 + 8 * BSP_LIGHTMAPS:
        return None
    length, offset = struct.unpack_from("<II", data, 8 + 8 * BSP_LIGHTMAPS)
    if not length or length % LIGHTMAP_PAGE:
        return None
    import numpy as np
    out = bytearray(data)
    weights = np.array(FLAT_WEIGHTS)
    for page in range(offset, offset + length, LIGHTMAP_PAGE):
        for channel in range(3):
            at = page + channel * (LIGHTMAP_PAGE // 4)
            coefficients = np.frombuffer(data, np.uint8, LIGHTMAP_PAGE // 4, at).reshape(-1, 4)
            blended = np.clip(np.rint(coefficients @ weights), 0, 255).astype(np.uint8)
            out[at:at + LIGHTMAP_PAGE // 4] = np.repeat(blended, 4).tobytes()
    return bytes(out)


BSP_VERTICES = 8  # lump index
BSP_VERTEX = 68  # position, normal, color, texture and lightmap coordinates, tangent, binormal
VERTEX_TANGENTS = slice(44, 68)


def drop_tangents(data: bytes) -> bytes | None:
    """Zero the tangents and binormals of a map's vertices.

    The shaders only use them to bend the vertex normal by the normal map
    (and for distortion, which no map surface uses). With flat normal maps,
    the normal comes out the same, and the zeros compress far better.
    """
    if data[:4] != b"IBSP" or len(data) < 16 + 8 * BSP_VERTICES:
        return None
    length, offset = struct.unpack_from("<II", data, 8 + 8 * BSP_VERTICES)
    if not length or length % BSP_VERTEX:
        return None
    import numpy as np
    out = bytearray(data)
    np.frombuffer(out, np.uint8, length, offset).reshape(-1, BSP_VERTEX)[:, VERTEX_TANGENTS] = 0
    return bytes(out)


# Sounds

def _chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    out, offset = [], 12
    while offset + 8 <= len(data):
        chunk, length = data[offset:offset + 4], struct.unpack_from("<I", data, offset + 4)[0]
        out.append((chunk, data[offset + 8:offset + 8 + length]))
        offset += 8 + length + (length & 1)
    return out


def resample_wav(data: bytes, rate: int) -> bytes | None:
    """Resample 16-bit PCM above rate down to it, scaling cue and loop points."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    chunks = dict(_chunks(data))
    fmt = chunks.get(b"fmt ")
    if not fmt or b"data" not in chunks:
        return None
    tag, channels, old_rate, _, _, bits = struct.unpack_from("<HHIIHH", fmt)
    if tag != 1 or bits != 16 or old_rate <= rate:
        return None
    import numpy as np
    import soxr
    pcm = chunks[b"data"]
    samples = np.frombuffer(pcm[:len(pcm) // (2 * channels) * 2 * channels], dtype="<i2").reshape(-1, channels)
    # In floats: given 16-bit samples, soxr returns 16-bit ones with random dither, so builds wouldn't repeat.
    resampled = soxr.resample(samples.astype(np.float32), old_rate, rate, quality="HQ")
    resampled = np.clip(np.rint(resampled), -32768, 32767).astype("<i2")
    scale = rate / old_rate

    out = []
    for chunk, body in _chunks(data):
        if chunk == b"fmt ":
            body = bytearray(body)
            struct.pack_into("<II", body, 4, rate, rate * 2 * channels)
        elif chunk == b"data":
            body = resampled.tobytes()
        elif chunk == b"cue ":
            body = bytearray(body)
            for i in range(struct.unpack_from("<I", body, 0)[0]):
                at = 4 + 24 * i
                position, = struct.unpack_from("<I", body, at + 4)
                offset, = struct.unpack_from("<I", body, at + 20)
                struct.pack_into("<I", body, at + 4, round(position * scale))
                struct.pack_into("<I", body, at + 20, round(offset * scale))
        elif chunk == b"smpl":
            body = bytearray(body)
            struct.pack_into("<I", body, 8, round(1e9 / rate))
            for i in range(struct.unpack_from("<I", body, 28)[0]):
                at = 36 + 24 * i
                start, end = struct.unpack_from("<II", body, at + 8)
                struct.pack_into("<II", body, at + 8, round(start * scale), round(end * scale))
        else:
            continue  # editor metadata
        out.append(chunk + struct.pack("<I", len(body)) + bytes(body) + b"\0" * (len(body) & 1))
    riff = b"WAVE" + b"".join(out)
    return b"RIFF" + struct.pack("<I", len(riff)) + riff


def reencode_mp3(data: bytes, rate: int, bitrate: str = "48k") -> bytes | None:
    """Re-encode an MP3 as mono at the given rate, if ffmpeg is available."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        source, dest = Path(tmp, "in.mp3"), Path(tmp, "out.mp3")
        source.write_bytes(data)
        subprocess.run([ffmpeg, "-v", "error", "-i", str(source), "-ac", "1", "-ar", str(rate), "-b:a", bitrate,
                        "-map_metadata", "-1", str(dest)], check=True)
        out = dest.read_bytes()
    return out if len(out) < len(data) else None


@dataclass
class Crispy:
    roles: dict[str, set[int]] = field(default_factory=dict)
    flat_details: set[str] = field(default_factory=set)  # detail maps, made neutral once baked into color maps
    texture_sides: dict[str, int] = field(default_factory=dict)  # from texel density; see the density module
    texture_blocks: dict[str, np.ndarray] = field(default_factory=dict)  # likewise: block size per texel
    texture_cap: int = 256
    sound_rate: int = 22050
    single_lod: bool = True
    flat_maps: bool = True  # plain lightmaps, no vertex tangents
    model_tangents: bool = False  # keep models' vertex tangents and binormals
    bakes: dict[str, Bake] = field(default_factory=dict)  # color map -> what to bake into it; see the bake module
    read: Callable[[str], bytes] | None = None  # reads source files, for baking

    def memory_estimate(self, name: str, size: int) -> int:
        """Rough peak memory to modify a file of this uncompressed size, for scheduling."""
        if name in self.bakes or name in self.texture_blocks:
            return 450 * size  # full-size float images of the color, normal, specular and detail maps
        if name.endswith(".d3dbsp"):
            return 4 * size
        if name.endswith(".wav"):
            return 8 * size
        return 2 * size

    def __call__(self, name: str, data: bytes) -> bytes | None:
        """The modified file, or None to keep it as it is."""
        if is_material(name):
            return linear_2d(data)
        if name.endswith(".iwi"):
            roles = self.roles.get(name)
            if roles == {SEMANTIC_2D}:
                return drop_mips(data)  # their materials no longer sample mipmaps
            if not roles or not roles <= {SEMANTIC_COLOR, SEMANTIC_NORMAL, SEMANTIC_SPECULAR} or data[5] == 5:
                return None  # images used on screen and in 3D, unused ones, and skies stay as they are
            if roles == {SEMANTIC_NORMAL}:
                return solid_texture(data, FLAT_NORMAL)
            if roles == {SEMANTIC_SPECULAR}:
                return solid_texture(data, BLACK)
            if name in self.flat_details:
                return solid_texture(data, NEUTRAL_DETAIL)
            side = self.texture_sides.get(name) or self.texture_cap
            blocks = self.texture_blocks.get(name)
            if (name in self.bakes and self.read) or blocks is not None:
                from cod2minify.bake import Bake, bake_color
                bake = self.bakes.get(name, Bake()) if self.read else Bake()
                baked = bake_color(data, side, *(self.read(image) if image else None
                                                 for image in (bake.normal, bake.spec, bake.detail)), bake.scale,
                                   blocks=blocks)
                if baked is not None:
                    return baked
            return cap_texture(data, side)
        if name.startswith("xmodel/") and self.single_lod:
            return single_lod(data)
        if name.startswith("xmodelsurfs/") and not self.model_tangents:
            return drop_model_tangents(data)
        if name.endswith(".d3dbsp") and self.flat_maps:
            flat = flatten_lightmaps(data)
            return drop_tangents(flat or data) or flat
        if name.endswith(".wav"):
            return resample_wav(data, self.sound_rate)
        if name.endswith(".mp3"):
            return reencode_mp3(data, self.sound_rate)
        return None
