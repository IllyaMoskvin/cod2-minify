"""Readers for the binary asset formats, reduced to the names they reference."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field


class FormatError(ValueError):
    pass


def _cstr(data: bytes, offset: int) -> tuple[str, int]:
    """A NUL-terminated string at an offset, and the offset just past it."""
    end = data.find(b"\0", offset)
    if offset < 0 or end < 0:
        raise FormatError(f"no string at {offset:#x}")
    return data[offset:end].decode("latin-1"), end + 1


@dataclass
class Material:
    name: str
    techset: str
    images: list[str] = field(default_factory=list)


def read_material(data: bytes) -> Material:
    """A material names its technique set and the images it samples.

    Strings are stored as offsets from the start of the file. Image names
    starting with "$" are built into the engine and have no file.
    """
    if len(data) < 0x40:
        raise FormatError("material too short")
    name_offset, ref_offset = struct.unpack_from("<II", data, 0)
    count, _, techset_offset, table = struct.unpack_from("<HHII", data, 0x34)
    if table + 12 * count > len(data):
        raise FormatError("texture table out of range")
    material = Material(_cstr(data, name_offset)[0], _cstr(data, techset_offset)[0])
    images = [_cstr(data, ref_offset)[0]]
    for i in range(count):
        _, _, image_offset = struct.unpack_from("<III", data, table + 12 * i)
        images.append(_cstr(data, image_offset)[0])
    material.images = [i for i in dict.fromkeys(images) if i and not i.startswith("$")]
    return material


@dataclass
class XModel:
    lods: list[str]
    materials: list[str]


XMODEL_VERSION = 20


def read_xmodel(data: bytes) -> XModel:
    """An xmodel names up to four levels of detail and their materials.

    Each LOD name selects a geometry file (xmodelsurfs/), and the first LOD
    also selects the skeleton (xmodelparts/).
    """
    (version,) = struct.unpack_from("<H", data, 0)
    if version != XMODEL_VERSION:
        raise FormatError(f"unsupported xmodel version {version}")
    offset = 2 + 1 + 24  # version, flags, bounds
    lods = []
    for _ in range(4):
        offset += 4  # distance
        name, offset = _cstr(data, offset)
        lods.append(name)
    _, surface_count = struct.unpack_from("<iI", data, offset)
    offset += 8
    for _ in range(surface_count):
        (triangles,) = struct.unpack_from("<I", data, offset)
        offset += 4 + 48 * triangles + 36
    materials = []
    for _ in [lod for lod in lods if lod]:
        (count,) = struct.unpack_from("<H", data, offset)
        offset += 2
        for _ in range(count):
            name, offset = _cstr(data, offset)
            materials.append(name)
    return XModel([lod for lod in lods if lod], list(dict.fromkeys(materials)))


def read_light(data: bytes) -> str:
    """A light definition names its falloff image after a 4-byte header."""
    if len(data) < 5:
        raise FormatError("light too short")
    return _cstr(data, 4)[0]


@dataclass
class Bsp:
    materials: list[str]
    entities: list[dict[str, str]]


BSP_VERSION = 4
BSP_LUMPS = 39
BSP_MATERIALS = 0
BSP_ENTITIES = 37
_ENTITY = re.compile(r"\{([^{}]*)\}")
_PAIR = re.compile(r'"([^"]*)"\s+"([^"]*)"')


def read_bsp(data: bytes) -> Bsp:
    """A map names its materials in one lump and lists its entities in another."""
    if data[:4] != b"IBSP":
        raise FormatError("not a BSP")
    (version,) = struct.unpack_from("<I", data, 4)
    if version != BSP_VERSION:
        raise FormatError(f"unsupported BSP version {version}")
    lumps = [struct.unpack_from("<II", data, 8 + 8 * i) for i in range(BSP_LUMPS)]

    length, offset = lumps[BSP_MATERIALS]
    materials = []
    for record in range(offset, offset + length - 71, 72):
        materials.append(data[record:record + 64].split(b"\0")[0].decode("latin-1"))

    length, offset = lumps[BSP_ENTITIES]
    text = data[offset:offset + length].split(b"\0")[0].decode("latin-1")
    entities = [dict(_PAIR.findall(body)) for body in _ENTITY.findall(text)]
    return Bsp(list(dict.fromkeys(m for m in materials if m)), entities)
