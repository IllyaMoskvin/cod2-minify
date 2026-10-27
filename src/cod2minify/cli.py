"""Command-line interface."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cod2minify.vfs import FileSystem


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

    args = parser.parse_args(argv)
    return args.func(args)
