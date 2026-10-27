"""Sound alias tables (soundaliases/*.csv).

Scripts, weapons, effects and menus refer to sounds by alias name. One
alias can have several rows (variations), each naming a file under sound/.

Each row is either streamed (opened when played) or loaded (read into
memory when a map loads). Which maps load a row is controlled by its
loadspec column:

- blank: every map,
- a list of map names (or "all_mp"): only those,
- a list starting with "!": every map except those listed.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from cod2minify.vfs import FileSystem


@dataclass(frozen=True)
class AliasRow:
    alias: str
    file: str
    streamed: bool
    loadspec: tuple[str, ...]
    secondary: str
    table: str

    def loaded_on(self, mapname: str) -> bool:
        """Whether a map loads this row's file into memory when it starts."""
        if self.streamed:
            return False
        if not self.loadspec:
            return True
        names = [m.lstrip("!").lower() for m in self.loadspec]
        if self.loadspec[0].startswith("!"):
            return mapname.lower() not in names
        return mapname.lower() in names or "all_mp" in names


def _rows(table: str, text: str) -> list[AliasRow]:
    rows = [r for r in csv.reader(io.StringIO(text)) if r]
    header = next((r for r in rows if r[0].strip().lower() == "name"), None)
    if header is None:
        return []
    column = {h.strip().lower(): i for i, h in enumerate(header)}
    out = []
    for row in rows:
        if row is header or row[0].startswith("#") or len(row) <= column["file"]:
            continue
        row = row + [""] * (len(header) - len(row))
        get = lambda key: row[column[key]].strip() if key in column else ""  # noqa: E731
        file = get("file").replace("\\", "/")
        if not get("name") or not file or "." not in file or " " in file:
            continue  # documentation rows
        out.append(AliasRow(
            alias=get("name").lower(),
            file="sound/" + file,
            streamed=get("type").lower() == "streamed",
            loadspec=tuple(get("loadspec").split()),
            secondary=get("secondaryaliasname").lower(),
            table=table,
        ))
    return out


class AliasTable:
    """Every alias defined by every table the game reads."""

    def __init__(self, fs: FileSystem):
        self.tables = [n for n in fs.with_prefix("soundaliases/") if n.lower().endswith(".csv")]
        self.rows: dict[str, list[AliasRow]] = {}
        for table in self.tables:
            for row in _rows(table, fs.read(table).decode("latin-1")):
                self.rows.setdefault(row.alias, []).append(row)

    def __contains__(self, alias: str) -> bool:
        return alias.lower() in self.rows

    def get(self, alias: str) -> list[AliasRow]:
        return self.rows.get(alias.lower(), [])

    def loaded_on(self, mapname: str) -> list[AliasRow]:
        """Rows a map loads into memory when it starts, referenced or not."""
        return [r for rows in self.rows.values() for r in rows if r.loaded_on(mapname)]
