"""Command-line interface."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from cod2minify import density, install, overlay, report
from cod2minify.analysis import Analyzer, Result
from cod2minify.bake import bake_sources
from cod2minify.build import ArchiveReport, build_clear, build_remove
from cod2minify.check import check
from cod2minify.modify import Crispy, detail_maps, is_material, texture_roles, xmodel_lod_names
from cod2minify.roots import add_stock_roots
from cod2minify.vfs import FileSystem

# Where a checkout keeps the hook, built or downloaded from a release.
DEFAULT_HOOK = Path(__file__).resolve().parents[2] / "hook" / "build" / install.HOOK


def analyze(game: Path, mod: Path | None = None) -> tuple[FileSystem, Result, int]:
    """Analyze an installation's main folder, or main with a mod on top."""
    fs = FileSystem.from_directory(install.main_directory(game), [mod] if mod else [])
    analyzer = Analyzer(fs)
    maps = add_stock_roots(analyzer, install.executables(game))
    return fs, analyzer.run(), len(maps)


def cmd_index(args: argparse.Namespace) -> int:
    fs = FileSystem.from_directory(args.directory)
    if not fs.archives:
        print(f"No .iwd files found in {args.directory}", file=sys.stderr)
        return 1
    print(f"{len(fs.archives)} archives, {len(fs)} unique files, {len(fs.duplicates())} shadowed names")
    for archive in reversed(fs.archives):
        print(f"  {archive.name}")
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    fs = FileSystem.from_directory(args.directory)
    entry = fs.resolve(args.name)
    if entry is None:
        print(f"{args.name}: not found", file=sys.stderr)
        return 1
    print(f"{entry.name}: {entry.archive.name} ({entry.uncompressed_size} bytes, crc {entry.crc:08x})")
    for loser in reversed(fs.shadowed(args.name)):
        print(f"  shadows {loser.archive.name}")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    try:
        install.main_directory(args.input)
        mods = [install.mod_directory(args.input, name) for name in args.mod]
    except ValueError as e:
        print(f"cod2minify: {e}", file=sys.stderr)
        return 2
    fs, result, maps = analyze(args.input)
    report.write(args.out, fs, result)
    print(f"{maps} maps")
    print(report.summary(fs, result))
    base_keep, base_unresolved = set(report.kept_files(fs, result)), set(result.unresolved)
    fs.close()
    for mod in mods:
        mod_fs, mod_result, _ = analyze(args.input, mod)
        out = args.out / mod.name
        report.write(out, mod_fs, mod_result)
        comparison = overlay.compare(mod_fs, mod_result, base_keep, base_unresolved)
        overlay.write(out, mod_fs, mod_result, comparison)
        print(f"{mod.name}: {overlay.summary(mod_fs, comparison)}")
        mod_fs.close()
    print(f"wrote {args.out}")
    return 0


def coarser_lods(fs: FileSystem, keep: set[str]) -> set[str]:
    """Geometry that only the coarser levels of detail of kept models use."""
    finest, coarser = set(), set()
    for name in keep:
        if name.startswith("xmodel/") and name in fs:
            try:
                lods = [f"xmodelsurfs/{lod.lower()}" for lod in xmodel_lod_names(fs.read(name))]
            except (ValueError, IndexError):
                continue
            finest.update(lods[:1])
            coarser.update(lods[1:])
    return coarser - finest


def build_options(args: argparse.Namespace) -> tuple[str | None, bool, float | None]:
    """The compression profile, whether to make crispy changes, and the texel density, from a preset and overrides."""
    preset = install.PRESETS[args.preset]
    if args.texel_density is not None and not preset.crispy:
        raise ValueError("--texel-density only applies to the crispy preset")
    profile = preset.compress if args.compress is None else None if args.compress == "none" else args.compress
    if args.mode == "remove" and (profile or preset.crispy):
        raise ValueError("--mode remove only works with the lossless preset and --compress none")
    return profile, preset.crispy, args.texel_density or preset.texel_density


