# Terrain Water

Hill country with rivers, junctions and lakes for Godot, generated from a seed by
erosion and drainage. River shapes come out of the model; none are drawn by hand.

Needs the **.NET edition of Godot 4.7** and the .NET 10 SDK. It has no other
dependencies.

## Install

1. Copy this folder to `addons/terrain_water` in your project.
2. In Godot, create the C# solution if the project has none (Project > Tools >
   C# > Create C# solution), and build.
3. Enable **Terrain Water** under Project > Project Settings > Plugins.

Optional but worth it: add this line inside `<Project>` in your game's `.csproj`,
so that debug runs generate about twice as fast.

```xml
<Import Project="addons\terrain_water\TerrainWater.props" />
```

## Use

Open `addons/terrain_water/demo/demo.tscn` and run it, or add a
**TerrainWaterMap** node to a scene and press **Generate** in the inspector. A
map takes about ten seconds.

| Property | Meaning |
| --- | --- |
| `Seed` | Which landscape |
| `Feature` | Frame a river, a junction or a lake. Not every seed has a usable junction or lake; `Failed` is emitted if so |
| `Size` | Metres on a side, a multiple of 32. Lakes look best at 416 |
| `Settings` | A `TerrainWaterCauses` resource: rain, streams, bends, dam, uplift and so on |
| `GenerateOnReady` | Generate when the game starts |
| `BuildPreview`, `BuildCollision` | Turn off to use your own terrain and water |

The preview is plain on purpose: one vertex a metre and simple water.

### From GDScript

```gdscript
@onready var map = $TerrainWaterMap

func _ready() -> void:
	map.Generated.connect(_on_map)

func _on_map() -> void:
	var height: float = map.HeightAt(Vector2(100, 200))     # metres
	var depth: float = map.WaterDepthAt(Vector2(100, 200))  # 0 on dry ground
	var heights: Image = map.GetHeightImage()               # every half metre
	var water: ArrayMesh = map.GetWaterMesh()               # flow in vertex colour
```

Set `GenerateOnReady` off and call `map.Generate()` to choose the seed in code.
`Progressed(fraction)` reports erosion for a loading bar. Positions are metres
from the node, with y along Godot's z.

### From C#

The model can be used without the node:

```csharp
var random = new SeededRandom(seed);
var map = Landscape.Generate(random, Causes.Quick);
var window = GameWindow.Cut(map, random, size: 320, Feature.River,
    accept: candidate => MyGameCanUse(candidate));
```

`Causes.FromJson` reads settings from a file. `window` holds `Heights`,
`WaterVertices` and `WaterIndices`. Heights start at 0 at the lowest ground;
`FloodplainHeight` and `LakeLevel` say where the low ground and lake lie.
`window.WaterCells()` gives each one-metre cell's water level and flow,
`window.CellChannelWidths` the width of its nearest channel, and
`TerrainWaterMap.WaterMesh(window)` builds the sheet for your own material.
`GameWindow.Cut` also accepts `minimumLakeDepthM` to deepen broad lake interiors,
with a gradual shallow shore. It defaults to zero, leaving the natural bed.

The four-kilometre landscape normally requires at least 50 metres of relief
when choosing a lake. Games using gentler terrain can call `Landscape.Generate`
with `minimumWindowReliefM: 0` to remove that minimum; the maximum remains
300 metres. This changes lake-site selection, not the terrain's causes.

## Limits

- One square per map, without tiling or streaming; 512 m is a sensible ceiling.
- Rivers have no rapids, waterfalls or rocks, and there are no coasts or swamps.
- A seed gives the same map on the same platform. Across platforms it has not
  been tested.
- Water is for looks and depth queries. No flow is simulated.

Licence: MIT, see `LICENSE`. Third-party code is listed in `NOTICE.md`.
