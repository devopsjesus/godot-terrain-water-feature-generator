# Godot terrain water-feature generator

Generates game maps whose rivers and lakes come out of an approximate physical
model. **The rule:** inputs are causes (uplift, rock hardness, rainfall, a
landslide). River and lake shapes are outputs. Believable maps matter here, not
scientific prediction.

The generator is the Godot addon in
[addons/terrain_water](addons/terrain_water/README.md), written in C#. Copy it
into a game, or call its model from C#. Python is used only to score maps against
real places.

## Status

On 24 held-back seeds, 21 maps pass and all meet the must-haves. Your visual
review is still open. See
[where maps stand](docs/definition-of-done.md#where-current-maps-stand).

Rivers have no rapids, waterfalls or rocks, there are no coasts or swamps, and
each map is one square without streaming.

## Layout

| Folder | What it holds |
| --- | --- |
| `addons/terrain_water` | The model (`core/`) and the Godot node, preview and demo |
| `csharp/TerrainWater.Tests` | Behaviour tests for the model |
| `csharp/TerrainWater.Score` | Writes one map for the scorer |
| `tools`, `references` | Realism measures and the real sites they are judged against |

## Test

Needs the .NET 10 SDK.

```powershell
dotnet test csharp/TerrainWater.Tests
python tools/check_plugin.py --godot <godot>   # the addon in empty Godot projects
```

Run the second after changing the addon; it needs the .NET edition of Godot 4.7.

## Score maps against real places

Scoring needs Python. Create its environment once with
[micromamba](https://mamba.readthedocs.io/en/latest/installation/micromamba-installation.html)
or Conda:

```powershell
micromamba create -p .\.conda -f environment.yml
micromamba activate .\.conda
```

Then:

```powershell
dotnet build csharp/TerrainWater.Score -c Release
python tools/reliability.py --seeds 501-524
python tools/reliability.py --seeds 501-524 --config my-causes.json
python -m pytest
ruff check tools tests
```

It builds each map, measures terrain and water, and reports how many fall within
the ranges of 20 real 4 km sites; see the
[definition of done](docs/definition-of-done.md). Tune on one block of seeds and
confirm on another you have not looked at.

`tools/references.py measure` measures the real sites again, and `select` chooses
new ones. Both download USGS data.

## How the model works

- **Erosion:** uplift, stream power and soil creep on an irregular mesh, from low
  random relief. A square grid left valleys running along its eight directions.
- **Valley floors:** sediment builds up to the slope each river needs to carry its
  load. No grains are tracked and the volume is not balanced.
- **Rivers:** width and depth follow flow through empirical relations; no flow is
  simulated.
- **Meanders:** curvature-driven bank erosion (Howard and Knutson, 1984) between
  junctions. High banks erode less, so valley walls confine the bends, and steep
  streams keep their line.
- **Lake:** a landslide blocks a river where the valley sides stand highest.
  Water then finds the lowest way over the debris.
- **Game square:** a few hundred metres are cut out around a river, junction or
  lake and redrawn every half metre. Ground texture finer than the mesh is noise.

## Tune it

Settings are the causes in
[Causes.cs](addons/terrain_water/core/Causes.cs), in a JSON file such as
[examples/game-causes.json](examples/game-causes.json). Anything left out keeps
its default, and unknown names are rejected.

| Setting | Raising it |
| --- | --- |
| `flood_runoff_m3_per_s_per_km2` | Wider, deeper rivers, which bend less tightly |
| `stream_area_m2` | Fewer streams |
| `meander_widths` | Bendier rivers; 0 leaves them nearly straight |
| `landslide_dam_height_m` | Moves the lake, so its size can go either way; 0 = no lake |
| `uplift_m_per_year` | Higher hills |
| `erodibility` | Lower, flatter hills |
| `sediment_grade` | More flat valley floor; 0 = none |
| `spacing_m` | A coarser erosion mesh: faster, with slightly gentler hills |

The map is cut around the lake, so the dam height also changes which part of the
world you see. A game that imports the addon takes seconds per map with the 32 m
mesh, and several times that on a throttled processor.

## History

The generator was first written in Python, together with several experiments that
it replaced: a Landlab catchment model, meanderpy migration, rule-based river
shaping and shallow-water solver checks. The `python-generator` tag is the last
state with all of it; `exploration-baseline` is where the experiments last ran.

Licence: MIT, see [LICENSE](LICENSE). Third-party code is listed in the addon's
[NOTICE.md](addons/terrain_water/NOTICE.md).
