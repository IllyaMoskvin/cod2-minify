"""Command-line interface."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cod2minify import report
from cod2minify.analysis import Analyzer
from cod2minify.roots import add_stock_roots
from cod2minify.vfs import FileSystem

EXECUTABLES = ("CoD2MP_s.exe", "gfx_d3d_mp_x86_s.dll")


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
    fs = FileSystem.from_directory(args.directory)
    analyzer = Analyzer(fs)
    executables = [p for p in (args.directory.parent / n for n in EXECUTABLES) if p.exists()]
    maps = add_stock_roots(analyzer, executables)
    result = analyzer.run()
    report.write(args.out, fs, result)
    print(f"{len(maps)} maps, {len(executables)} executables scanned")
    print(report.summary(fs, result))
    print(f"wrote {args.out}")
    fs.close()
    return 0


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

    analyze = sub.add_parser("analyze", help="find every file multiplayer can load")
    analyze.add_argument("directory", type=Path, help="the game's main directory")
    analyze.add_argument("--out", type=Path, default=Path("out"), help="where to write CSV results")
    analyze.set_defaults(func=cmd_analyze)

    args = parser.parse_args(argv)
    return args.func(args)
