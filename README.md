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

## Development

```
python -m unittest discover -s tests
```
