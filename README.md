# Godot terrain water-feature generator

Generates game maps whose rivers and lakes come out of an approximate physical
model, exported to M Terrain and Waterways in Godot. Water rendering is out of
scope.

**The rule:** inputs are causes (uplift, rock hardness, rainfall, sea level,
faults, dams). River and lake shapes are outputs. Believable maps matter here,
not scientific prediction.

## Status

The numbers now pass reliably: on 24 held-back seeds, 22 maps pass and all meet
the must-haves. Your visual review is still open. See
[where maps stand](docs/definition-of-done.md#where-current-maps-stand).

| Piece | What it does | Gap |
| --- | --- | --- |
| `landscape` | Erosion, valley fill, meandering rivers sized by flow and a landslide-dammed lake | Lakes longer and more branched than real ones; busier slopes than real hills |
| `export-godot` | M Terrain heights, Waterways paths, lake mesh | Plain materials, unbaked water |
| `window` | A river, junction or lake square at half-metre detail for a game | Fine ground detail is noise |
| [`addons/terrain_water`](addons/terrain_water/README.md) | Godot plugin: the model in C# and a node that generates a map | Plain preview; one square, no streaming |
| `generate` | Earlier Landlab catchment model | Starts from a prescribed valley and bowl |
| `meander` | Earlier meanderpy migration experiment | Terrain never constrains the river |

## Roadmap

The first target is one case: a 4 km hill-country river valley with a lake.

1. **Define done** (agreed): see [definition of done](docs/definition-of-done.md).
2. **Build the landscape** (done): erosion and valley fill from causes.
3. **Derive water from terrain** (done): flow sets width and depth; a landslide
   makes the lake.
4. **Add meanders** (done): bends grow where the slope is gentle and stop at
   valley walls.
5. **Export and judge**, with better materials and your eyes on the fixed views.

Coasts, bays and swamps come after this passes. Every task should move one of
the checks from step 1, and artifacts get fixed in the model, not by a cleanup
pass.

## Setup

Dependencies come from conda-forge and pinned GitHub sources, not PyPI. You need
Git, [micromamba](https://mamba.readthedocs.io/en/latest/installation/micromamba-installation.html)
or Conda, and a C++17 compiler with OpenMP:

- **Windows:** Visual Studio 2022 C++ tools and a Windows SDK. Run these from the
  **x64 Native Tools Command Prompt**.
- **Linux:** the compiler and OpenMP development runtime.
- **macOS:** Xcode command-line tools, `llvm-openmp` from conda-forge, and
  `OPENMP_PREFIX="$CONDA_PREFIX"`.

```text
micromamba create -p .\.conda -f environment.yml
micromamba activate .\.conda
python tools/build_landlab.py --jobs 2
python -m pip install --no-index --no-deps --no-build-isolation -e .
python -m pip check
terrain-water doctor
```

Use `./.conda` on Linux and macOS. The build script installs Landlab 2.12.0,
meanderpy 0.2.0 and their source-only dependencies at fixed commits.

Run commands inside the activated environment (or with `micromamba run -p .\.conda`).
Calling `.conda\python.exe` directly on Windows can crash in native libraries.
If package extraction fails on long paths, point `CONDA_PKGS_DIRS` at a short one.

```text
python -m pytest
ruff check src tools tests
```

Only Windows x86-64 has been run. Linux and Apple Silicon are in the CI matrix
but unverified.

## Commands

Output directories are never overwritten.

```powershell
# A hill-country map with rivers and a lake (a minute or two)
terrain-water landscape --seed 101 --output .\generated\landscape-101
python .\tools\references.py score .\generated\landscape-101
terrain-water export-godot --source .\generated\landscape-101 --output .\generated\godot-landscape-101

# Earlier experiments
terrain-water generate --config .\examples\quickstart.json --output .\generated\quickstart
terrain-water meander --seed 101 --spacing 2 --migration-years 112.5 --tributaries --output .\generated\meander
```

`landscape` takes `--config` with any of the causes in
[landscape.py](src/terrain_water/landscape.py): uplift, rock variation, soil
creep, sediment load, flood runoff, landslide height and so on. It erodes an 8 km
world, cuts a 4 km map from it and samples it at 2 m.

- **Where the map is cut** follows the rule used for the real reference sites:
  around a lake with a river through it, with 50 to 300 m of relief. So lake size
  and relief are largely set by construction rather than tested. Without a
  usable dam site the central square is used.
- **Valley floors** are a graded-river approximation: sediment builds up to the
  slope each river needs to carry its load. No grains are tracked and the volume
  is not balanced. `"sediment_grade": 0` turns it off.
- **Rivers** get width and depth from empirical flow relations; no flow is
  simulated.
- **Meanders** grow by curvature-driven bank erosion (Howard and Knutson, 1984,
  using meanderpy) between each river's junctions. Banks erode less the higher
  they stand, so valley walls confine the bends. Streams steeper than the
  meandering limit keep their line. `meander_widths` sets how far bends travel;
  it is a tuned amount, not a simulated time.
- **The lake** forms behind a slide placed where valley sides stand highest.
  Smaller slides are tried if the tallest finds no usable site. A site is used
  only if a river enters it and the lake is 0.03 to 0.8 km2.

`generate` bundles cannot be exported to Godot. `landscape` and `meander` bundles
are labeled `experimental_model_not_calibrated`.

### Checking reliability

```powershell
python .\tools\reliability.py --seeds 401-424 --output .\generated\reliability\run.json
```

This builds many seeds without writing bundles, and reports how many pass, which
measures miss most and the chance that five new maps pass as a set. Erosion is
cached in `generated/reliability`, so changes to valley fill or water re-run much
faster. Tune on one block of seeds and confirm on another you have not looked at.

### Game window

```powershell
terrain-water window --source .\generated\landscape-101 --output .\generated\window-101
```

Cuts a 320 m square (`--size`, a multiple of 32) for a game that works in
metres. `--feature` chooses what it frames: a `river` (the default), a
`junction` where two channels meet, or the `lake`, favouring its dam and
inflows. It writes ground heights every half metre, a water mesh with flow
directions and a `window.json` summary. Channels are cut again at half-metre
detail. Heights are set so the floodplain is about 3 m above zero; in a lake
square the whole ground is lifted until the low ground is. The mesh the
landscape was computed on is 16 m, so finer ground texture is added noise, not
modelled terrain (`--roughness 0` turns it off).

TermCity loads a window with `--land <folder>` on the `river-generator` branch.

### Generating inside a game (C#)

`addons/terrain_water/core` is the same model as a .NET library with no Python.
To use it in a Godot game, copy the [Terrain Water addon](addons/terrain_water/README.md),
which adds a `TerrainWaterMap` node. From C# it is:

```csharp
var random = new SeededRandom(seed);
var map = Landscape.Generate(random, new Causes());
var window = GameWindow.Cut(map, random, size: 320, Feature.River);
```

`window` holds ground heights every half metre and a water mesh. TermCity's
`river-generator` branch carries a copy of the addon and takes
`--generate river|junction|lake`, using `Causes.Quick`: a 32 m mesh instead of
16 m. On this PC at full speed a map then takes about 5 s rather than 34 s, and
several times that when the processor is throttled. On seeds 501 to 524 as many
maps pass (21, against 20 at 16 m), all meeting the must-haves; hills are a
little gentler.

The C# code draws its own random numbers, so a seed makes a different map than in
Python. Given the same numbers, every stage matches:

```powershell
python .\tools\parity.py --seed 401 --output .\generated\parity\401
dotnet build .\csharp\TerrainWater.Parity -c Release
dotnet .\csharp\TerrainWater.Parity\bin\Release\net10.0\TerrainWater.Parity.dll .\generated\parity\401
python .\tools\reliability.py --csharp --seeds 501-524
```

Run the parity check after changing the model in either language, and
`python .\tools\check_plugin.py --godot <godot>` after changing the addon.

### Tuning the game's maps

TermCity reads causes from a JSON file, named as in `landscape.py`, so a change
needs no rebuild. Copy [the example](examples/game-causes.json), edit it, and
start the game with the same seed each time to compare:

```powershell
godot --path ..\termCity-rivers\godot res://Game/Game.tscn -- --seed 7 --causes C:\path\to\my-causes.json --reveal --peaceful
python .\tools\reliability.py --csharp --config .\generated\my-causes.json --seeds 501-524
```

The second command checks whether maps made with those settings still look like
real hill country (build `csharp/TerrainWater.Parity` in Release first). Add
`--generate junction` or `--generate lake` to frame something other than a river.

| Setting | Raising it |
| --- | --- |
| `flood_runoff_m3_per_s_per_km2` | Wider, deeper rivers, which bend less tightly |
| `stream_area_m2` | Fewer streams |
| `meander_widths` | Bendier rivers; 0 leaves them nearly straight |
| `landslide_dam_height_m` | Moves the lake, so its size can go either way; 0 = no lake |
| `uplift_m_per_year` | Higher hills |
| `erodibility` | Lower, flatter hills |
| `sediment_grade` | More flat valley floor; 0 = none |

The map is cut around the lake, so the dam height also changes which part of the
world you see. `uplift_m_per_year` and `erodibility` make different terrain
altogether; the others keep the same hills underneath.

### Godot preview

```powershell
python .\tools\install_godot_preview.py --project .\generated\godot-project
godot --headless --path .\generated\godot-project --import
godot --path .\generated\godot-project -- --data=C:\absolute\path\to\godot-landscape-101
```

The installer creates that standalone project if it does not exist; point
`--project` at a game project to add a separate inspection scene there instead.
It uses the plugin versions pinned in `godot/dependencies.json`. Controls:
**1-4** for the fixed views, **WASD** and **Q/E** to move, **Space** or right
mouse to look, **Shift** for speed, **Esc** to release the mouse. Add `--smoke`
with `--headless` for data checks, or `--view=N --capture=<png>` for a
screenshot. `tests/test_preview_geometry.gd` checks the adapter's mesh code.

## Model choices so far

- **Own erosion solver** for `landscape`: stream power and soil creep on an
  irregular mesh. A square grid left valleys running along its eight directions,
  and Landlab's irregular-grid diffusion was unstable here.
- **meanderpy** (Apache-2.0): bends develop from a nearly straight channel. Its
  observed cutoffs sat near a fixed boundary, and positions are still sensitive
  to the timestep.
- **Fastscapelib 0.3.0:** tried and not adopted. Test surfaces kept uphill
  channel links, and it is GPL-3.0.
- **py-richdem**, a Landlab dependency, includes GPL-3.0 code. These are offline
  tools, but review licenses before redistributing the environment.

## Parked work

[parked/](parked/README.md) holds the earlier solver validation and rule-based
river shaping. The `exploration-baseline` tag is the last state where they ran.
