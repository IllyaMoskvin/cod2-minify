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

Write minified copies of the archives (the source directory is only read):

```
python -m cod2minify build "C:\Games\COD2\main" build\main
```

The build keeps every archive's name and the order of its entries. Files that aren't needed are cleared: they keep their entry in the archive's index, with the same name, CRC and size, but no data, so each archive still describes the same set of files. Archives with nothing needed are deleted.

With `--mode remove`, unneeded entries are removed from the index instead. That's slightly smaller, but every archive's index changes, so everyone who plays together (the server included) needs the same build.

### Better compression (experimental)

`--compress` recompresses kept files where that's smaller. CRCs, sizes and entry order don't change, so the archives' checksums don't either. It needs the packages in the `compress` extra (`python -m pip install -e .[compress]`). There are three profiles:

- `zstd`: zstd for everything.
- `best`: the smallest of a few codecs per file type. Textures get their DXT blocks split into separate streams before zstd, maps get LZMA, WAV sounds get FLAC, and everything else gets zstd. Maps take longer to load than with `zstd`, since LZMA decodes more slowly.
- `lzma` (experimental): LZMA for everything, including WAV sounds. It's larger than `best` and adds several seconds of decoding to every map load, so it's only useful for comparing codecs.

Recompressing (and `--modify`, below) runs in one worker process per CPU by default. Each file's work is estimated up front, and workers only take on what fits in the memory that's free, so big files like maps run a few at a time while small ones run side by side. `--jobs` sets the number of workers; the archives come out the same either way.

The game can't read any of these on its own. `hook/` has a small plugin that teaches it to, built as `cod2minify.asi` for an ASI loader:

```
hook/build.sh
```

It needs a 32-bit MinGW-w64 toolchain, and downloads the decoders (zstd, the LZMA decoder from 7-Zip, and dr_flac) on first build. Copy `hook/build/cod2minify.asi` next to the game's executable, alongside an ASI loader. It only patches the v1.3 multiplayer executable, and does nothing if the code it expects isn't there. With the crispy preset (see "Lossy changes" below), it also patches the v1.3 renderer DLL's texture filtering, with the same checks.

The build also writes `hook/build/decode-check.exe`, which runs the plugin's decoders over a build's archives and checks every entry against its CRC:

```
hook/build/decode-check.exe build/main/*.iwd
```

### Lossy changes (experimental)

`--modify crispy` changes kept files for a simpler look and a smaller build. It needs the packages in the `modify` extra (`python -m pip install -e .[modify]`).

- Color maps used on 3D surfaces (found through the materials that use them) lose mip levels until one texel covers about the same world size everywhere: `--texel-density` texels per world unit, 1 by default, and twice that for first-person models. Each texture takes the power-of-two size that brings its least dense use closest to that target, so a texture shared by several materials isn't blurrier on any of them. Densities are measured from the triangles of the kept maps and models, with models measured at each scale the maps place them at. Textures that can't be measured are capped at 256 px.
- Detail maps become neutral gray. First, each is baked into the color maps that use it, tiled at each material's own scale, so a color map keeps as much detail as its size can show and the surface keeps its overall brightness. A color map shared by materials with different detail settings takes the most common one.
- Normal maps become flat and specular maps black. First, their information is baked into the color maps as cues that work under any lighting: recesses (mortar, cracks, seams) get darker and raised edges lighter, and raised edges on shiny parts get a highlight in the specular map's color, sharper where the specular map marks the part as glossy.
- Maps' directional lightmaps (four coefficients per color channel, blended by the normal map) become plain ones, and their vertices lose tangents and binormals. With flat normal maps, both look the same.
- Models keep only their finest level of detail, which is all the game draws with the community patch's `ForceMaxDetail`, and are simplified to a fixed geometric error: `--model-error` world units, 2 by default (0 keeps models as they are), divided by the largest scale the maps place a model at. First-person models aren't simplified: they're always close to the camera, and details like iron sights have to line up. Each part's error is also capped at a fraction of its width (`--model-part-error`, 0.2 by default), so small parts keep their shape. Texture coordinates count towards the error, so texture mapping doesn't stretch, and so do normals (`--model-normal-weight`, 0.5 by default), so curved shapes keep their shading; open borders are locked, so parts don't come apart; parts small enough to vanish are kept as they were; skinned models are simplified one bone at a time.
- WAVs are resampled to 22,050 Hz, and MP3s are re-encoded as mono at 22,050 Hz if `ffmpeg` is on the PATH.

- Images drawn on screen (menus, fonts, the HUD, loading screens) lose their mip levels, and their materials sample them with linear filtering whatever `r_textureMode` says, so text and icons stay readable at any resolution. An image that's also used on 3D surfaces is left alone.

Skies are left alone.

Modified files have new CRCs, so archive checksums change: everyone who plays together, the server included, needs the same build.

The hook (see "Better compression" above) can fix the texture filtering these builds are made for. Put a `cod2minify.ini` next to it with:

```
[cod2minify]
preset=crispy
```

Anisotropic filtering then magnifies textures with point filtering instead: crisp texels up close, and no shimmer at a distance. This also covers materials that ask for anisotropic filtering themselves, like the Opel Blitz trucks, which otherwise look blurry. Pair it with `+set r_textureMode anisotropic +set r_anisotropy 16`, and `+set r_picmip_manual 1 +set r_picmip 0` so the game doesn't pick a lower texture quality on its own and halve the textures again.

Model simplification uses [meshoptimizer](https://github.com/zeux/meshoptimizer) through a small helper, built with a 32-bit MinGW-w64 toolchain (it downloads meshoptimizer on first build):

```
simplify/build.sh
```

### Checking a build in game

The game never checks file data against the CRCs in an archive's index, so a file cleared by mistake isn't always reported: some file types load garbage without logging anything. To check a build, play with `+set fs_debug 1 +set logfile 1`, which logs every file the game opens, then compare the log with the build:

```
python -m cod2minify check build\main "C:\Games\COD2\main\console_mp.log"
```

This lists any cleared file the game opened, and exits with status 1 if there are any. The usual fix is to rebuild with the map or mod that needs them as an overlay.

### Custom maps

Pass custom maps (or a mod directory) with `--overlay`, as an `.iwd` file or a directory of them. Overlays take priority over the main directory, and their maps are analyzed along with the stock ones:

```
python -m cod2minify analyze "C:\Games\COD2\main" --overlay "C:\Games\COD2\mymod" --out out
```

This also writes `out/overlay.csv`, which sorts every file the overlay needs into:

- `provided`: the overlay ships it
- `covered`: the stock build already keeps it
- `new`: a stock file the stock build drops, which the overlay needs
- `unresolved`: referenced by the overlay but found nowhere

Building with the same `--overlay` restores the `new` files' data in the stock archives. The overlay archives themselves aren't modified.

Text formats are read conservatively: every name is tried against every kind of asset it could refer to, and names built at runtime are expanded over teams, maps and gametypes. This keeps a few extra files rather than risk dropping one the game needs.

## Development

```
python -m unittest discover -s tests
```
