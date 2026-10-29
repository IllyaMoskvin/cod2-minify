"""Follow references from a set of roots to every file the game can load.

Nodes are file names in the virtual filesystem, plus sound aliases (which
expand to files). Each file type has a reader that reports the names it
references. Text formats are read conservatively: every token is tried
against every kind of asset it could name, and whatever exists is kept.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

from cod2minify.aliases import AliasTable
from cod2minify.formats import FormatError, read_bsp, read_light, read_material, read_xmodel
from cod2minify.vfs import FileSystem

ALIAS = "alias:"

# Small trees that are kept whole: the renderer's shader system, every alias
# table (the game reads them all), and the localized string tables.
KEEP_WHOLE = (
    "materials/techniquesets/",
    "materials/techniques/",
    "materials/statemaps/",
    "materials/shaders/",
    "materials_dx7/",
    "soundaliases/",
    "localizedstrings/",
)

LEAVES = ("images/", "xmodelsurfs/", "xmodelparts/", "xanim/", "sound/")

_QUOTED = re.compile(r'"([^"\n]*)"')
_WORD = re.compile(r"[A-Za-z0-9_@~#&$!\-./\\]+")
_SCRIPT = re.compile(r"((?:[A-Za-z0-9_]+\\)+[A-Za-z0-9_]+)\s*(?:::|;)")
_ANIMTREE = re.compile(r'#using_animtree\s*\(\s*"([^"]+)"', re.I)
_ANIM = re.compile(r"%([A-Za-z0-9_]+)")
_CONCAT = re.compile(r'"([^"\n]+)"\s*\+\s*(?:[^;"+\n]|"[^"\n]*")+?(?:\+\s*"([^"\n]*)")?\s*[;,)]')
_SUFFIX = re.compile(r'[\]\w)]\s*\+\s*"([^"\n]+)"')

TEAMS = ("american", "british", "russian", "german", "allies", "axis")
_PRINTABLE = re.compile(rb"[ -~]{3,}")


@dataclass
class Result:
    keep: dict[str, tuple[str, str]] = field(default_factory=dict)  # key -> (parent, how)
    unresolved: dict[str, tuple[str, str]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    def chain(self, key: str, limit: int = 12) -> list[str]:
        """The references that led from a root to this file, root first."""
        out = [key]
        while len(out) < limit:
            parent = self.keep.get(out[-1], ("", ""))[0]
            if parent not in self.keep:
                break
            out.append(parent)
        return out[::-1]


class Analyzer:
    def __init__(self, fs: FileSystem, aliases: AliasTable | None = None):
        self.fs = fs
        self.aliases = aliases or AliasTable(fs)
        self.result = Result()
        self._queue: deque[str] = deque()
        # Values a runtime-built name can contain: teams, and whatever roots add (maps, gametypes).
        self.domain: list[str] = list(TEAMS)
        self.opaque: set[str] = set()

    # Resolution

    def _file(self, name: str) -> str | None:
        name = name.replace("\\", "/").strip().lower()
        return name if name and name in self.fs else None

    def candidates(self, token: str) -> list[str]:
        """Every existing asset a bare name could refer to."""
        t = token.strip().replace("\\", "/").lstrip("/").lower()
        if not t or len(t) < 2 or t.startswith("*"):
            return []
        names = []
        if "." in t:
            names.append(t)  # a file at the top level, like configure_mp.csv
        if "/" in t:
            names += [t, t + ".gsc", t + ".efx", t + ".menu", t + ".atr"]
            # 2D art can be named by a path; the image is found by its base name.
            base = t.rsplit("/", 1)[1].rsplit(".", 1)[0]
            names.append(f"images/{base}.iwi")
        names += [
            "materials/" + t,
            f"images/{t}.iwi",  # a 2D material without a material file
            "xmodel/" + t,
            "weapons/mp/" + t,
            "xanim/" + t,
            "fx/" + t,
            f"fx/{t}.efx",
            f"animtrees/{t}.atr",
            f"shock/{t}.shock",
            f"vision/{t}.vision",
            "lights/" + t,
            "accuracy/aivsai/" + t,
            "accuracy/aivsplayer/" + t,
        ]
        out = [n for n in dict.fromkeys(names) if n in self.fs]
        if t in self.aliases:
            out.append(ALIAS + t)
        return out

    # Worklist

    def add(self, key: str, parent: str = "", how: str = "") -> None:
        key = key.lower()
        if key not in self.result.keep:
            self.result.keep[key] = (parent, how)
            self._queue.append(key)

    def keep_only(self, name: str, parent: str, how: str) -> None:
        """Keep a file without following what it mentions (caches, editor data)."""
        key = self._file(name)
        if key:
            self.opaque.add(key)
            self.add(key, parent, how)

    def add_name(self, token: str, parent: str, how: str) -> bool:
        found = self.candidates(token)
        for key in found:
            self.add(key, parent, how)
        return bool(found)

    def add_path(self, path: str, parent: str, how: str) -> None:
        key = self._file(path)
        if key:
            self.add(key, parent, how)
        elif path.strip():
            self.result.unresolved.setdefault(path.strip().lower(), (parent, how))

    def run(self) -> Result:
        while self._queue:
            key = self._queue.popleft()
            try:
                self._visit(key)
            except (FormatError, KeyError, IndexError, ValueError) as e:  # struct.error is a ValueError
                self.result.errors[key] = str(e)
        return self.result

    # Readers

    def _visit(self, key: str) -> None:
        if key.startswith(ALIAS):
            for row in self.aliases.get(key[len(ALIAS):]):
                self.add_path(row.file, key, "alias file")
                if row.secondary:
                    self.add_name(row.secondary, key, "secondary alias")
            return
        if key.startswith(LEAVES + KEEP_WHOLE) or key in self.opaque:
            return
        data = self.fs.read(key)
        if key.startswith("materials/") and key.count("/") == 1:
            self._material(key, data)
        elif key.startswith("xmodel/"):
            self._xmodel(key, data)
        elif key.endswith(".d3dbsp"):
            self._bsp(key, data)
        elif key.startswith("weapons/"):
            for value in data.decode("latin-1").split("\\")[1:]:
                self.add_name(value, key, "weapon field")
        elif key.endswith((".gsc", ".gsx")):
            self._gsc(key, data.decode("latin-1"))
        elif key.endswith(".atr"):
            # Animtrees list blend nodes as well as animations; only animations have files.
            for word in _WORD.findall(_strip_comments(data.decode("latin-1"))):
                if self._file("xanim/" + word):
                    self.add("xanim/" + word, key, "animtree")
        elif key.startswith("lights/"):
            self.add_path(f"images/{read_light(data)}.iwi", key, "light falloff")
        elif key.startswith("fonts/"):
            self._strings(key, data, "font")
        else:
            self._text(key, data.decode("latin-1"))

    def _material(self, key: str, data: bytes) -> None:
        material = read_material(data)
        for image in material.images:
            self.add_path(f"images/{image}.iwi", key, "material image")

    def _xmodel(self, key: str, data: bytes) -> None:
        model = read_xmodel(data)
        for i, lod in enumerate(model.lods):
            self.add_path("xmodelsurfs/" + lod, key, "xmodel lod")
            if i == 0:
                self.add_path("xmodelparts/" + lod, key, "xmodel skeleton")
        for material in model.materials:
            self.add_path("materials/" + material, key, "xmodel material")

    def _bsp(self, key: str, data: bytes) -> None:
        bsp = read_bsp(data)
        for material in bsp.materials:
            self.add_path("materials/" + material, key, "map material")
        for entity in bsp.entities:
            for name, value in entity.items():
                if name not in ("origin", "angles", "classname", "targetname", "target"):
                    self.add_name(value, key, f"map entity {name}")

    def _gsc(self, key: str, text: str) -> None:
        code = _strip_comments(text)
        for script in _SCRIPT.findall(code):
            self.add_path(script.replace("\\", "/") + ".gsc", key, "script")
        for tree in _ANIMTREE.findall(code):
            self.add_path(f"animtrees/{tree}.atr", key, "animtree")
        for anim in _ANIM.findall(code):
            self.add_name(anim, key, "anim")
        for literal in _QUOTED.findall(code):
            self.add_name(literal, key, "script string")
        # Names built at runtime, like "compass_flag_" + game["allies"]:
        # try every value the variable part can plausibly take.
        for prefix, suffix in _CONCAT.findall(code):
            for value in self.domain:
                self.add_name(prefix + value + suffix, key, "script name")
        for suffix in _SUFFIX.findall(code):
            for value in self.domain:
                self.add_name(value + suffix, key, "script name")

    def _text(self, key: str, text: str) -> None:
        body = _strip_comments(text)
        for literal in _QUOTED.findall(body):
            if not self.add_name(literal, key, "string"):
                self.add_name(literal.replace("\\", "/"), key, "string")
        for word in _WORD.findall(_QUOTED.sub(" ", body)):
            self.add_name(word, key, "word")

    def _strings(self, key: str, data: bytes, how: str) -> None:
        for s in _PRINTABLE.findall(data):
            self.add_name(s.decode("latin-1"), key, how)


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", " ", text)
