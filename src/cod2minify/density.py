"""Texel density: how many texels of each texture cover one world unit.

Maps and models both store texture coordinates per vertex. Comparing each
triangle's area in texture space with its area in the world gives the
texture's density on that triangle. Sizing every texture so its least dense
use lands near one target gives the whole game a consistent pixel size: a
texture shared by several materials is sized for the one that stretches it
most, so none of them looks blurrier than the rest of the world.

Maps place models at their own scales (misc_model's modelscale), so a model
is measured at each scale it's placed at, weighted by how often.

Positions in skinned models are relative to each vertex's bone. Bones move
rigidly, so triangles whose vertices share a bone keep their true area;
the others are skipped.

Model textures are often atlases whose parts the artists mapped at different
densities: a face gets more texels per unit than the arms in the same
texture. One size can't suit both, so once a texture is sized for its least
dense part, the denser parts are averaged into k x k blocks of texels, which
look like a smaller texture with point sampling.
"""

from __future__ import annotations

import re
import struct
from collections import Counter, defaultdict

import numpy as np

from cod2minify.formats import _cstr, read_bsp

_VERTEX = np.dtype([("xyz", "<f4", 3), ("normal", "<f4", 3), ("color", "u1", 4), ("st", "<f4", 2),
                    ("lightmap", "<f4", 2), ("tangent", "<f4", 3), ("binormal", "<f4", 3)])
_SOUP = np.dtype([("material", "<u2"), ("lightmap", "<u2"), ("first_vertex", "<u4"), ("vertices", "<u2"),
                  ("indices", "<u2"), ("first_index", "<u4")])


class Samples:
    """Per-triangle densities (texture units per world unit) and areas, by material."""

    def __init__(self) -> None:
        self._data: dict[str, tuple[list, list]] = defaultdict(lambda: ([], []))

    def add(self, material: str, positions: np.ndarray, coords: np.ndarray, weight: float = 1.0) -> None:
        """positions: (n, 3, 3) triangle corners; coords: (n, 3, 2) their texture coordinates.

        weight multiplies the triangles' areas, e.g. for a model placed several times.
        """
        if not len(positions):
            return
        p, st = positions.astype(np.float64), coords.astype(np.float64)
        area = 0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
        e1, e2 = st[:, 1] - st[:, 0], st[:, 2] - st[:, 0]
        texture_area = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
        ok = (area > 1e-4) & (texture_area > 0)
        if ok.any():
            densities, areas = self._data[material.lower()]
            densities.append(np.sqrt(texture_area[ok] / area[ok]))
            areas.append(area[ok] * weight)

    def medians(self) -> dict[str, float]:
        """Area-weighted median density per material."""
        out = {}
        for material, (densities, areas) in self._data.items():
            d, a = np.concatenate(densities), np.concatenate(areas)
            order = np.argsort(d)
            cumulative = np.cumsum(a[order])
            out[material] = float(d[order][np.searchsorted(cumulative, cumulative[-1] / 2)])
        return out


