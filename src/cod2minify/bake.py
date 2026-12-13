"""Bake normal, specular and detail maps into color maps.

The crispy profile flattens normal, specular and detail maps. Before it
does, their information goes into the color map:

  detail  The detail map, tiled detailScale times across in x and y, is
          added less 0.5, as the shaders do. Detail finer than the color
          map's texels averages out, so each color map keeps as much detail
          as its size can show, whatever other materials share the detail
          map.
  relief  Curvature from the normal map (the divergence of its x and y
          components): recesses like mortar, cracks and seams get darker,
          raised edges lighter. It's measured on a fixed scale, so a subtle
          normal map stays subtle.
  glints  Raised edges also get a highlight in the specular map's color,
          thinner and brighter where the specular map's alpha marks the part
          as glossy. Flat areas keep their color: shine on flat surfaces
          depends on the light, and glass is transparent in game anyway.

Normal maps keep x in alpha and y in green. Whether +y points up or down the
image varies, so the y term's sign is picked per texture: on real relief the
x and y halves of the divergence agree. Model atlases mix orientations, and
keep the default.

A color map shared by materials with different detail settings takes the
most common setting. Detail scales must be whole numbers, so the tiled detail
map lines up where the color map repeats; the few others lose their detail.

The baked texture is built at full size, then shrunk to the size the rest of
the profile picks with 2x2 averages, like the game's own mip levels. Parts
that the density module finds too dense are then averaged into blocks; such
textures are re-encoded even when there's nothing to bake.
"""

from __future__ import annotations

from collections import Counter
from typing import NamedTuple

from cod2minify.modify import DXT_BLOCK, _iwi_levels, _write_iwi, detail_scale, material_textures

RELIEF = 0.35  # brightness change at full curvature
GLINT = 0.45   # highlight strength on glossy raised edges
CURVATURE_SCALE = 0.35  # curvature counted as full: about the 99th percentile of cobblestones
SIGMA = 1.0  # texels of smoothing before measuring curvature
ENCODER_LEVEL = 5  # quicktex preset


class Bake(NamedTuple):
    """What to bake into a color map: images, and the detail map's (x, y) scale."""
    normal: str | None = None
    spec: str | None = None
    detail: str | None = None
    scale: tuple[float, float] | None = None


def bake_sources(materials: list[bytes], exists) -> dict[str, Bake]:
    """color map -> what to bake into it.

    The normal and specular maps come from the first material with a real
    normal map; a few color maps are shared by materials with different ones.
    The detail map and scale are the most common among the materials, ties
    going to the first. exists tells whether an image can be read.
    """
    normals: dict[str, tuple[str, str | None]] = {}
    details: dict[str, Counter] = {}
    for data in materials:
        slots = dict(material_textures(data))
        color, normal, spec, detail = (slots.get(slot) for slot in ("colorMap", "normalMap", "specularMap", "detailMap"))
        if not color:
            continue
        if color not in normals and normal and "$" not in normal and exists(normal):
            normals[color] = (normal, spec if spec and "$" not in spec and exists(spec) else None)
        scale = detail_scale(data) if detail and exists(detail) else None
        if scale and all(s >= 1 and s == int(s) for s in scale):
            details.setdefault(color, Counter())[detail, scale] += 1
    out = {}
    for color in sorted(normals.keys() | details.keys()):
        normal, spec = normals.get(color, (None, None))
        detail, scale = details[color].most_common(1)[0][0] if color in details else (None, None)
        out[color] = Bake(normal, spec, detail, scale)
    return out


def bake_color(color: bytes, side: int, normal: bytes | None = None, spec: bytes | None = None,
               detail: bytes | None = None, scale: tuple[float, float] | None = None, blocks=None) -> bytes | None:
    """The color map with detail, relief and glints baked in, at most side px on each side, or None to leave it alone.

    blocks: the largest k x k block per texel at the new size (see density.plan_blocks).
    """
    import numpy as np

    parsed = _iwi_levels(color)
    normal_image = _full_size(normal) if normal else None
    detail_image = _full_size(detail) if detail and scale else None
    if not parsed or (normal_image is None and detail_image is None and blocks is None):
        return None
    fmt, width, height, levels = parsed
    image = decode(fmt, width, height, levels[0]).astype(np.float64) / 255
    if fmt == 0x0B and (image[..., 3] < 1).any():
        return None  # DXT1 cut-out: the encoder has no 1-bit alpha
    # The shaders add the detail map before lighting, so it goes in before relief and glints.
    if detail_image is not None:
        image[..., :3] += _tile(detail_image, width, height, scale)[..., :3] - 0.5
    if normal_image is not None:
        curv = curvature(_resize(normal_image, width, height))
        image[..., :3] *= (1 + RELIEF * curv)[..., None]
        spec_image = _full_size(spec) if spec else None
        if spec_image is not None:
            spec_image = _resize(spec_image, width, height)
            gloss = np.clip((spec_image[..., 3] - 0.1) / 0.35, 0, 1)
            edge = np.clip(curv, 0, 1) ** (1 + 2 * gloss)
            image[..., :3] += GLINT * spec_image[..., :3] * ((0.5 + 0.5 * gloss) * edge)[..., None]
    image = np.clip(image, 0, 1)

    # Shrink like cap_texture: halve while above side, keeping DXT's 4 px minimum.
    while max(image.shape[:2]) > side and min(image.shape[:2]) >= 8:
        image = _halve(image)
    if blocks is not None and blocks.shape == image.shape[:2]:
        image = pixelate(image, blocks)
    out_height, out_width = image.shape[:2]
    out = []
    while True:
        out.append(encode(fmt, np.round(image * 255).astype(np.uint8)))
        if image.shape[:2] == (1, 1):
            break
        image = _halve(image)
    return _write_iwi(color, out_width, out_height, out)


