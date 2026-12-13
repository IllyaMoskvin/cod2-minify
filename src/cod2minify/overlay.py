"""What a mod needs from main.

Analysis runs twice: once on main's archives alone, and once with the mod's
archives on top (overlays, in the filesystem's terms). Every file the second
run keeps falls into one of three groups:

- provided: the mod ships it,
- covered: a build of main alone already keeps it,
- new: a file in main that a build of main alone drops, which the mod needs.

References the mod makes to files that exist nowhere are reported too.
"""

from __future__ import annotations

import csv
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from cod2minify.analysis import Result
from cod2minify.report import kept_files
from cod2minify.vfs import FileSystem


@dataclass
class Comparison:
    provided: list[str]
    covered: list[str]
    new: list[str]
    unresolved: dict[str, tuple[str, str]]


def compare(fs: FileSystem, result: Result, base_keep: set[str], base_unresolved: set[str]) -> Comparison:
    provided, covered, new = [], [], []
    for key in kept_files(fs, result):
        entry = fs.resolve(key)
        if fs.is_overlay(entry):
            provided.append(key)
        elif key in base_keep:
            covered.append(key)
        else:
            new.append(key)
    unresolved = {k: v for k, v in result.unresolved.items() if k not in base_unresolved}
    return Comparison(provided, covered, new, unresolved)


def write(out: Path, fs: FileSystem, result: Result, comparison: Comparison) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "mod.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["Group", "IWD", "Path", "Size", "Reason"])
        for group, keys in (("new", comparison.new), ("provided", comparison.provided), ("covered", comparison.covered)):
            for key in keys:
                entry = fs.resolve(key)
                chain = result.chain(key)
                w.writerow([group, entry.archive.name, entry.name, entry.compressed_size, " <- ".join(reversed(chain))])
        for name, (parent, how) in sorted(comparison.unresolved.items()):
            w.writerow(["unresolved", "", name, "", f"{parent} ({how})"])


def summary(fs: FileSystem, comparison: Comparison) -> str:
    mib = 2**20
    size = lambda keys: sum(fs.resolve(k).compressed_size for k in keys) / mib  # noqa: E731
    by_dir = Counter(k.split("/")[0] for k in comparison.new)
    lines = [
        f"provided by the mod: {len(comparison.provided)} files, {size(comparison.provided):.1f} MiB",
        f"covered by main alone: {len(comparison.covered)} files",
        f"needed from main: {len(comparison.new)} files, {size(comparison.new):.1f} MiB"
        + (f" ({', '.join(f'{d} {n}' for d, n in by_dir.most_common(6))})" if by_dir else ""),
        f"unresolved: {len(comparison.unresolved)}",
    ]
    return "\n".join(lines)