def world_materials(data: bytes) -> set[str]:
    """The materials a map's surfaces use."""
    size, at = struct.unpack_from("<II", data, 8)
    return {data[at + 72 * i:at + 72 * i + 64].split(b"\0")[0].decode("latin-1").lower() for i in range(size // 72)}


def add_bsp(samples: Samples, data: bytes) -> None:
    """Every triangle in a map, by material."""
    lumps = [struct.unpack_from("<II", data, 8 + 8 * i) for i in range(39)]
    (materials_size, materials_at), soups_lump, vertices_lump, indices_lump = lumps[0], lumps[7], lumps[8], lumps[9]
    names = [data[materials_at + 72 * i:materials_at + 72 * i + 64].split(b"\0")[0].decode("latin-1")
             for i in range(materials_size // 72)]
    soups = np.frombuffer(data, _SOUP, soups_lump[0] // _SOUP.itemsize, soups_lump[1])
    vertices = np.frombuffer(data, _VERTEX, vertices_lump[0] // _VERTEX.itemsize, vertices_lump[1])
    indices = np.frombuffer(data, "<u2", indices_lump[0] // 2, indices_lump[1])
    for soup in soups:
        start = soup["first_index"]
        triangles = (indices[start:start + soup["indices"]].astype(np.int64) + soup["first_vertex"]).reshape(-1, 3)
        samples.add(names[soup["material"]], vertices["xyz"][triangles], vertices["st"][triangles])


def read_surfaces(data: bytes) -> list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """Each surface of an xmodelsurfs file as (coords, positions, bones, triangles)."""
    offset, out = 4, []
    for _ in range(struct.unpack_from("<H", data, 2)[0]):
        _, vertex_count, triangle_count, bone = struct.unpack_from("<BHHh", data, offset)
        offset += 7
        skinned = bone == -1
        if skinned:
            offset += 2
        coords, positions = np.zeros((vertex_count, 2)), np.zeros((vertex_count, 3))
        bones = np.full(vertex_count, bone)
        for v in range(vertex_count):
            # normal, color, coords, binormal, tangent; then (if skinned) weights and bone; then position
            coords[v] = struct.unpack_from("<ff", data, offset + 16)
            offset += 48
            weights = 0
            if skinned:
                weights, bones[v] = struct.unpack_from("<BH", data, offset)
                offset += 3
            positions[v] = struct.unpack_from("<fff", data, offset)
            offset += 12
            if weights:
                offset += 1 + 16 * weights
        triangles = np.frombuffer(data, "<u2", 3 * triangle_count, offset).reshape(-1, 3).astype(np.int64)
        offset += 6 * triangle_count
        out.append((coords, positions, bones, triangles))
    if offset != len(data):
        raise ValueError("xmodelsurfs didn't parse to its end")
    return out


def xmodel_lods(data: bytes) -> list[tuple[str, list[str]]]:
    """(geometry name, material per surface) for each level of detail."""
    offset, names = 27, []
    for _ in range(4):
        name, offset = _cstr(data, offset + 4)
        names.append(name)
    _, collision_count = struct.unpack_from("<iI", data, offset)
    offset += 8
    for _ in range(collision_count):
        (triangles,) = struct.unpack_from("<I", data, offset)
        offset += 4 + 48 * triangles + 36
    out = []
    for name in [n for n in names if n]:
        (count,) = struct.unpack_from("<H", data, offset)
        offset += 2
        materials = []
        for _ in range(count):
            material, offset = _cstr(data, offset)
            materials.append(material)
        out.append((name, materials))
    return out


def add_model(samples: Samples, xmodel: bytes, surfaces: bytes,
              scales: dict[float, int] | None = None) -> list[tuple[str, np.ndarray, np.ndarray, np.ndarray]]:
    """The finest level of detail of a model, by material.

    scales: scale -> how many times the model is placed at it (default: once at its own size).
    Returns each surface's (material, positions, coords, rigid) at its largest scale, for plan_blocks.
    """
    lods = xmodel_lods(xmodel)
    if not lods:
        return []
    uses = []
    for (coords, positions, bones, triangles), material in zip(read_surfaces(surfaces), lods[0][1]):
        rigid = (bones[triangles[:, 0]] == bones[triangles[:, 1]]) & (bones[triangles[:, 1]] == bones[triangles[:, 2]])
        for scale, count in (scales or {1.0: 1}).items():
            samples.add(material, positions[triangles[rigid]] * scale, coords[triangles[rigid]], count)
        uses.append((material.lower(), positions[triangles] * max(scales or [1.0]), coords[triangles], rigid))
    return uses


def placed_scales(bsp: bytes, into: dict[str, Counter]) -> None:
    """Count the scales a map places each model at: xmodel name -> scale -> count."""
    for entity in read_bsp(bsp).entities:
        if entity.get("classname") == "misc_model" and "model" in entity:
            try:
                scale = float(entity.get("modelscale", 1))
            except ValueError:
                scale = 1.0
            if scale > 0:
                into[entity["model"].lower()][round(scale, 2)] += 1


def plan_sizes(densities: dict[str, float], color_maps: dict[str, list[str]], sizes: dict[str, tuple[int, int]],
               target: float, smallest: int = 4, scale: dict[str, float] | None = None) -> dict[str, int]:
    """New larger side per texture: the power of two that brings its least dense use closest to target texels per unit.

    Closest is by ratio, so densities land within a factor of sqrt(2) of the
    target unless the texture is already too small or reaches smallest.

    densities: material -> texture units per world unit. color_maps:
    texture -> the materials that use it as their color map. sizes: texture
    -> (width, height). scale: material -> a multiplier on the target for
    that material (e.g. 2 for first-person models, which are seen up close).
    """
    scale = scale or {}
    out = {}
    for texture, materials in color_maps.items():
        measured = [densities[m] / scale.get(m, 1.0) for m in materials if m in densities]
        if not measured or texture not in sizes:
            continue
        width, height = sizes[texture]
        side = max(width, height)
        texels = min(measured) * (width * height) ** 0.5  # texels per unit at full size
        new = side
        while new > smallest and texels * (new / 2) / side >= target / 2 ** 0.5:
            new //= 2
        out[texture] = new
    return out


VIEWMODEL_SCALE = 2.0  # first-person models are seen up close
CHARACTER_SCALE = 1.3  # so are characters: their textures round toward finer, within 0.92-1.84x the target
LARGEST_BLOCK = 8
BLOCK_FLOOR = 0.875  # blocks keep a part at least this dense, relative to the target


def character_models(fs, keep: set[str]) -> set[str]:
    """xmodels that kept character scripts set or attach, directly or through xmodelalias scripts."""
    def models(text: str) -> set[str]:
        return {m.lower() for m in re.findall(r'"(xmodel/[^"]+)"', text)}

    out = set()
    for name in sorted(keep):
        if name.startswith("character/") and name.endswith(".gsc") and name in fs:
            text = fs.read(name).decode("latin-1")
            out |= models(text)
            for alias in re.findall(r"xmodelalias[\\/](\w+)::", text):
                path = f"xmodelalias/{alias.lower()}.gsc"
                if path in fs:
                    out |= models(fs.read(path).decode("latin-1"))
    return out


def built_size(width: int, height: int, side: int) -> tuple[int, int]:
    """A texture's size once halved to side, keeping DXT's 4 px minimum, as bake_color does."""
    while max(width, height) > side and min(width, height) >= 8:
        width, height = width // 2, height // 2
    return width, height


def _rasterize(grid: np.ndarray, corners: np.ndarray, value: int) -> None:
    """Lowers grid to value at the texel centers inside a triangle (corners in texels), wrapping at the edges."""
    lo = np.floor(corners.min(0) - 0.5).astype(int)
    hi = np.ceil(corners.max(0) - 0.5).astype(int)
    x, y = np.meshgrid(np.arange(lo[0], hi[0] + 1) + 0.5, np.arange(lo[1], hi[1] + 1) + 0.5)
    (ax, ay), (bx, by), (cx, cy) = corners
    edges = [(bx - ax) * (y - ay) - (by - ay) * (x - ax),
             (cx - bx) * (y - by) - (cy - by) * (x - bx),
             (ax - cx) * (y - cy) - (ay - cy) * (x - cx)]
    inside = (np.minimum.reduce(edges) >= 0) | (np.maximum.reduce(edges) <= 0)
    rows, cols = np.floor(y[inside]).astype(int) % grid.shape[0], np.floor(x[inside]).astype(int) % grid.shape[1]
    np.minimum.at(grid, (rows, cols), value)


def plan_blocks(uses: list[tuple[str, np.ndarray, np.ndarray]], color_maps: dict[str, list[str]],
                sizes: dict[str, tuple[int, int]], sides: dict[str, int], target: float,
                scale: dict[str, float] | None = None, skip: set[str] = frozenset()) -> dict[str, np.ndarray]:
    """Blocks for the parts of resized textures that land too dense: texture -> k per texel at its new size.

    Each island (triangles connected in texture space) gets the largest
    power of two k that keeps its median density at BLOCK_FLOOR times the
    target or more, so a face doesn't mix block sizes. Rounding to the
    nearest power, as plan_sizes does for whole textures, would halve parts
    only slightly too dense, next to parts of the same model that stay. A
    texel takes the smallest k of the triangles that cover it, and 0 where
    none do.

    uses: (material, positions (n, 3, 3), coords (n, 3, 2), measured (n,))
    per model surface, at its least dense placement; unmeasured triangles
    take their neighbors' blocks. Textures in skip, and textures that a
    triangle repeats across, get no blocks.
    """
    scale = scale or {}
    material_maps = {m: texture for texture, materials in color_maps.items() for m in materials}
    by_texture: dict[str, list[tuple[np.ndarray, np.ndarray]]] = defaultdict(list)
    for material, positions, coords, measured in uses:
        texture = material_maps.get(material)
        if texture not in sides or texture not in sizes or texture in skip or not len(positions):
            continue
        width, height = built_size(*sizes[texture], sides[texture])
        p, st = positions.astype(np.float64), coords.astype(np.float64) * (width, height)
        area = 0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
        e1, e2 = st[:, 1] - st[:, 0], st[:, 2] - st[:, 0]
        texels = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
        density = np.sqrt(texels / np.maximum(area, 1e-9)) / (target * scale.get(material, 1.0))
        measured = np.asarray(measured) & (area > 1e-4) & (texels > 0)
        islands = _islands(coords)
        k = np.full(len(st), _UNKNOWN)
        for island in np.unique(islands[measured]):
            members = islands == island
            ratio = _weighted_median(density[members & measured], area[members & measured])
            k[members] = min(2 ** int(np.floor(np.log2(max(ratio / BLOCK_FLOOR, 1)))), LARGEST_BLOCK)
        by_texture[texture].append((st, k.astype(np.uint8)))
    out = {}
    for texture, parts in by_texture.items():
        if all(((k == 1) | (k == _UNKNOWN)).all() for _, k in parts):
            continue
        width, height = built_size(*sizes[texture], sides[texture])
        if any((np.ptp(corners, axis=1) > (width, height)).any() for corners, _ in parts):
            continue  # repeats: one texel stands for several places
        grid = np.full((height, width), _UNCOVERED, np.uint8)
        for corners, k in parts:
            for triangle, value in zip(corners, k):
                _rasterize(grid, triangle, value)
        _fill_unknown(grid)
        grid[grid == _UNCOVERED] = 0
        if (grid > 1).any():
            out[texture] = grid
    return out


_UNKNOWN, _UNCOVERED = 254, 255


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order])
    return float(values[order][np.searchsorted(cumulative, cumulative[-1] / 2)])


def _islands(coords: np.ndarray) -> np.ndarray:
    """A label per triangle: triangles that share a corner in texture space are in the same island."""
    parent = list(range(len(coords)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[tuple, int] = {}
    for i, triangle in enumerate(np.round(np.asarray(coords, np.float64), 5)):
        for corner in map(tuple, triangle):
            j = first.setdefault(corner, i)
            parent[root(i)] = root(j)
    return np.array([root(i) for i in range(len(coords))])


def _fill_unknown(grid: np.ndarray) -> None:
    """Gives texels of unmeasured triangles the smallest block of their measured neighbors, spreading inward.

    Triangles across bones can't be measured: the eyelids and lips of a face
    get the face's blocks. Texels with no measured texel nearby get none.
    """
    unknown = grid == _UNKNOWN
    while unknown.any():
        known = np.where(grid >= _UNKNOWN, _UNCOVERED, grid)
        nearest = np.minimum.reduce([np.roll(known, shift, axis) for shift in (1, -1) for axis in (0, 1)])
        fill = unknown & (nearest < _UNCOVERED)
        if not fill.any():
            break
        grid[fill] = nearest[fill]
        unknown &= ~fill
    grid[unknown] = 1


def plan_for(fs, keep: set[str], target: float) -> tuple[dict[str, int], dict[str, np.ndarray]]:
    """plan_sizes and plan_blocks for every color map used by the kept maps and models.

    Materials on first-person models (xmodel/viewmodel_*) get twice the
    target, and those on characters 1.3 times. Textures that maps use
    directly repeat across surfaces, so they get no blocks.
    """
    from cod2minify.modify import material_textures, texture_size

    samples = Samples()
    scale: dict[str, float] = {}
    placed: dict[str, Counter] = defaultdict(Counter)
    world: set[str] = set()
    for name in sorted(keep):
        if name.startswith("maps/mp/") and name.endswith(".d3dbsp"):
            data = fs.read(name)
            add_bsp(samples, data)
            placed_scales(data, placed)
            world |= world_materials(data)
    characters = character_models(fs, keep)
    uses = []
    for name in sorted(keep):
        if name.startswith("xmodel/") and name in fs:
            data = fs.read(name)
            try:
                lods = xmodel_lods(data)
            except (struct.error, ValueError):
                continue
            surfaces = f"xmodelsurfs/{lods[0][0].lower()}" if lods else None
            if surfaces in keep and surfaces in fs:
                uses += add_model(samples, data, fs.read(surfaces), placed.get(name.lower()))
                if name.startswith("xmodel/viewmodel_"):
                    scale.update((m.lower(), VIEWMODEL_SCALE) for m in lods[0][1])
                elif name.lower() in characters:
                    scale.update((m.lower(), max(scale.get(m.lower(), 1.0), CHARACTER_SCALE)) for m in lods[0][1])
    densities = samples.medians()
    color_maps: dict[str, list[str]] = defaultdict(list)
    for material in densities:
        if f"materials/{material}" in fs:
            for slot, image in material_textures(fs.read(f"materials/{material}")):
                if slot == "colorMap":
                    color_maps[image].append(material)
    sizes = {}
    for image in color_maps:
        data = fs.read(image) if image in fs else b""
        if texture_size(data) and data[5] != 5:  # skies stay as they are
            sizes[image] = struct.unpack_from("<HH", data, 6)
    sides = plan_sizes(densities, color_maps, sizes, target, scale=scale)
    tiled = {texture for texture, materials in color_maps.items() if world & set(materials)}
    return sides, plan_blocks(uses, color_maps, sizes, sides, target, scale, tiled)
