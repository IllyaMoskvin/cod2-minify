"""Builders for small synthetic game files."""

import struct
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


def make_archive(directory: Path, name: str, files: dict[str, bytes]) -> Path:
    path = directory / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for filename, data in files.items():
            z.writestr(filename, data)
    return path


def material(name: str, techset: str, images: list[tuple[str, str]]) -> bytes:
    """A material with a texture table of (semantic, image) pairs."""
    header = bytearray(0x40)
    table = bytearray()
    strings = bytearray()
    table_offset = 0x40
    strings_offset = table_offset + 12 * len(images)

    def put(s: str) -> int:
        offset = strings_offset + len(strings)
        strings.extend(s.encode() + b"\0")
        return offset

    name_offset = put(name)
    techset_offset = put(techset)
    ref_offset = put(images[0][1] if images else "")
    for semantic, image in images:
        table += struct.pack("<III", put(semantic), 0, put(image))
    struct.pack_into("<II", header, 0, name_offset, ref_offset)
    struct.pack_into("<HHII", header, 0x34, len(images), 0, techset_offset, table_offset)
    return bytes(header + table + strings)


def xmodel(lods: list[str], materials: list[list[str]], collision_triangles: list[int] = ()) -> bytes:
    out = bytearray(struct.pack("<H", 20) + b"\0" + bytes(24))
    for i in range(4):
        out += struct.pack("<f", 0.0) + (lods[i].encode() if i < len(lods) else b"") + b"\0"
    out += struct.pack("<iI", -1, len(collision_triangles))
    for triangles in collision_triangles:
        out += struct.pack("<I", triangles) + bytes(48 * triangles + 36)
    for names in materials:
        out += struct.pack("<H", len(names)) + b"".join(n.encode() + b"\0" for n in names)
    return bytes(out)


def bsp(materials: list[str], entities: str) -> bytes:
    lumps = [(0, 0)] * 39
    header_size = 8 + 8 * 39
    material_lump = b"".join(m.encode().ljust(64, b"\0") + bytes(8) for m in materials)
    entity_lump = entities.encode() + b"\0"
    lumps[0] = (len(material_lump), header_size)
    lumps[37] = (len(entity_lump), header_size + len(material_lump))
    header = b"IBSP" + struct.pack("<I", 4) + b"".join(struct.pack("<II", *l) for l in lumps)
    return header + material_lump + entity_lump


ALIAS_HEADER = "name,sequence,file,vol_min,vol_max,channel,type,loop,loadspec,secondaryaliasname\n"


def alias_row(name: str, file: str, type: str = "", loadspec: str = "", secondary: str = "") -> str:
    return f"{name},,{file},1,1,auto,{type},,{loadspec},{secondary}\n"
