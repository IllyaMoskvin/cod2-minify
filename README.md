# cod2-minify

![Screenshot of the crispy build](docs/banner.png)

Shrinks a Call of Duty 2 (PC, v1.3) multiplayer installation down to what multiplayer actually needs. It reads your installation and writes a minified one elsewhere, with one of two presets:

- **Lossless** (default): 627 MiB, down from 3.5 GiB. Files multiplayer never loads are cleared (their entries stay in the archive, without data), and the rest are recompressed without changing their contents. It still plays with stock servers and clients, even pure ones (`sv_pure 1`).
- **Crispy**: 175 MiB, small enough for a [Mini CD](https://en.wikipedia.org/wiki/Mini_CD). Lossy changes give the game the look of a late-90s shooter: low-resolution textures with crisp texels, bumps and highlights baked into the color, one level of detail per model, and 22 kHz sound. Everyone who plays together, the server included, needs the same build.

No game files are included. You need your own installed copy of the game, patched to v1.3.

> [!IMPORTANT]
> **Companion article:** [Call of Duty 2 multiplayer in 185 MiB](https://imoskvin.com/blog/cod2mp-one-cd/) explains how it all works.

## Installation

You need Python 3.12 or later.

1. Clone this repository and install it with its dependencies:

   ```
   git clone https://github.com/IllyaMoskvin/cod2-minify
   cd cod2-minify
   python -m pip install -e .
   ```

   With [uv](https://docs.astral.sh/uv/), `uv sync` does the same from `uv.lock`, and `uv run cod2minify` runs the tool.

2. Download `cod2minify.asi` from the [latest release](https://github.com/IllyaMoskvin/cod2-minify/releases/latest) into `hook/build/`. This is the plugin (the "hook") that lets the game read the recompressed archives. (See [Building the hook](#building-the-hook) to build it yourself.)

3. Download [ddraw-Win32.zip](https://github.com/ThirteenAG/Ultimate-ASI-Loader/releases/download/Win32-latest/ddraw-Win32.zip) from [Ultimate ASI Loader](https://github.com/ThirteenAG/Ultimate-ASI-Loader). Builds don't include it: copy its `ddraw.dll` into each build, next to `CoD2MP_s.exe`, so the game loads `cod2minify.asi`.

4. Optionally, put [ffmpeg](https://ffmpeg.org/) on your `PATH`. Crispy builds use it to re-encode MP3s; without it, MP3s are left as they are.

## Usage

```
cod2minify build -i "C:\Games\COD2" -o "D:\COD2 lossless"
cod2minify build -i "C:\Games\COD2" -o "D:\COD2 crispy" --preset crispy
```

The output folder must be new or empty. To rebuild over a previous build, add `--replace`; it only replaces a folder that cod2minify wrote. Your installation is never modified. The build is written to a temporary folder next to the output folder and moved into place when it finishes, so a failed build leaves nothing behind.

A build contains what multiplayer runs on:

- `CoD2MP_s.exe`, `gfx_d3d_mp_x86_s.dll`, `mss32.dll` and `miles/`
- `cod.bmp`, `codlogo.bmp` and `localization.txt`
- the minified archives in `main/`
- `cod2minify.asi` and its settings, `cod2minify.ini`
- for crispy builds, `ZZZ_CRISPY.bat`, which starts the game with the settings the build is made for

Everything else is left out: PunkBuster, the docs, the singleplayer executable, other plugins and patches, player profiles, logs. The build prints what it left out, and you can copy anything you want to keep yourself.

### Playing

Copy `ddraw.dll` (see [Installation](#installation)) into the build's folder, next to `CoD2MP_s.exe`. Servers need it too, since they read the same archives.

Start a crispy build with `ZZZ_CRISPY.bat`. It passes these settings, plus any arguments you give it (e.g. `ZZZ_CRISPY.bat +connect 192.168.1.10`):

| Setting | Why |
| --- | --- |
| `r_textureMode anisotropic` | The plugin uses point filtering up close (crisp texels) and anisotropic filtering at a distance (no shimmer) |
| `r_anisotropy 16` | Keeps surfaces at grazing angles sharp |
| `r_picmip_manual 1`, `r_picmip 0` | The build already shrinks textures; this stops the game from halving them further |
| `r_glow 0` | No glow |
| `r_distortion 0` | No heat haze or other distortion effects |
| `r_zFeather 0` | Hard particle edges |

The plugin only changes filtering in crispy builds. In lossless builds, it just reads the archives.

### Custom maps and mods

Archives in `main` that the game didn't ship, like custom maps, are part of every build. A mod folder (the folder you'd set with `fs_game`) is left out unless you add it with `--mod`:

```
cod2minify build -i "C:\Games\COD2" -o "D:\COD2 lossless" --mod mymod --mod othermod
```

Each mod is analyzed separately, together with `main`. A stock file is kept if `main` or any of the named mods needs it.

With `sv_pure 1`, the game sends clients the checksums and names of every archive in one string of at most 1,024 characters. A mod with several archives can push that string past the limit, on a stock install as well as a minified one, and clients then fail with "iwd sum/name mismatch". Using fewer, larger archives, or `sv_pure 0`, avoids it.

In lossless builds, custom archives and mods are copied unchanged, because servers offer them to players as downloads and a stock client couldn't read a recompressed one. They still decide which stock files are kept. In crispy builds, they're cleared, recompressed and changed just like the stock archives.

## Playing with others

**Lossless builds** keep every archive's checksum, so a lossless client can join a stock server, and a stock client can join a lossless server, even with `sv_pure 1`. Recompressed archives keep their checksums too, since checksums come from the CRCs of the uncompressed files, but the game needs the plugin to read them. For a build that needs no plugin at all, add `--compress none` (it's larger).

**Crispy builds** change files, so on a pure server everyone needs the same build, the server included. To mix builds, the server needs `sv_pure 0`.

PunkBuster isn't included in either.

## Checking a build in game

The game never checks file data against the CRCs in an archive's index, so a file cleared by mistake isn't always reported: some file types load garbage without logging anything. To check a build, play it with `+set fs_debug 1 +set logfile 1`, which logs every file the game opens, then compare the logs with the build:

```
cod2minify check "D:\COD2 lossless"
```

This reads `console_mp.log` in `main` and in each mod folder (or any log files you pass after the build folder), lists any cleared file the game opened, and exits with status 1 if there are any. The usual fix is to rebuild with the mod that needs them.

## What the presets do

Both presets start by working out which files multiplayer can load. Analysis starts from what the game loads on its own (menus, gametypes, weapons, maps, and file names built into the executables) and follows references through maps, scripts, materials, models, effects, weapons and sound aliases. Text formats are read conservatively: every name is tried against every kind of asset it could refer to, and names built at runtime are expanded over teams, maps and gametypes. This keeps a few extra files rather than risk dropping one the game needs.

### Lossless

Every archive that's kept keeps its name and the order of its entries. Files that aren't needed are cleared: they keep their entry in the archive's index, with the same name, CRC and size, but no data, so each archive still describes the same set of files. Archives with nothing needed are deleted.

Kept files are recompressed with zstd where that's smaller. CRCs, sizes and entry order don't change, so neither do the archives' checksums.

### Crispy

On top of clearing files, crispy builds change kept files for a simpler look and a smaller build, and recompress them with whichever codec suits each file type best: textures get their DXT blocks split into separate streams before zstd, level files (`.d3dbsp`) get LZMA, WAV sounds get FLAC, and everything else gets zstd.

- Color maps used on 3D surfaces lose mip levels until one texel covers about the same world size everywhere: 2 texels per world unit, Quake III's density. Each texture takes the power-of-two size that brings its least dense use closest to that target, so a texture shared by several materials isn't blurrier on any of them. Densities are measured from the triangles of the kept levels and models, with models measured at each scale the levels place them at. Character textures aim a little finer, and first-person models at twice the target. Where part of a texture atlas is much denser than the rest, like a face next to a uniform, that part is averaged into 2×2, 4×4 or 8×8 blocks to match. Textures that can't be measured are capped at 256 px.
- Detail maps are baked into the color maps that use them, tiled at each material's own scale, then replaced with neutral gray. A color map keeps as much detail as its size can show, and the surface keeps its overall brightness.
- Normal and specular maps are baked into the color maps, then replaced with flat normals and black. The bakes are cues that work under any lighting: recesses (mortar, cracks, seams) get darker and raised edges lighter, and raised edges on shiny parts get a highlight in the specular map's color.
- Levels' directional lightmaps become plain ones, and their vertices lose tangents and binormals. With flat normal maps, this has no added visual impact.
- Models keep only their most detailed version, which takes over the fade-out distance of the least detailed one, so models still fade out at the same range. Their vertices lose tangents and binormals too.
- WAVs are resampled to 22,050 Hz, and MP3s are re-encoded as mono at 22,050 Hz if `ffmpeg` is on the `PATH`.
- Images drawn on screen (menus, fonts, the HUD, loading screens) lose their mip levels and are always drawn with linear filtering, regardless of `r_textureMode`, so text and icons stay readable at any resolution.

Skies are left alone.

## Advanced options

These override a preset's choices:

- `--compress none|zstd|best|lzma`: the compression. `best` is the crispy preset's mix of codecs, and it works for lossless builds too, though levels take longer to load. `lzma` (experimental) uses LZMA for everything: it's larger than `best` and adds several seconds of decoding to every level load, so it's only useful for comparing codecs.
- `--texel-density N`: for crispy builds, the texels per world unit to size textures for.
- `--mode remove`: remove unneeded entries from the archives' indexes instead of clearing them. That's slightly smaller, but every archive's checksum changes, so everyone who plays together needs the same build. Lossless preset with `--compress none` only.
- `--jobs N`: worker processes for compression and lossy changes, one per CPU by default. Each file's work is estimated up front, and workers only take on what fits in the memory that's free, so big files like levels run a few at a time while small ones run side by side. The archives come out the same either way.
- `--hook PATH`: the `cod2minify.asi` to install, if it isn't in `hook/build/`.

To see what analysis keeps and why, without building:

```
cod2minify analyze -i "C:\Games\COD2" --mod mymod --out report
```

This writes `used.csv` (every file to keep, with the chain of references that kept it), `unresolved.csv` (references to files that don't exist) and `errors.csv` (files that couldn't be read) for `main`. For each mod, it writes the same into a folder of its own, plus `mod.csv`, which sorts every file the mod needs into:

- `provided`: the mod ships it
- `covered`: a build of `main` alone already keeps it
- `new`: a stock file that a build of `main` alone clears, which the mod needs
- `unresolved`: referenced by the mod but found nowhere

## Development

Run the tests:

```
python -m unittest discover -s tests
```

`index` summarizes the archives in a folder, and `resolve` shows which archive a file resolves to and which ones it shadows:

```
cod2minify index "C:\Games\COD2\main"
cod2minify resolve "C:\Games\COD2\main" maps/mp/mp_toujane.gsc
```

### Building the hook

`hook/` has the plugin's source. It only patches the v1.3 multiplayer executable and renderer, and does nothing if the code it expects isn't there. To build it, you need a 32-bit MinGW-w64 toolchain:

```
hook/build.sh
```

This downloads the decoders (zstd, the LZMA decoder from 7-Zip, and dr_flac) on first build, and writes `hook/build/cod2minify.asi`. Pushing a tag like `v1.0.0` builds it on GitHub and publishes it as a release.

The build also writes `hook/build/decode-check.exe`, which runs the plugin's decoders over a build's archives and checks every entry against its CRC:

```
hook/build/decode-check.exe "D:/COD2 lossless/main/"*.iwd
```