def pixelate(image, blocks):
    """The image with aligned k x k tiles averaged wherever every texel that blocks covers (nonzero) allows k."""
    import numpy as np

    height, width = blocks.shape
    allowed = np.where(blocks == 0, 255, blocks)
    k = 2
    while k <= blocks.max() and height % k == 0 and width % k == 0:
        tiles = allowed.reshape(height // k, k, width // k, k)
        covered = (blocks.reshape(tiles.shape) > 0).any(axis=(1, 3))
        mask = covered & (tiles.min(axis=(1, 3)) >= k)
        averaged = image.reshape(height // k, k, width // k, k, -1).mean(axis=(1, 3))
        expand = np.repeat(np.repeat(mask, k, 0), k, 1)
        image = np.where(expand[..., None], np.repeat(np.repeat(averaged, k, 0), k, 1), image)
        k *= 2
    return image


def curvature(normal):
    """Curvature from a normal map's x (alpha) and y (green): -1 concave .. +1 convex."""
    import numpy as np

    nx = normal[..., 3] * 2 - 1
    ny = normal[..., 1] * 2 - 1
    gx = _derivative(nx, axis=1)
    gy = _derivative(ny, axis=0)
    if gx.std() and gy.std() and np.corrcoef(gx.ravel(), gy.ravel())[0, 1] < -0.1:
        gy = -gy
    return np.clip((gx + gy) / CURVATURE_SCALE, -1, 1)


def _derivative(image, axis):
    """Gaussian derivative along one axis (smoothed along the other), wrapping at the edges like tiled textures."""
    import numpy as np

    radius = int(4 * SIGMA + 0.5)
    taps = np.arange(-radius, radius + 1)
    smooth = np.exp(-taps**2 / (2 * SIGMA**2))
    smooth /= smooth.sum()
    slope = taps * smooth / SIGMA**2
    out = sum(w * np.roll(image, -k, axis) for k, w in zip(taps, slope))
    return sum(w * np.roll(out, -k, 1 - axis) for k, w in zip(taps, smooth))


def _full_size(data: bytes):
    """A texture's full-size level as float RGBA, or None if it isn't DXT."""
    import numpy as np

    parsed = _iwi_levels(data)
    if not parsed:
        return None
    fmt, width, height, levels = parsed
    return decode(fmt, width, height, levels[0]).astype(np.float64) / 255


def _resize(image, width: int, height: int):
    """Bilinear resize, wrapping at the edges."""
    return _tile(image, width, height, (1, 1), shrink=False)


def _tile(image, width: int, height: int, scale: tuple[float, float], shrink: bool = True):
    """The image repeated scale (x, y) times across width x height px, bilinear and wrapping at the edges.

    With shrink, the image is first averaged down on each axis until its texels are no finer than the
    output's, as anisotropic filtering would.
    """
    import numpy as np

    for axis, size, repeats in ((0, height, scale[1]), (1, width, scale[0])):
        while shrink and image.shape[axis] > 1 and image.shape[axis] * repeats > size:
            image = _halve_axis(image, axis)
        src = image.shape[axis]
        if src * repeats == size and repeats == int(repeats):
            image = np.concatenate([image] * int(repeats), axis)
            continue
        x = (np.arange(size) + 0.5) * src * repeats / size - 0.5
        lo = np.floor(x).astype(int)
        t = (x - lo).reshape([-1 if a == axis else 1 for a in range(image.ndim)])
        image = np.take(image, lo % src, axis) * (1 - t) + np.take(image, (lo + 1) % src, axis) * t
    return image


def _halve(image):
    """The next mip level: 2x2 averages (2x1 once a side reaches 1)."""
    for axis in (0, 1):
        if image.shape[axis] > 1:
            image = _halve_axis(image, axis)
    return image


def _halve_axis(image, axis: int):
    """Pairs of rows (axis 0) or columns (axis 1) averaged."""
    import numpy as np

    even = 2 * (image.shape[axis] // 2)
    return (np.take(image, range(0, even, 2), axis) + np.take(image, range(1, even, 2), axis)) / 2


# DXT1/3/5 (BC1/2/3)

def _colors(block_colors):
    """Each block's 4-entry palette from its two 565 endpoints, as (n, 4, 3) floats."""
    import numpy as np

    c = block_colors.astype(np.uint32)
    rgb = np.stack([(c >> 11) & 31, (c >> 5) & 63, c & 31], axis=-1).astype(np.float64)
    rgb[..., 0] = rgb[..., 0] * 255 / 31
    rgb[..., 1] = rgb[..., 1] * 255 / 63
    rgb[..., 2] = rgb[..., 2] * 255 / 31
    c0, c1 = rgb[:, 0], rgb[:, 1]
    return np.stack([c0, c1, (2 * c0 + c1) / 3, (c0 + 2 * c1) / 3], axis=1), (c0, c1)


def decode(fmt: int, width: int, height: int, data: bytes):
    """One DXT level as uint8 RGBA, (height, width, 4)."""
    import numpy as np

    bw, bh = -(-width // 4), -(-height // 4)
    size = DXT_BLOCK[fmt]
    blocks = np.frombuffer(data, np.uint8, bw * bh * size).reshape(-1, size)
    color = blocks[:, -8:]
    endpoints = color[:, :4].copy().view("<u2")
    indices = color[:, 4:].copy().view("<u4")[:, 0]
    palette, (c0, c1) = _colors(endpoints)
    alpha_palette = np.full((len(blocks), 4), 255.0)
    if fmt == 0x0B:
        three = endpoints[:, 0] <= endpoints[:, 1]
        palette[three, 2] = (c0[three] + c1[three]) / 2
        palette[three, 3] = 0
        alpha_palette[three, 3] = 0
    texel = (indices[:, None] >> (2 * np.arange(16))) & 3
    rgb = np.take_along_axis(palette, texel[..., None].astype(np.int64), axis=1)
    alpha = np.take_along_axis(alpha_palette, texel.astype(np.int64), axis=1)
    if fmt == 0x0C:
        nibbles = blocks[:, :8]
        alpha = np.stack([nibbles & 15, nibbles >> 4], axis=-1).reshape(-1, 16) * 17.0
    elif fmt == 0x0D:
        a0, a1 = blocks[:, 0].astype(np.float64), blocks[:, 1].astype(np.float64)
        bits = np.zeros(len(blocks), np.uint64)
        for i in range(6):
            bits |= blocks[:, 2 + i].astype(np.uint64) << np.uint64(8 * i)
        index = ((bits[:, None] >> (np.arange(16, dtype=np.uint64) * np.uint64(3))) & np.uint64(7)).astype(np.int64)
        eight = np.stack([a0, a1] + [((7 - i) * a0 + i * a1) / 7 for i in range(1, 7)], axis=1)
        six = np.stack([a0, a1] + [((5 - i) * a0 + i * a1) / 5 for i in range(1, 5)]
                       + [np.zeros_like(a0), np.full_like(a0, 255)], axis=1)
        table = np.where((a0 > a1)[:, None], eight, six)
        alpha = np.take_along_axis(table, index, axis=1)
    pixels = np.concatenate([rgb, alpha[..., None]], axis=-1).reshape(bh, bw, 4, 4, 4)
    image = pixels.transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 4)
    return np.round(image[:height, :width]).astype(np.uint8)


_encoders = {}


def encode(fmt: int, rgba) -> bytes:
    """uint8 RGBA (height, width, 4) as one DXT level, padded to whole blocks."""
    import numpy as np
    try:
        import quicktex
        from quicktex.s3tc.bc1 import BC1Encoder
        from quicktex.s3tc.bc3 import BC3Encoder
    except ImportError as e:
        raise SystemExit("baking textures needs the quicktex package: python -m pip install -e .[modify]") from e

    height, width = rgba.shape[:2]
    rgba = np.pad(rgba, ((0, -height % 4), (0, -width % 4), (0, 0)), mode="edge")
    height, width = rgba.shape[:2]
    if fmt == 0x0D:
        encoder = _encoders.setdefault("bc3", BC3Encoder(ENCODER_LEVEL))
        return encoder.encode(quicktex.RawTexture.frombytes(rgba.tobytes(), width, height)).tobytes()
    opaque = rgba.copy()
    opaque[..., 3] = 255
    encoder = _encoders.setdefault("bc1", BC1Encoder(ENCODER_LEVEL, BC1Encoder.ColorMode.FourColor))
    color = encoder.encode(quicktex.RawTexture.frombytes(opaque.tobytes(), width, height)).tobytes()
    if fmt == 0x0B:
        return color
    # DXT3: 4-bit alpha per texel, row by row and low nibble first, before each color block.
    a = np.round(rgba[..., 3] / 17).astype(np.uint8)
    blocks = a.reshape(height // 4, 4, width // 4, 4).transpose(0, 2, 1, 3).reshape(-1, 16)
    alpha = blocks[:, 0::2] | (blocks[:, 1::2] << 4)
    return np.concatenate([alpha, np.frombuffer(color, np.uint8).reshape(-1, 8)], axis=1).tobytes()
