# cod2-minify

Tools for shrinking a Call of Duty 2 (PC, v1.3) multiplayer install by working out which game assets multiplayer can actually load, and rebuilding the game's `.iwd` archives without the rest.

No game files are included. You need your own installed copy of the game.

## Status

Early work in progress.

## Requirements

- Python 3.12+ (standard library only)

## Usage

Install from a checkout:

```
python -m pip install -e .
```

Summarize the archives in a game directory:

```
python -m cod2minify index "C:\Games\COD2\main"
```

Show which archive a file resolves to, and which archives it's shadowed in:

```
python -m cod2minify resolve "C:\Games\COD2\main" maps/mp/mp_toujane.gsc
```

Find every file multiplayer can load, starting from what the game loads on its own (menus, gametypes, weapons, maps, and names the executables use) and following references through maps, scripts, materials, models, effects, weapons and sound aliases:

```
python -m cod2minify analyze "C:\Games\COD2\main" --out out
```

This writes:

- `out/used.csv`: every file to keep, with the chain of references that kept it
- `out/unresolved.csv`: references to files that don't exist
- `out/errors.csv`: files that couldn't be read

Write trimmed copies of the archives (the source directory is only read):

```
python -m cod2minify build "C:\Games\COD2\main" build\main
```

The build keeps every archive's name and the order of its entries. Files that aren't needed keep their entry in the archive's index, with the same name, CRC and size, but no data, so each archive still describes the same set of files. Archives with nothing needed are left out.

Text formats are read conservatively: every name is tried against every kind of asset it could refer to, and names built at runtime are expanded over teams, maps and gametypes. This keeps a few extra files rather than risk dropping one the game needs.

## Development

```
python -m unittest discover -s tests
```
