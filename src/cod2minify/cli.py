"""Command-line interface."""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

from cod2minify import density, overlay, report
from cod2minify.analysis import Analyzer, Result
from cod2minify.bake import bake_sources
from cod2minify.build import build_clear, build_remove
from cod2minify.check import check
from cod2minify.models import Simplifier
from cod2minify.modify import Crispy, detail_maps, is_material, texture_roles, xmodel_lod_names
from cod2minify.roots import add_stock_roots
from cod2minify.vfs import FileSystem

EXECUTABLES = ("CoD2MP_s.exe", "gfx_d3d_mp_x86_s.dll")


def analyze(directory: Path, overlays: list[Path] = ()) -> tuple[FileSystem, Result, int]:
    """Analyze a main directory, optionally with overlays on top."""
    fs = FileSystem.from_directory(directory, overlays)
    analyzer = Analyzer(fs)
    executables = [p for p in (directory.parent / n for n in EXECUTABLES) if p.exists()]
    maps = add_stock_roots(analyzer, executables)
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
    fs, result, maps = analyze(args.directory, args.overlay)
    report.write(args.out, fs, result)
    print(f"{maps} maps")
    print(report.summary(fs, result))
    if args.overlay:
        base_fs, base, _ = analyze(args.directory)
        comparison = overlay.compare(fs, result, set(report.kept_files(base_fs, base)), set(base.unresolved))
        overlay.write(args.out, fs, result, comparison)
        print(overlay.summary(fs, comparison))
        base_fs.close()
    print(f"wrote {args.out}")
    fs.close()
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


def model_errors(fs: FileSystem, keep: set[str], error: float) -> dict[str, float]:
    """The error to simplify each kept model's finest geometry to, in its own units.

    Maps place models at their own scales (misc_model's modelscale), so the
    error is divided by the largest one, as for texel density; geometry
    shared by several models takes the largest over all of them. First-person
    models are left alone: they're always right in front of the camera, the
    stock game never reduced them, and details like iron sights have to line
    up exactly.
    """
    placed = defaultdict(Counter)
    for name in sorted(keep):
        if name.startswith("maps/mp/") and name.endswith(".d3dbsp"):
            density.placed_scales(fs.read(name), placed)
    simplify, first_person = {}, set()
    for name in keep:
        if name.startswith("xmodel/") and name in fs:
            try:
                lods = xmodel_lod_names(fs.read(name))
            except (ValueError, IndexError):
                continue
            surfaces = f"xmodelsurfs/{lods[0].lower()}" if lods else None
            if surfaces in keep:
                if name.startswith("xmodel/viewmodel_"):
                    first_person.add(surfaces)
                else:
                    scale = max(placed.get(name.lower()) or [1.0])
                    simplify[surfaces] = max(simplify.get(surfaces, 0.0), scale)
    return {surfaces: error / scale for surfaces, scale in simplify.items() if surfaces not in first_person}


