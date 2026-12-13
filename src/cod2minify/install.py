"""Whole installations: what a minified one copies from the game's, and what it adds.

A build reads a Call of Duty 2 installation and writes a new one elsewhere.
It copies only what multiplayer runs on: the executable, its renderer, the
Miles sound system, the splash screen and server banner, and the minified
archives in main. Everything else stays behind: PunkBuster, the docs, the
singleplayer executable and renderer, the patch installer's files, and
anything that isn't the game's own, like plugins, player profiles and logs.
Mod folders are left out too, unless the build names them.

Every build writes cod2minify.ini at its root, which the hook reads and
which marks the folder as a build that can be replaced. A crispy build also
gets a launcher with the settings its look is made for.

Builds are written to a folder next to the destination and moved into
place at the end, so a failed build never leaves a half-written one.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

EXECUTABLE = "CoD2MP_s.exe"
RENDERER = "gfx_d3d_mp_x86_s.dll"
COPIED = (EXECUTABLE, RENDERER, "mss32.dll", "miles", "cod.bmp", "codlogo.bmp", "localization.txt")
SETTINGS = "cod2minify.ini"
HOOK = "cod2minify.asi"
LAUNCHER = "ZZZ_CRISPY.bat"

# What crispy builds are made for: anisotropic filtering (which the hook
# magnifies with point filtering), full-resolution textures, and no glow,
# distortion or soft particles.
CRISPY_SETTINGS = (
    ("r_textureMode", "anisotropic"),
    ("r_anisotropy", "16"),
    ("r_picmip_manual", "1"),
    ("r_picmip", "0"),
    ("r_glow", "0"),
    ("r_distortion", "0"),
    ("r_zFeather", "0"),
)

_STOCK_ARCHIVE = re.compile(r"(iw_\d\d|localized_[a-z]+_iw\d\d)\.iwd", re.I)


@dataclass(frozen=True)
class Preset:
    compress: str | None  # compression profile
    crispy: bool  # lossy changes
    texel_density: float | None = None


PRESETS = {
    "lossless": Preset("zstd", False),
    "crispy": Preset("best", True, 2.0),
}


def is_stock_archive(path: Path) -> bool:
    """Whether an archive is one the game ships, in any language."""
    return bool(_STOCK_ARCHIVE.fullmatch(path.name))


def find(directory: Path, name: str) -> Path | None:
    """A file or folder in a directory, matched case-insensitively."""
    exact = directory / name
    if exact.exists():
        return exact
    return next((p for p in directory.iterdir() if p.name.lower() == name.lower()), None)


def main_directory(install: Path) -> Path:
    """An installation's main folder; raises ValueError if it isn't an installation."""
    main = find(install, "main") if install.is_dir() else None
    if main is None or not main.is_dir() or find(install, EXECUTABLE) is None:
        raise ValueError(f"{install} isn't a Call of Duty 2 installation (no main folder or {EXECUTABLE})")
    return main


def mod_directory(install: Path, name: str) -> Path:
    """A mod's folder (what fs_game names), raising ValueError if there's none."""
    path = find(install, name) if not set(name) & set("/\\") else None
    if path is None or not path.is_dir() or path.name.lower() in {n.lower() for n in COPIED} | {"main"}:
        raise ValueError(f"{install} has no mod folder {name}")
    return path


def unnamed_mods(install: Path, mods: list[Path]) -> list[str]:
    """Folders with archives that weren't named as mods."""
    named = {m.name.lower() for m in mods} | {"main"}
    return [p.name for p in sorted(install.iterdir(), key=_name)
            if p.is_dir() and p.name.lower() not in named and any(f.suffix.lower() == ".iwd" for f in p.iterdir())]


def executables(install: Path) -> list[Path]:
    """The multiplayer executable and renderer, for the names they load."""
    return [p for p in (find(install, n) for n in (EXECUTABLE, RENDERER)) if p is not None]


def staging_for(dest: Path) -> Path:
    return dest.parent / f".{dest.name}.cod2minify-partial"


