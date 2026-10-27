"""Write analysis results as CSV, and summarize them."""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from cod2minify.analysis import ALIAS, Result
from cod2minify.vfs import FileSystem


def kept_files(fs: FileSystem, result: Result) -> list[str]:
    return sorted(k for k in result.keep if not k.startswith(ALIAS) and k in fs)


def write(out: Path, fs: FileSystem, result: Result) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "used.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["IWD", "Path", "Size", "Reason"])
        for key in kept_files(fs, result):
            entry = fs.resolve(key)
            chain = result.chain(key)
            root_reason = result.keep[chain[0]][1]
            reason = " <- ".join(reversed(chain)) + f" <- ({root_reason})"
            w.writerow([entry.archive.name, entry.name, entry.compressed_size, reason])
    with open(out / "unresolved.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["Name", "Referenced by", "How"])
        for name, (parent, how) in sorted(result.unresolved.items()):
            w.writerow([name, parent, how])
    with open(out / "errors.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["Path", "Error"])
        for key, error in sorted(result.errors.items()):
            w.writerow([key, error])


def summary(fs: FileSystem, result: Result) -> str:
    kept = kept_files(fs, result)
    total = Counter()
    used = Counter()
    for name in fs.names():
        entry = fs.resolve(name)
        top = name.lower().split("/")[0] if "/" in name else "(root)"
        total[top] += entry.compressed_size
    for key in kept:
        top = key.split("/")[0] if "/" in key else "(root)"
        used[top] += fs.resolve(key).compressed_size
    mib = 2**20
    lines = [f"kept {len(kept)} of {len(fs)} files, {sum(used.values()) / mib:.1f} of {sum(total.values()) / mib:.1f} MiB stored"]
    for top, size in total.most_common(12):
        lines.append(f"  {top:16} {used[top] / mib:8.1f} / {size / mib:8.1f} MiB")
    lines.append(f"{len(result.unresolved)} unresolved references, {len(result.errors)} read errors")
    return "\n".join(lines)
