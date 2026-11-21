"""Reading, writing and simplifying model geometry (xmodelsurfs).

An xmodelsurfs file is a list of surfaces, one per material. Each surface
has its vertex records and a triangle list. Simplification never moves a
vertex: it picks a subset of the original records, byte for byte, and new
triangles between them, so every attribute (normals, tangents, colors,
bone weights) stays as the game exported it.

Surfaces are simplified with meshoptimizer, through simplify.exe (see
simplify/ in this repository), to a fixed geometric error in world units:
every model loses detail at the same scale, whatever its size.
"""

from __future__ import annotations

import os
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

XMODELSURFS_VERSION = 20

# meshoptimizer options and vertex flags
_LOCK_BORDER = 1
_ERROR_ABSOLUTE = 4


@dataclass
class Surface:
    tile: int
    bone: int  # -1 for skinned surfaces, where each vertex names its bone
    extra: bytes  # skinned surfaces: u16 count of extra bone weights, over all vertices
    records: list[bytes]  # raw vertex records
    positions: np.ndarray  # relative to each vertex's bone on skinned surfaces
    coords: np.ndarray
    normals: np.ndarray
    bones: np.ndarray
    weighted: np.ndarray  # the vertex blends between bones
    triangles: np.ndarray


def read(data: bytes) -> list[Surface]:
    version, count = struct.unpack_from("<HH", data, 0)
    if version != XMODELSURFS_VERSION:
        raise ValueError(f"unsupported xmodelsurfs version {version}")
    offset, out = 4, []
    for _ in range(count):
        tile, vertex_count, triangle_count, bone = struct.unpack_from("<BHHh", data, offset)
        offset += 7
        extra = b""
        if bone == -1:
            extra = data[offset:offset + 2]
            offset += 2
        records = []
        positions, coords, normals = np.zeros((vertex_count, 3)), np.zeros((vertex_count, 2)), np.zeros((vertex_count, 3))
        bones, weighted = np.full(vertex_count, bone), np.zeros(vertex_count, bool)
        for v in range(vertex_count):
            # normal, color, coords, binormal, tangent; then (if skinned) weights and bone; then position
            start = offset
            normals[v] = struct.unpack_from("<3f", data, offset)
            coords[v] = struct.unpack_from("<2f", data, offset + 16)
            offset += 48
            weights = 0
            if bone == -1:
                weights, bones[v] = struct.unpack_from("<BH", data, offset)
                offset += 3
            positions[v] = struct.unpack_from("<3f", data, offset)
            offset += 12
            if weights:
                offset += 1 + 16 * weights
                weighted[v] = True
            records.append(data[start:offset])
        triangles = np.frombuffer(data, "<u2", 3 * triangle_count, offset).reshape(-1, 3).astype(np.int64)
        offset += 6 * triangle_count
        out.append(Surface(tile, bone, extra, records, positions, coords, normals, bones, weighted, triangles))
    if offset != len(data):
        raise ValueError("xmodelsurfs didn't parse to its end")
    return out


def write(surfaces: list[Surface]) -> bytes:
    out = bytearray(struct.pack("<HH", XMODELSURFS_VERSION, len(surfaces)))
    for s in surfaces:
        out += struct.pack("<BHHh", s.tile, len(s.records), len(s.triangles), s.bone) + s.extra
        out += b"".join(s.records)
        out += s.triangles.astype("<u2").tobytes()
    return bytes(out)


def compact(s: Surface, triangles: np.ndarray) -> Surface:
    """Keep only the vertices the triangles use, in their original order."""
    used = np.unique(triangles)
    remap = np.full(len(s.records), -1)
    remap[used] = np.arange(len(used))
    records = [s.records[i] for i in used]
    extra = struct.pack("<H", sum(r[48] for r in records)) if s.bone == -1 else s.extra
    return Surface(s.tile, s.bone, extra, records, s.positions[used], s.coords[used],
                   s.normals[used], s.bones[used], s.weighted[used], remap[triangles])


def weld(s: Surface) -> np.ndarray:
    """A welded index per vertex: same position and texture coordinates, and
    normals that aren't opposite.

    Models split vertices wherever normals change (hard edges); welding them
    lets those edges simplify. Back faces of double-sided geometry (e.g.
    windows) have opposite normals and stay apart.
    """
    # Positions are bone-relative on skinned surfaces, so the bone is part of the key.
    key = np.round(np.hstack([s.positions, s.coords * 4096, s.bones[:, None]]), 3)
    _, group = np.unique(key, axis=0, return_inverse=True)
    group = group.reshape(-1)
    out = np.zeros(len(group), np.int64)
    clusters: dict[int, list[tuple[np.ndarray, int]]] = {}
    count = 0
    for v, g in enumerate(group):
        for normal, index in clusters.setdefault(int(g), []):
            if normal @ s.normals[v] > -0.5:
                out[v] = index
                break
        else:
            clusters[int(g)].append((s.normals[v], count))
            out[v] = count
            count += 1
    return out