def prepare(source: Path, dest: Path, replace: bool = False) -> Path:
    """Check a build can go from source to dest, and make the folder to write it in.

    dest must be missing or empty, or with replace, a previous build (one
    with cod2minify.ini at its root). Neither folder may be inside the other.
    """
    source, dest = source.resolve(), dest.resolve()
    main_directory(source)
    if dest == source or dest.is_relative_to(source) or source.is_relative_to(dest):
        raise ValueError(f"{dest} can't be the installation or inside it, or contain it")
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        if not replace:
            raise ValueError(f"{dest} already exists; pass --replace to replace a previous build")
        if not dest.is_dir() or find(dest, SETTINGS) is None:
            raise ValueError(f"{dest} isn't a cod2minify build (no {SETTINGS}); not replacing it")
    staging = staging_for(dest)
    if staging.exists():
        shutil.rmtree(staging)  # left over from a build that failed
    (staging / "main").mkdir(parents=True)
    return staging


def finish(staging: Path, dest: Path) -> None:
    """Move a finished build into place, replacing what was there."""
    dest = dest.resolve()
    old = dest.parent / f".{dest.name}.cod2minify-old"
    if dest.exists():
        if old.exists():
            shutil.rmtree(old)
        dest.rename(old)
    staging.rename(dest)
    if old.exists():
        shutil.rmtree(old)


def copy_game_files(source: Path, dest: Path) -> None:
    """Copy what multiplayer runs on, besides the archives."""
    for name in COPIED:
        path = find(source, name)
        if path is None:
            continue
        if path.is_dir():
            shutil.copytree(path, dest / path.name)
        else:
            shutil.copy2(path, dest / path.name)


# What the game writes into main and mod folders as it runs: logs, player profiles, a memory usage cache.
_USER_DATA = ("*.log", "players", "hunkusage.dat")


def copy_mod(mod: Path, dest: Path, archives: bool = True) -> None:
    """Copy a mod's folder, without what the game wrote there, and optionally without its archives."""
    ignore = _USER_DATA + (() if archives else ("*.iwd", "*.IWD"))
    shutil.copytree(mod, dest, ignore=shutil.ignore_patterns(*ignore), dirs_exist_ok=True)


def left_out(source: Path, mods: list[Path] = ()) -> list[str]:
    """What a build didn't copy: everything at the root but the game's files and mods, and main's loose files."""
    copied = {n.lower() for n in COPIED} | {"main"} | {m.name.lower() for m in mods}
    out = [p.name + ("/" if p.is_dir() else "") for p in sorted(source.iterdir(), key=_name) if p.name.lower() not in copied]
    main = main_directory(source)
    out += [f"{main.name}/{p.name}" + ("/" if p.is_dir() else "") for p in sorted(main.iterdir(), key=_name)
            if p.suffix.lower() != ".iwd"]
    return out


def _name(path: Path) -> str:
    return path.name.lower()


def settings_text(preset: str) -> str:
    return (
        "; Settings for cod2minify.asi. Keep this file next to it, beside the game's executable.\n"
        "[cod2minify]\n"
        "; crispy: the look crispy builds are made for. Anything else leaves the look alone.\n"
        f"preset={preset}\n"
    )


def launcher_text() -> str:
    lines = [
        "@echo off",
        "rem Starts the game with the settings this crispy build is made for: anisotropic filtering,",
        "rem which cod2minify.asi magnifies with point filtering (crisp up close, no shimmer at a distance),",
        "rem full-resolution textures, and no glow, distortion or soft particles.",
        "rem Extra arguments are passed on, e.g. ZZZ_CRISPY.bat +connect 192.168.1.10",
        'cd /d "%~dp0"',
        'start "" CoD2MP_s.exe ^',
        *(f"  +set {name} {value} ^" for name, value in CRISPY_SETTINGS),
        "  %*",
    ]
    return "\r\n".join(lines) + "\r\n"


def write_additions(dest: Path, preset: str, crispy: bool, hook: Path | None) -> None:
    """The hook, its settings and, for crispy builds, the launcher."""
    (dest / SETTINGS).write_text(settings_text(preset), newline="\r\n")
    if hook is not None:
        shutil.copy2(hook, dest / HOOK)
    if crispy:
        (dest / LAUNCHER).write_bytes(launcher_text().encode())