def cmd_build(args: argparse.Namespace) -> int:
    fs, result, _ = analyze(args.directory, args.overlay)
    keep = set(report.kept_files(fs, result))
    sources = list(fs.base)
    modify = None
    if args.modify == "crispy":
        materials = [fs.read(name) for name in sorted(keep) if is_material(name)]
        crispy = Crispy(texture_roles(materials))
        crispy.texture_sides = density.plan_for(fs, keep, args.texel_density)
        crispy.flat_details = detail_maps(materials)
        crispy.bakes = bake_sources(materials, fs.__contains__)
        crispy.read = fs.read
        if crispy.single_lod:
            keep -= coarser_lods(fs, keep)
        if args.model_error > 0:
            crispy.model_errors = model_errors(fs, keep, args.model_error)
            crispy.model_part_error = args.model_part_error
            crispy.model_normal_weight = args.model_normal_weight
            crispy.simplifier = Simplifier()
        modify = crispy
    fs.close()
    if args.mode == "remove":
        if args.compress or args.modify:
            raise SystemExit("--compress and --modify only work with --mode clear")
        reports = build_remove(sources, args.out, keep)
    else:
        reports = build_clear(sources, args.out, keep, profile=args.compress, modify=modify, jobs=args.jobs)
        fs.close()  # baking reopens source archives to read normal and specular maps
    mib = 2**20
    for r in reports:
        state = f"{r.output_size / mib:8.1f} MiB" if r.output_size else "   deleted"
        print(f"  {r.name:30} {r.kept:6} of {r.entries:6} files  {r.source_size / mib:8.1f} -> {state}")
    total_in = sum(r.source_size for r in reports)
    total_out = sum(r.output_size for r in reports)
    print(f"{total_in / mib:.1f} MiB -> {total_out / mib:.1f} MiB in {args.out}")
    if args.overlay:
        print("overlay archives are not modified; ship them as they are")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    hits, checked = check(args.build, args.logs)
    if not checked:
        print("No file opens found in the logs. Run the game with +set fs_debug 1 +set logfile 1.", file=sys.stderr)
        return 2
    print(f"{checked} file opens checked against {args.build}")
    if not hits:
        print("no cleared files were opened")
        return 0
    print(f"{len(hits)} cleared files were opened; rebuild with the map or mod that needs them as an overlay:")
    for hit in hits:
        print(f"  {hit.archive}: {hit.name}  ({hit.log.name})")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cod2minify")
    sub = parser.add_subparsers(dest="command", required=True)

    index = sub.add_parser("index", help="summarize the archives in a game directory")
    index.add_argument("directory", type=Path)
    index.set_defaults(func=cmd_index)

    resolve = sub.add_parser("resolve", help="show which archive a file resolves to")
    resolve.add_argument("directory", type=Path)
    resolve.add_argument("name")
    resolve.set_defaults(func=cmd_resolve)

    overlay_help = "custom maps or a mod on top of the base game: an .iwd file or a directory of them (repeatable)"

    analyze_cmd = sub.add_parser("analyze", help="find every file multiplayer can load")
    analyze_cmd.add_argument("directory", type=Path, help="the game's main directory")
    analyze_cmd.add_argument("--out", type=Path, default=Path("out"), help="where to write CSV results")
    analyze_cmd.add_argument("--overlay", type=Path, action="append", default=[], help=overlay_help)
    analyze_cmd.set_defaults(func=cmd_analyze)

    build = sub.add_parser("build", help="write minified copies of the archives")
    build.add_argument("directory", type=Path, help="the game's main directory (read only)")
    build.add_argument("out", type=Path, help="where to write the minified archives")
    build.add_argument("--overlay", type=Path, action="append", default=[], help=overlay_help)
    build.add_argument(
        "--mode", choices=("clear", "remove"), default="clear",
        help="clear: keep every index entry, clear unneeded data (default; still matches stock servers); "
        "remove: remove unneeded entries entirely (smaller; everyone must use the same build)",
    )
    build.add_argument(
        "--compress", choices=("zstd", "best", "lzma"),
        help="recompress kept files where smaller: zstd everywhere, the best codec per file type, or "
        "(experimental, slow to load) LZMA everywhere (needs the compress extras; the game needs the cod2minify hook)",
    )
    build.add_argument(
        "--modify", choices=("crispy",),
        help="make lossy changes to kept files: crispy sizes textures by texel density, flattens normal and specular maps, "
        "and resamples sounds to 22 kHz (everyone, the server included, needs the same build)",
    )
    build.add_argument(
        "--texel-density", type=float, default=1.0,
        help="with --modify crispy: texels per world unit to size textures for (default 1, Quake's texture scale)",
    )
    build.add_argument(
        "--model-error", type=float, default=2.0,
        help="with --modify crispy: simplify models to this geometric error in world units, except first-person "
        "models (default 2; 0 to keep models as they are; needs simplify/build/simplify.exe)",
    )
    build.add_argument(
        "--model-part-error", type=float, default=0.2,
        help="with --modify crispy: cap the error of each part of a model at this fraction of its width, "
        "so small parts keep their shape (default 0.2; 0 for no cap)",
    )
    build.add_argument(
        "--model-normal-weight", type=float, default=0.5,
        help="with --modify crispy: world units of error that a unit change of normal counts as, "
        "so curved shapes keep their shading (default 0.5; 0 to ignore normals)",
    )
    build.add_argument(
        "--jobs", type=int, default=os.cpu_count() or 1,
        help="worker processes for --compress and --modify (default: one per CPU); fewer run at once "
        "when memory is short, and the result is the same either way",
    )
    build.set_defaults(func=cmd_build)

    check_cmd = sub.add_parser("check", help="find cleared files that the game opened, from fs_debug logs")
    check_cmd.add_argument("build", type=Path, help="the minified main directory the game ran with")
    check_cmd.add_argument("logs", type=Path, nargs="+", help="console logs written with fs_debug 1")
    check_cmd.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    return args.func(args)