def components(triangles: np.ndarray) -> np.ndarray:
    """A connected component number per triangle, joining triangles that share a vertex."""
    parent = {}

    def find(v):
        while parent.setdefault(v, v) != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v

    for a, b, c in triangles.tolist():
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[find(rc)] = ra
    roots = [find(t[0]) for t in triangles.tolist()]
    _, out = np.unique(roots, return_inverse=True)
    return out.reshape(-1)


def texture_density(s: Surface, triangles: np.ndarray) -> float:
    """Median texture units per world unit over the triangles (0 if none)."""
    p, st = s.positions[triangles], s.coords[triangles]
    area = 0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
    e1, e2 = st[:, 1] - st[:, 0], st[:, 2] - st[:, 0]
    texture_area = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
    ok = (area > 1e-4) & (texture_area > 0)
    return float(np.median(np.sqrt(texture_area[ok] / area[ok]))) if ok.any() else 0.0


def simplifier_path() -> Path:
    override = os.environ.get("COD2MINIFY_SIMPLIFY")
    return Path(override) if override else Path(__file__).resolve().parents[2] / "simplify" / "build" / "simplify.exe"


class Simplifier:
    """Runs simplify.exe once and feeds it surfaces."""

    def __init__(self, path: Path | None = None):
        path = path or simplifier_path()
        if not path.exists():
            raise SystemExit(f"model simplification needs {path}; build it with simplify/build.sh")
        self._path = path
        self._process = subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def __getstate__(self) -> dict:
        return {"path": self._path}

    def __setstate__(self, state: dict) -> None:
        # A worker process gets its own simplify.exe.
        self.__init__(state["path"])

    def _run(self, positions, attributes, weights, lock, indices, error) -> np.ndarray:
        request = struct.pack("<IIIfI", len(positions), len(indices), attributes.shape[1], error, _LOCK_BORDER | _ERROR_ABSOLUTE)
        request += positions.astype("<f4").tobytes() + attributes.astype("<f4").tobytes()
        request += np.asarray(weights, "<f4").tobytes() + lock.astype("u1").tobytes() + indices.astype("<u4").tobytes()
        self._process.stdin.write(request)
        self._process.stdin.flush()
        count, _ = struct.unpack("<If", self._process.stdout.read(8))
        return np.frombuffer(self._process.stdout.read(4 * count), "<u4").astype(np.int64)

    def simplify(self, s: Surface, error: float) -> Surface:
        """Simplify a surface to an absolute geometric error, in world units.

        Texture coordinates count towards the error in world units (through
        the surface's texture density), so texture mapping doesn't stretch.
        Open borders are locked so parts don't come apart. Skinned surfaces
        are simplified one bone at a time, since positions are bone-relative;
        triangles spanning bones and vertices blended between bones stay.
        """
        welded = weld(s)
        count = int(welded.max()) + 1 if len(welded) else 0
        first = np.zeros(count, np.int64)
        first[welded[::-1]] = np.arange(len(welded))[::-1]
        positions, coords = s.positions[first], s.coords[first]
        members: list[list[int]] = [[] for _ in range(count)]
        for v, w in enumerate(welded):
            members[w].append(v)

        if s.bone != -1:
            groups = [(np.ones(len(s.triangles), bool), np.zeros(count, bool))]
        else:
            b = s.bones[s.triangles]
            same = (b[:, 0] == b[:, 1]) & (b[:, 1] == b[:, 2])
            locked = np.zeros(count, bool)
            locked[welded[s.weighted]] = True
            locked[welded[np.unique(s.triangles[~same])]] = True
            groups = [(same & (b[:, 0] == bone), locked) for bone in np.unique(b[same, 0])]
            groups.append((~same, None))

        out = []
        for mask, locked in groups:
            triangles = s.triangles[mask]
            if not len(triangles):
                continue
            if locked is None:
                out.append(triangles)
                continue
            density = texture_density(s, triangles)
            new = self._run(positions, coords, [1 / density if density else 0.0] * 2, locked,
                            welded[triangles].reshape(-1), error).reshape(-1, 3)
            # Back to original records: per corner, the record whose normal best matches the new face.
            p = positions[new]
            face = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
            face /= np.maximum(np.linalg.norm(face, axis=1, keepdims=True), 1e-12)
            corners = np.zeros_like(new)
            for t in range(len(new)):
                for c in range(3):
                    candidates = members[new[t, c]]
                    corners[t, c] = candidates[int(np.argmax(s.normals[candidates] @ face[t]))]
            # Parts small enough to collapse within the error would vanish; keep them as they were.
            part = components(welded[triangles])
            survived = np.zeros(part.max() + 1, bool)
            index_part = dict(zip(welded[triangles].reshape(-1).tolist(), np.repeat(part, 3).tolist()))
            for w in np.unique(new).tolist():
                survived[index_part[w]] = True
            out.append(corners)
            if not survived.all():
                out.append(triangles[~survived[part]])
        return compact(s, np.vstack(out) if out else s.triangles[:0])

    def simplify_file(self, data: bytes, error: float) -> bytes:
        return write([self.simplify(s, error) for s in read(data)])

    def close(self) -> None:
        self._process.stdin.close()
        self._process.wait()
