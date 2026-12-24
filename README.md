# Godot terrain water-feature generator

Generates game maps whose rivers and lakes come out of an approximate physical
model, exported to M Terrain and Waterways in Godot. Water rendering is out of
scope.

**The rule:** inputs are causes (uplift, rock hardness, rainfall, sea level,
faults, dams). River and lake shapes are outputs. Believable maps matter here,
not scientific prediction.

## Status

No map is good enough for the game yet. The model pieces exist but are not
properly coupled:

| Piece | What it does | Gap |
| --- | --- | --- |
| `generate` | Landlab erosion and deposition, then lake filling | Starts from a prescribed valley and bowl |
| `meander` | meanderpy bend migration, optional Landlab tributaries | Flat floodplain; terrain never constrains the river; one-way coupling |
| `export-godot` | M Terrain heights, Waterways paths, lake mesh | Plain preview materials |

## Roadmap

The first target is one case: a 4 km river valley with a lake.

1. **Define done.** Real elevation tiles as references; measured relief,
   slope versus drainage area, branching pattern and meander wavelength versus
   width; fixed Godot camera views across five seeds.
2. **Test the riskiest link.** Make meanders respect valley walls by varying
   erodibility along the channel. If this fails, change the meander approach.
3. **Build the landscape first.** Erode a domain larger than the final crop,
   with uneven rock and outlets, until drainage branches and valleys have relief.
4. **Derive water from terrain.** Discharge sets width and depth; filled
   depressions set lake levels. A lake needs a cause, such as subsidence or a dam.
5. **Add meanders** on gentle reaches only, then reconnect tributaries.
6. **Export and judge**, with slope and wetness materials.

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
# Catchment erosion and lakes
terrain-water generate --config .\examples\quickstart.json --output .\generated\quickstart

# Migrating main river with erosion-derived tributaries
terrain-water meander --seed 101 --spacing 2 --migration-years 112.5 --tributaries --output .\generated\meander

# Godot data from a meander bundle
terrain-water export-godot --source .\generated\meander --output .\generated\godot-meander
```

`generate` bundles cannot be exported to Godot yet. `meander` bundles are
labeled `experimental_model_not_calibrated`: timing is uncalibrated, width and
depth are fixed inputs, no velocity or sediment budget is solved, and no lake is
created from a cutoff.

### Godot preview

```powershell
python .\tools\install_godot_preview.py --project C:\path\to\game
godot --path C:\path\to\game res://TerrainWaterPreview/preview.tscn -- --data=C:\absolute\path\to\godot-meander
```

This adds a separate inspection scene, using the plugin versions pinned in
`godot/dependencies.json`. Open the project in Godot once first to import them.
Controls: **WASD** and **Q/E** to move, **Space** or right mouse to look,
**Shift** for speed, **1-5** for preset views, **Esc** to release the mouse.
Add `--smoke` with `--headless` for data checks, or `--capture=<png>` for a
screenshot. `tests/test_preview_geometry.gd` checks the adapter's mesh code.

## Model choices so far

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