def cmd_build(args: argparse.Namespace) -> int:
    try:
        profile, crispy, texel_density = build_options(args)
        install.main_directory(args.input)
        mods = [install.mod_directory(args.input, name) for name in args.mod]
        hook = None
        if profile or crispy:
            hook = args.hook or DEFAULT_HOOK
            if not hook.is_file():
                raise ValueError(f"the build needs {install.HOOK}, which isn't at {hook}: download it from a release, "
                                 "build it with hook/build.sh, or pass --hook")
        staging = install.prepare(args.input, args.output, args.replace)
    except ValueError as e:
        print(f"cod2minify: {e}", file=sys.stderr)
        return 2
    try:
        reports, copied = build_into(args.input, staging, mods, profile, texel_density if crispy else None,
                                     args.mode, args.jobs)
        install.copy_game_files(args.input, staging)
        install.write_additions(staging, args.preset, crispy, hook)
        install.finish(staging, args.output)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    mib = 2**20
    for r in reports:
        state = f"{r.output_size / mib:8.1f} MiB" if r.output_size else "   deleted"
        print(f"  {r.name:30} {r.kept:6} of {r.entries:6} files  {r.source_size / mib:8.1f} -> {state}")
    total_in = sum(r.source_size for r in reports)
    total_out = sum(r.output_size for r in reports)
    print(f"archives: {total_in / mib:.1f} MiB -> {total_out / mib:.1f} MiB")
    if copied:
        print("copied as they are: " + ", ".join(copied))
    size = sum(p.stat().st_size for p in args.output.rglob("*") if p.is_file())
    print(f"{args.preset} installation: {size / mib:.1f} MiB in {args.output}")
    if crispy:
        print(f"start it with {install.LAUNCHER} for the settings it's made for")
    skipped = install.left_out(args.input, mods)
    if skipped:
        print("not copied: " + ", ".join(skipped))
    unnamed = install.unnamed_mods(args.input, mods)
    if unnamed:
        print("to include a mod, name it with --mod (e.g. --mod " + unnamed[0] + ")")
    return 0


def build_into(game: Path, dest: Path, mods: list[Path], profile: str | None, texel_density: float | None,
               mode: str = "clear", jobs: int = 1) -> tuple[list[ArchiveReport], list[str]]:
    """Write the minified archives of an installation's main folder and mods into dest.

    Each mod is analyzed on top of main, on its own, since only one runs at
    a time; main's archives keep what main or any mod needs. Without
    texel_density, the build is lossless: archives that aren't stock (custom
    maps, mods) are copied as they are, since servers offer them to players
    as downloads and stock clients can't read recompressed ones. With it,
    the build is crispy, and every archive gets the same treatment.

    Returns a report per archive written, and what was copied as it is.
    """
    crispy = texel_density is not None
    main = install.main_directory(game)
    keeps: dict[Path | None, set[str]] = {}
    for mod in [None, *mods]:
        fs, result, _ = analyze(game, mod)
        keeps[mod] = set(report.kept_files(fs, result))
        fs.close()
    main_keep = set().union(*keeps.values())
    # A crispy build sizes each texture for every use, in main and in any mod.
    combined = FileSystem.from_directory(main, mods)
    plan = density.plan_for(combined, main_keep, texel_density) if crispy else None

    reports, copied = [], []
    main_fs = FileSystem.from_directory(main)
    sources = [a for a in main_fs.base if crispy or install.is_stock_archive(a)]
    for archive in main_fs.base:
        if archive not in sources:
            shutil.copy2(archive, dest / "main" / archive.name)
            copied.append(f"main/{archive.name}")
    reports += write_archives(main_fs, combined, sources, dest / "main", main_keep, profile, plan, mode, jobs)
    for mod in mods:
        if not crispy:
            install.copy_mod(mod, dest / mod.name)
            copied.append(f"{mod.name}/")
            continue
        install.copy_mod(mod, dest / mod.name, archives=False)
        mod_fs = FileSystem.from_directory(main, [mod])
        for r in write_archives(mod_fs, mod_fs, mod_fs.overlays, dest / mod.name, keeps[mod], profile, plan, mode, jobs):
            r.name = f"{mod.name}/{r.name}"
            reports.append(r)
    combined.close()
    return reports, copied


def write_archives(fs: FileSystem, materials_fs: FileSystem, sources: list[Path], dest: Path, keep: set[str],
                   profile: str | None, plan: tuple | None, mode: str, jobs: int) -> list[ArchiveReport]:
    """Minify some of a filesystem's archives into dest.

    With a texel density plan, kept files get the crispy changes, with
    texture roles and bakes from the materials in materials_fs (which also
    sees what mods use main's textures for).
    """
    modify = None
    if plan is not None:
        materials = [materials_fs.read(name) for name in sorted(keep) if is_material(name) and name in materials_fs]
        modify = Crispy(texture_roles(materials))
        modify.texture_sides, modify.texture_blocks = plan
        modify.flat_details = detail_maps(materials)
        modify.bakes = bake_sources(materials, fs.__contains__)
        modify.read = fs.read
        if modify.single_lod:
            keep = keep - coarser_lods(fs, keep)
    fs.close()
    if mode == "remove":
        return build_remove(sources, dest, keep)
    reports = build_clear(sources, dest, keep, profile=profile, modify=modify, jobs=jobs)
    fs.close()  # baking reopens source archives to read normal and specular maps
    return reports


