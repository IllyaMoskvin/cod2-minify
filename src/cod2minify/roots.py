"""Where analysis starts: what multiplayer loads without being asked to."""

from __future__ import annotations

import re
from pathlib import Path

from cod2minify.analysis import ALIAS, KEEP_WHOLE, Analyzer

ROOT = "(root)"

# Loaded by name by the engine itself.
ENGINE_FILES = (
    "default_mp.cfg",
    "default_localize_mp.cfg",
    "mp/playeranim.script",
    "mp/playeranimtypes.txt",
    "animtrees/multiplayer.atr",
    "info/mp_lochit_dmgtable",
    "codescripts/delete.gsc",
    "codescripts/struct.gsc",
)

# Read by the engine, but they only mention other files as data (a memory
# usage cache, editor metadata), so they aren't followed.
ENGINE_OPAQUE = ("hunkusage.dat", "radiant/keys.txt")

ENGINE_MATERIALS = (
    "white", "black", "console", "default",
    "hudsoftline", "hudsoftlineh", "net_disconnect",
    "killicondied", "killiconcrush", "killiconfalling", "killiconsuicide", "killiconheadshot", "killiconmelee",
    "mpflag_american", "mpflag_british", "mpflag_russian", "mpflag_german", "mpflag_none", "mpflag_spectator",
)

# Surface types. The engine plays some sounds by appending one of these
# (optionally as "plr_<surface>" for the local player) to a base alias name.
SURFACES = (
    "asphalt", "asphault", "bark", "brick", "carpet", "cloth", "concrete", "default", "dirt", "flesh",
    "foliage", "glass", "grass", "gravel", "ice", "metal", "mud", "paper", "plaster", "rock", "sand",
    "snow", "water", "wood",
)

# Editor files that some custom maps ship. The game never loads them.
EDITOR_ONLY = ("map_source/",)

# Trees that belong to multiplayer as a whole.
MP_TREES = ("ui_mp/", "maps/mp/gametypes/", "weapons/mp/", "fonts/")

_EXE_STRING = re.compile(rb"[A-Za-z0-9_@~#&$!\-./\\%]{3,}")


def map_names(analyzer: Analyzer) -> list[str]:
    """Every multiplayer map in the filesystem."""
    return sorted(
        n.split("/")[-1][: -len(".d3dbsp")].lower()
        for n in analyzer.fs.with_prefix("maps/mp/")
        if n.lower().endswith(".d3dbsp")
    )


def exe_strings(paths: list[Path]) -> set[str]:
    """Printable strings in the game's executables, for names it loads directly."""
    out = set()
    for path in paths:
        out.update(s.decode("latin-1") for s in _EXE_STRING.findall(path.read_bytes()))
    return out


def add_stock_roots(analyzer: Analyzer, executables: list[Path] = ()) -> list[str]:
    """Seed an analyzer with everything stock multiplayer loads on its own.

    Returns the map names found.
    """
    fs = analyzer.fs
    for prefix in KEEP_WHOLE + MP_TREES:
        for name in fs.with_prefix(prefix):
            analyzer.add(name, ROOT, f"tree {prefix}")
    for name in ENGINE_FILES:
        if name in fs:
            analyzer.add(name, ROOT, "engine file")
    for name in ENGINE_OPAQUE:
        analyzer.keep_only(name, ROOT, "engine file")
    # Top-level files are configs the engine or players can exec at any time
    # (auto-configuration, safe mode, sample server configs). They're tiny.
    for name in fs.names():
        if "/" not in name and name.lower() not in analyzer.opaque:
            analyzer.add(name, ROOT, "top-level file")
    for name in ENGINE_MATERIALS:
        analyzer.add_name(name, ROOT, "engine material")
    for name in [n for n in fs.names() if n.lower().startswith("fx/") and n.lower().endswith(".csv")]:
        analyzer.add(name, ROOT, "effect table")
    for name in [n for n in fs.names() if n.lower().endswith(".arena")]:
        analyzer.add(name, ROOT, "map list")

    maps = map_names(analyzer)
    gametypes = [n.split("/")[-1][:-4].lower() for n in fs.with_prefix("maps/mp/gametypes/") if n.lower().endswith(".gsc")]
    analyzer.domain += maps + [g for g in gametypes if not g.startswith("_")]
    for mapname in maps:
        for name in fs.names():
            if mapname in name.lower() and not name.lower().startswith(EDITOR_ONLY):
                analyzer.add(name, ROOT, f"map {mapname}")
        for row in analyzer.aliases.loaded_on(mapname):
            analyzer.add(ALIAS + row.alias, ROOT, f"loaded on {mapname}")
    # The UI loads its own set, as if "menu" were a map.
    for row in analyzer.aliases.loaded_on("menu"):
        analyzer.add(ALIAS + row.alias, ROOT, "loaded by the menus")

    if executables:
        strings = exe_strings(list(executables))
        for s in strings:
            if "%" not in s:
                analyzer.add_name(s, ROOT, "engine name")
        # Aliases the engine builds from a base name plus a surface type.
        bases = {s.lower() for s in strings if "%" not in s}
        for alias in analyzer.aliases.rows:
            for surface in SURFACES:
                for suffix in ("_" + surface, "_plr_" + surface):
                    if alias.endswith(suffix) and alias[: -len(suffix)] in bases:
                        analyzer.add(ALIAS + alias, ROOT, "engine alias")
    return maps