def cmd_check(args: argparse.Namespace) -> int:
    try:
        install.main_directory(args.build)
    except ValueError as e:
        print(f"cod2minify: {e}", file=sys.stderr)
        return 2
    logs = args.logs or game_logs(args.build)
    hits, checked = check(args.build, logs)
    if not checked:
        print("No file opens found in the logs. Run the game with +set fs_debug 1 +set logfile 1.", file=sys.stderr)
        return 2
    print(f"{checked} file opens checked against {args.build}")
    if not hits:
        print("no cleared files were opened")
        return 0
    print(f"{len(hits)} cleared files were opened; rebuild with the mod or custom maps that need them:")
    for hit in hits:
        print(f"  {hit.archive}: {hit.name}  ({hit.log})")
    return 1


def game_logs(game: Path) -> list[Path]:
    """The console logs the game wrote in an installation's main and mod folders."""
    return sorted(p for p in game.glob("*/console_mp.log"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cod2minify")
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="write a minified installation")
    build.add_argument("-i", "--in", dest="input", type=Path, required=True,
                       help="the game's installation (only read)")
    build.add_argument("-o", "--out", dest="output", type=Path, required=True,
                       help="where to write the minified installation: a new or empty folder")
    build.add_argument(
        "--preset", choices=tuple(install.PRESETS), default="lossless",
        help="lossless: clear unneeded data and recompress with zstd, still playable with stock servers and clients "
        "(default); crispy: also make lossy changes for a late-90s look and recompress with the best codec per file "
        "type (everyone, the server included, needs the same build)",
    )
    build.add_argument("--mod", action="append", default=[], metavar="NAME",
                       help="a mod folder to include, as fs_game names it (repeatable); others are left out")
    build.add_argument("--replace", action="store_true", help="replace a previous build at the output folder")
    build.add_argument("--hook", type=Path, help=f"the {install.HOOK} to install (default: {DEFAULT_HOOK})")
    build.add_argument(
        "--compress", choices=("none", "zstd", "best", "lzma"),
        help="override the preset's compression: none (no hook needed), zstd everywhere, the best codec per file "
        "type, or (experimental, slow to load) LZMA everywhere",
    )
    build.add_argument(
        "--texel-density", type=float,
        help="with the crispy preset: texels per world unit to size textures for (default 2, Quake III's)",
    )
    build.add_argument(
        "--mode", choices=("clear", "remove"), default="clear",
        help="clear: keep every index entry, clear unneeded data (default; still matches stock servers); "
        "remove: remove unneeded entries entirely (smaller; everyone must use the same build; "
        "lossless preset with --compress none only)",
    )
    build.add_argument(
        "--jobs", type=int, default=os.cpu_count() or 1,
        help="worker processes for compression and lossy changes (default: one per CPU); fewer run at once "
        "when memory is short, and the result is the same either way",
    )
    build.set_defaults(func=cmd_build)

    check_cmd = sub.add_parser("check", help="find cleared files that the game opened, from fs_debug logs")
    check_cmd.add_argument("build", type=Path, help="the minified installation the game ran from")
    check_cmd.add_argument("logs", type=Path, nargs="*",
                           help="console logs written with fs_debug 1 (default: console_mp.log in main and mod folders)")
    check_cmd.set_defaults(func=cmd_check)

    analyze_cmd = sub.add_parser("analyze", help="find every file multiplayer can load, and why")
    analyze_cmd.add_argument("-i", "--in", dest="input", type=Path, required=True, help="the game's installation")
    analyze_cmd.add_argument("--mod", action="append", default=[], metavar="NAME",
                             help="also analyze a mod folder on top of main, into a folder of its own (repeatable)")
    analyze_cmd.add_argument("--out", type=Path, default=Path("out"), help="where to write CSV results")
    analyze_cmd.set_defaults(func=cmd_analyze)

    index = sub.add_parser("index", help="summarize the archives in a folder")
    index.add_argument("directory", type=Path)
    index.set_defaults(func=cmd_index)

    resolve = sub.add_parser("resolve", help="show which archive in a folder a file resolves to")
    resolve.add_argument("directory", type=Path)
    resolve.add_argument("name")
    resolve.set_defaults(func=cmd_resolve)

    args = parser.parse_args(argv)
    return args.func(args)
