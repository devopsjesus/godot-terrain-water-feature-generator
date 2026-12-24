# Parked: solver validation and procedural shaping

> **Archive, not maintained.** This folder holds work set aside on 2026-12-24:
> the ANUGA/Nays2DH solver validation and the rule-based `rivers` shaping pass.
> The text below is the project README as it was then, including the oxbow
> template that has since been deleted.
>
> Nothing here runs from `main`, and the paths below refer to the old layout.
> To run it, check out the tagged snapshot, which has its own `environment.yml`:
>
> ```powershell
> git worktree add ..\terrain-exploration exploration-baseline
> ```

---

# Godot terrain water-feature generator

Offline, physics-informed generation of terrain and the landforms that contain
water, with eventual M Terrain and Waterways integration. Water rendering is
out of scope.

## Status

The retained game-facing preview uses **physics-informed procedural river shaping**:
terrain-constrained bends, connected junctions, carved banks and asymmetric beds
with curvature-guided point-bar relief. This is separate from the scientific
solver experiments below; it does not claim to predict erosion or river evolution.

**Process-generated landscapes are not implemented end to end.** The regional
reference starts from a prescribed valley and basin; routing and evolving that
surface does not make the initial landforms emergent. The experimental
`floodplain_oxbow` template likewise prescribes its river corridor and lake shape.
It was rejected for this purpose and is not the recommended generation path.
Existing procedural previews are retained as visual/export references, not as
proof that a generative river model has been completed.

Local qualification identified [meanderpy](https://github.com/zsylvester/meanderpy)
as a usable **single-reach model component**. Its Howard-Knutson kinematic model
develops bends through upstream-weighted curvature-driven migration rather than
prescribed bend locations. Three seeded tests using consistently scaled upstream
reference parameters developed meanders and cutoff geometry without numerical
warnings. Its own terrain reconstruction also ran on a coarse diagnostic grid.
The observed cutoffs were near fixed downstream padding, so they do not qualify
natural oxbow-lake placement.
That qualification now informs the optional `meander` experiment below.
Its dependencies are opt-in; it does not replace the regional `generate` or
procedural `rivers` commands.

The remaining work is substantial: less boundary-dominated regional conditions,
two-way valley/tributary coupling, hydraulic stages and actual lake storage,
and resolution/timestep acceptance.
Cutoffs are abandoned channel geometry, not automatically water-filled lakes.
The model does not solve flow velocity or conserve a sediment budget; a timestep
comparison still showed position sensitivity. Fastscapelib landscape-evolution
experiments did not establish a qualified replacement regional generator.

The offline reference model generates a catchment, evolves bedrock and alluvium,
and routes a subsequent water snapshot through its lakes. It uses
**Landlab 2.12.0**, built from pinned GitHub sources. An experimental local-reach
stage uses **ANUGA 4.2.0** for full-momentum, depth-averaged 2D flow and optional
suspended-sediment/bed exchange.

The 4 x 4 km reference scenario and numerical tests have run on Windows x86-64.
Linux x86-64 and macOS Apple Silicon are also targets, using CPU execution without
a required GPU API. A native CI matrix is provided, but those platforms remain
unverified until native tests pass. Experimental single-reach migration remains
separate from regional catchment generation; two-way coupling is not implemented.

## Experimental model-evolved single river

The optional `meander` command is a separate first implementation of the
qualified model component, **not** the rejected floodplain/oxbow template.
After the regular project installation, install its optional dependencies in
the same activated environment:

```powershell
python -m pip install -e ".[meander]"
terrain-water meander --seed 101 --spacing 2 --output .\generated\meander-model
terrain-water export-godot --source .\generated\meander-model --output .\generated\godot-meander-model
```

`--spacing` accepts 2, 4 or 8 meters. Existing output directories are refused.
The model starts with a straight 7.1 km reach perturbed by +/-0.4 m, and evolves
it with meanderpy 0.2.0 for 150.05 model years. Width (40 m), depth (1.2 m),
friction and erodibility are uniform model inputs, not predicted quantities.
The timing is uncalibrated; it must not be interpreted as a field prediction.
Numerical displacement-clamping and runtime warnings abort migration.

A 4 km crop is selected automatically, at least 500 m from the initial
active/fixed transitions, with exactly one continuous boundary-to-boundary
river. Original segments are clipped independently: re-entry into the crop
does not create a shortcut. Terrain is reconstructed one frame at a time using
the upstream erosion, point-bar and overbank functions, retaining migration
history without allocating a grid for every sedimentary layer. Rasterization
retains every clipped piece rather than upstream's longest-piece selection.
Node rounding replaces upstream's pixel flooring; deposition uses actual saved
intervals with no deposition before time zero.

The initial floodplain is flat. Uniform conditions produce a relatively regular
bend train; this is a model experiment, not yet a varied landscape generator.
The zero-level water guide marks only the current channel for visual inspection,
not discharge, groundwater or a hydrological replay. Interior cutoffs remain
candidates only: **no lake is added without hydrological qualification**.
There is no tributary, valley or coastal coupling.

Outputs include `history.npz` (regional centerlines, cutoff geometry and model
times), `fields.npz`, `rivers.json`, an empty `lakes.json`, and `preview.png`.
The manifest records parameters, crop origin, checksums and limitations.
Both this bundle and its Godot export retain
`experimental_model_not_calibrated`. Generation/export do not change the saved
Godot preview or the game scene.

The first retained model-backed map is `generated/meander-model-v2`, with
`generated/godot-meander-model-v2` as its Godot export. It has 2001 x 2001 nodes,
one approximately 9.90 km river, and no fully interior cutoff/lake. Its native
Godot overview and low captures are
`generated/godot-meander-model-v2-overview.png` and
`generated/godot-meander-model-v2-low.png`.
Checks verified identical regenerated terrain/water fields, one connected wet
river, no centerline self-intersections, hashes, unchanged accepted preview
selection, resource/mesh smoke and displayed native terrain heights.
The extra explicitly supplies upstream's undeclared `h5py` dependency and pins
scikit-image below the removal of its imported `square` API.

### Gentler bends and model-derived tributaries

Use an earlier migration state to reduce bend growth, without manually
straightening the centerline, and opt into one-way terrain/drainage coupling:

```powershell
terrain-water meander --migration-years 112.5 --tributaries --seed 101 --spacing 2 --output .\generated\meander-tributaries
terrain-water export-godot --source .\generated\meander-tributaries --output .\generated\godot-meander-tributaries
```

`--migration-years` accepts 25..150 in 2.5-year increments. It selects a saved
state at the requested time plus one 0.05-year integration step, preserving the
original 150.05-year default. The retained
`generated/meander-tributaries-v1` map uses 112.55 years: main-river sinuosity
decreases from 2.476 to 1.129 and length from 9.90 km to 4.51 km.

Tributary locations are **not drawn or randomly attached**. Landlab evolves a
16 m regional raster from seeded 0..0.1 m noise, using uniform uplift,
Fastscape stream-power erosion and linear hillslope diffusion. The frozen main
river supplies internal fixed base levels; the outer edges are closed.
After 600,000 model years, Barnes depression filling conditions the surface,
and D8 contributing area selects channels above 250,000 m2. The fill is recorded
separately rather than described as simulated erosion. This first map required
at most 0.1104 m of fill and has no uphill receiver links.

Exported paths follow that drainage, with a one-grid-scale corner filter.
Main-river reaches split exactly at projected tributary junctions and share
positions/stages. Tributary widths/depths are contributing-area parameterizations,
not predicted hydraulics. Subgrid channels are cut into the evolved terrain,
with an 80 m bed-depth transition into the main river.
`drainage.npz` preserves initial, evolved and conditioned terrain, receivers,
contributing areas and fixed-main-river nodes; `network.png` shows the network.

The retained result has 26 tributary outlets and 53 exported reaches including
the split main river. Every path reaches the map outlet; the wet network is
connected. Its Godot export is `generated/godot-meander-tributaries-v1`.
Native captures are `generated/godot-meander-tributaries-v1-top.png` and
`generated/godot-meander-tributaries-v1-low.png`.

**This is one-way, sequential coupling.** The regional geological clock is not
synchronized with the main-river migration clock. Tributaries do not change the
main river's discharge, width or migration, and confluence flow/scour is not
simulated. Uniform forcing and the fixed central base level produce a rather
parallel, boundary-influenced drainage pattern. This is not a calibrated natural
catchment or a two-way coupled river model. Existing defaults, maps and the saved
accepted preview remain unchanged.

## Generate a map

After installation, run a small example first:

```powershell
terrain-water generate --config .\examples\quickstart.json --output .\generated\quickstart
```

Omit `--config` for the default 4 x 4 km scenario at 8 m spacing (501 x 501 nodes),
with 1,000 years of landscape evolution and a subsequent 30-day lake snapshot:

```powershell
terrain-water generate --output .\generated\reference-4km
```

For the selected low-gradient alluvial river/lake reference:

```powershell
terrain-water generate --config .\examples\alluvial.json --output .\generated\alluvial-reference
```

This scenario starts with deeper mobile alluvium and gentler inherited relief.
It retains 1,000 geological years using smaller, one-year steps; the original
five-year steps exceeded the per-step bed-change limit with these materials.
It is a regional starting condition, not a validated meandering-river generator.
The full Windows run completed with one surviving lake, maximum depth 8.76 m
and storage 3.54 million m3. Absolute solid and water budget residuals were
below 5e-8 m3; exported checksums and finite material fields were verified.
The inherited basin shape and D8 channel artifacts remain visible.

On Linux/macOS, use forward-slash path separators. Existing output directories
are never overwritten. Invalid settings, excessive per-step terrain changes, and
failed conservation checks abort generation with an explicit error. Results are
published only after the entire bundle is ready.

Each bundle contains:

- `fields.npz`: lossless elevation, bedrock, alluvium, drainage, lake water, and
  directed channel-topology arrays. Load with `numpy.load(..., allow_pickle=False)`.
- `lakes.json`: lake storage, stages, outlets, and downstream lake connections.
- `manifest.json`: configuration, physical budgets, environment versions, data
  types, grid orientation, units, limitations, and SHA-256 file checksums.
- `preview.png`: terrain/lake/drainage overview and erosion/deposition diagnostic.

The manifest defines a row-major node grid: x becomes Godot x, simulation y becomes
Godot z, and elevation becomes Godot y. River edges identify drainage connectivity;
they are **not** water-surface paths or bank geometry suitable for Waterways yet.

### Physical model and current limits

- Initial terrain represents an inherited valley and basin with seeded correlated
  relief. The basin is an initial geological condition, not simulated tectonics.
- D8 drainage, SPACE bedrock/alluvium erosion-deposition, and depth-dependent
  hillslope transport evolve the terrain. Bedrock plus pore-corrected sediment
  changes must balance exported solids to within 0.1% plus 1e-5 cubic meters.
  Boundary nodes have no contributing runoff area; diagnostics record the active
  finite-volume catchment area separately from the map's bounding dimensions.
- Geological time uses years; hydraulic replay uses seconds. With the fixed
  stream-power exponents m=0.5 and n=1, the erodibility coefficients use
  m^(-0.5) yr^(-0.5), and discharge uses m^3/yr.
- After evolution, rainfall feeds a lake network using terrain-derived hypsometry,
  implicit level-pool storage, and a broad-crested weir rating at each outlet.
  Upstream lake outflow is routed downstream without double-counting runoff.
- Lakes start at the configured fraction of spill capacity; initial water is
  included in the budget. The default is full spill capacity.
- Rainfall equals runoff: infiltration, evaporation, seepage, and groundwater are
  explicitly omitted. Routing assumes negligible river travel time.
- Lake storage uses its fixed spill footprint, extrapolated vertically above the
  outlet. It does not resolve floodplain expansion or lake currents.
- Geological sediment routing assumes spill-connected depressions. The subsequent
  water replay is not a two-way water/sediment simulation.
- D8 grid-direction artifacts remain visible. No cosmetic spline smoothing or
  artificial meanders are used to hide them. Detailed hydraulic/sediment/bank
  coupling must be validated before claiming realistic channel morphology.

The default 4 km run passed budget checks locally. This establishes a working
reference pipeline, not scientific calibration or visual acceptance for a game.

## Shape procedural rivers for a game map

Use the existing regional bundle as the drainage/lake scaffold:

```powershell
terrain-water rivers --source .\generated\alluvial-reference --config .\examples\rivers-alluvial.json --output .\generated\alluvial-procedural
```

This command never edits the source. It produces a separate, deterministic
`procedural_rivers` bundle, labeled `procedural_not_physically_validated`.
The original `generate`, `refine`, and native benchmark workflows are unchanged.
No native Nays/ANUGA run is needed for this shaping step.

The shaping rules are explicit:

- Split the directed drainage graph at tributaries, lake entries and outlets.
  Keep shared endpoint positions, water-guide levels, widths and nominal depths
  consistent. Extend active lake outlets to an adjacent lake node.
- Smooth and offset reaches with seeded bends, tapering displacement to zero
  at shared anchors. Reduce displacement where it would leave the terrain
  corridor, enter another lake footprint or create a centerline crossing.
- Shape broad-angle confluences jointly: curve incoming approaches toward the
  downstream direction, coordinate the main-channel tangent, and locally blend
  the carved junction terrain to round bank corners. Anchors and water-guide
  levels remain fixed. Short reaches, valley walls, lakes or crossings can limit
  rounding; constrained junctions are reported rather than forced into an angle.
  The 60-degree trigger is a design heuristic, not a rule of river physics.
- Scale nominal width with contributing area to the power 0.3, capped at 60 m;
  the reference is 12 m at 100,000 m2. Narrow channels where valley walls constrain
  them, to a minimum of four output cells. Scale depth with width to the power
  0.45, referenced to 1.2 m at 12 m width and capped at 3 m.
- Carve cross-sections below a non-rising prescribed water guide, deepen the
  outside of bends and add submerged point-bar relief on the inside. Raise low
  banks with a blend to the surrounding terrain rather than flattening hillsides.
  The opt-in broader-corridor style below adds bank-attached exposed bars and
  gentle-slope floodplain grading.
- Preserve regional lake stages and, by default, resampled lake beds. Optional
  inlet aprons permit bounded nearshore cuts without changing the main basin.
  Report procedural cut and fill separately; they are not a conserved sediment budget.

Style fields are optional; unknown fields fail explicitly. Output spacing must
divide the regional spacing exactly, the reference width must span at least four
output cells, and outputs are limited to 16 million nodes. Existing destinations
are refused. This remains an offline CPU path using the existing NumPy/SciPy
dependencies, with native Windows verification; Linux/macOS remain unverified.

The output includes:

- `fields.npz`: source/shaped elevations, prescribed water elevations/depths,
  channel mask, lake IDs, point-bar relief, bank-blend weights and
  `floodplain_blend_weight` (zero on channels/lakes and when grading is disabled).
- `rivers.json`: directed reaches, shared source-node anchors, centerline and
  bank-edge XY coordinates, widths, nominal depths and water-guide elevations.
  Bank edges describe the nominal cross-section envelope; overlapping envelopes
  merge in the terrain. These are not generated Waterways objects.
- `lakes.json`: original lake metadata, retained as source-snapshot provenance.
  Storage and outflow values are **not recomputed** after the terrain edits.
- `preview.png`: full terrain and cut/fill overview.
- `detail.png`: selected bend and a cross-section through the actual shaped grid.
- `confluence.png`: before/after approach geometry and updated junction terrain,
  when the network contains confluences.
- `manifest.json`: style, source hashes, output checksums, units and limitations.

Lengths and elevations are meters with the existing `(x, y, elevation)` to
Godot `(x, elevation, z=y)` mapping. Dry water-elevation samples equal bed
elevation, not a continuous hydraulic surface. Water guides do not simulate
discharge, flooding or sediment, and no water renderer is generated.

The original style retains the supplied oval lake, regional valley and
some grid-direction character. This is a usable procedural starting point,
not final visual acceptance. The broader style adds bends, exposed bars and
graded floodplains, not simulated meander-belt or floodplain history.
Coastal/wetland archetypes and production game integration remain future work;
an isolated M Terrain/Waterways inspection preview is available below.
The scientific benchmarks are retained for independent investigation, not used
to claim physical validation of this procedural output.

The Windows 4 km reference output at 2 m spacing has 32 reaches, nine lake
entries and one lake outlet. Independent checks found one connected wet network,
matching junction geometry/levels and unchanged resampled lake beds. Widths range
from 8.0 to 36.56 m; maximum cut/fill is 6.53/0.51 m. These are procedural terrain
edits, not measured erosion or validated alluvial-river dimensions.

Confluence diagnostics include attempted blend strengths and before/after entry
angles, measured close to the junction over one quarter of mean nominal reach
width (at most one tenth of the reach length). These local angles are not a
prediction of flow direction. Existing output directories remain untouched;
use a new destination when comparing generator revisions.

The rounded-confluence reference is generated separately, retaining the original
map for comparison:

```powershell
terrain-water rivers --source .\generated\alluvial-reference --config .\examples\rivers-alluvial.json --output .\generated\alluvial-procedural-confluences
```

In this reference the previously T-shaped tributary at `(2000, 3104)` now has a
local entry angle of about 48 degrees instead of 90 degrees, with a blended
junction bed/bank footprint. Other junctions may remain broad where geometry or
terrain constrains the transition; the report identifies these cases rather
than claiming all confluences are rounded.

### Broader bends, bars and floodplains

Generate the broader style separately to retain the earlier maps:

```powershell
terrain-water rivers --source .\generated\alluvial-reference --config .\examples\rivers-meandering.json --output .\generated\alluvial-procedural-meanders
```

This example requests bend amplitude of two channel widths, wavelength of 14
widths, and floodplain grading out to three nominal channel widths from the
centerline on gentle slopes. Valley walls, lake footprints and shared anchors
remain constraints. Crossings reduce only the affected reach's displacement,
instead of weakening every unrelated bend. Confined reaches can remain straight.

- `floodplain_widths`: default `0` retains the original shaping style; otherwise
  must be at least `1`. Enables broader bend tapers, bank-attached inside bars
  and grading. The value is the maximum centerline-to-grading-edge distance in
  full nominal channel widths, not a simulated flood extent.
- `floodplain_relief_m`: positive shelf relief in meters, default `0.6`.
  Grading blends the bank shelf back to the original terrain and becomes narrower
  and weaker on steeper prescribed water guides. Pre-junction grading cuts are
  bounded by `valley_rise_m`; core channel excavation and junction blending are
  separate operations, so this is not a global maximum-cut setting.
- Inside bars rise toward and join the bank rather than forming isolated humps;
  stronger bends can expose them above the water guide. Outside beds deepen.
  Junction water-level interpolation requires actual channel support. Generation
  rejects dry centerline gaps and wet patches without a lake/centerline connection;
  it does not silently delete detached water patches.

The earlier saved broader-style Windows reference retains 32 reaches and
unchanged lakes, topology and water-guide profiles. Independent raster checks
found one connected wet network.
Two open-valley reaches increase sinuosity (path length / endpoint distance)
from 1.042 to 1.176 and from 1.007 to 1.213, with maximum position changes of
34.15 and 42.25 m relative to the rounded-confluence map.

Diagnostics report about 0.459 km2 of off-channel grading influence and 1,352 m2
of exposed bar candidates in this map. The latter counts dry channel nodes
outside lakes with a generated bar component greater than 0.05 m; both areas use
nodal area weights. Maximum cut/fill is 6.53/0.59 m. These are geometric design
metrics, not sediment volumes deposited by a flood, erosion rates or evidence of
physical validation. This pass does not model tributary momentum, opposite-bank
scour, channel migration or flood history.

The visual-correction pass additionally scales bend amplitude down quadratically
when a reach is shorter than its requested wavelength. Short graph connectors
therefore do not become full-size hooks. Where crossing checks require weaker
bends, a valid smoothed baseline is retained instead of blending grid zigzags
back into the path. Broad-style point-bar curvature is averaged over a channel
width so grid-scale wiggles do not alternate bars between the banks.

The earlier visual-correction reference is retained under
`generated/alluvial-procedural-clean-junctions`. Its junction measurements below
predate the continuous-bank tuning preset.

In the crowded reference junction, an 8 m tributary previously stretched to
62.7 m now remains about 8 m; a 143 m hooked connector becomes 76.1 m between
the same anchors. Two unintended enclosed land patches disappear from that
junction's wet raster. Source topology, lake surfaces, water-guide profiles and
the original non-floodplain style remain unchanged. This corrects procedural
artifacts, not a physical bank-migration model.

### Continuous banks and terrain-aware contraction

Broad styles now find the first terrain obstruction across each proposed
cross-section and refine the available width continuously, rather than reducing
it in 20% steps. Width changes are limited to 0.1 m per meter of channel length,
including across junctions; smoothing never widens a section past its local
clearance. A proposed meander cannot introduce a narrower bottleneck than its
safe smoothed baseline. This keeps tight valleys from turning oversized bends
into artificially thin channels.

Bank grading meets the channel rim even on sloping reaches. Overlapping grading
corridors combine their cut envelopes instead of abruptly selecting different
bank shelves. Safe path smoothing is evaluated separately from meander strength,
so rejected large bends do not restore right-angle grid corners.

The tuned preset allows 3 m of local valley grading instead of the earlier
2 m, keeping its broader transitions bounded. Generate into fresh directories;
existing outputs are never overwritten:

```powershell
terrain-water rivers --source .\generated\alluvial-reference --config .\examples\rivers-natural-banks.json --output .\generated\alluvial-procedural-natural-banks-v4
```

In the retained Windows reference, the main lake-entry reach's minimum width
increases from 9.57 to 19.59 m. At the reported pinch cross-section, the largest
adjacent 2 m terrain step decreases from 1.80 to 0.50 m. The wet network stays
connected; lake beds/stages, drainage topology, source anchors and guide levels
remain unchanged. Maximum cut remains 6.54 m, although geometric excavation
increases from about 305,000 to 425,000 m3. The added grading is a design trade-off,
not conserved sediment transport or measured erosion.

Several trial bundles are retained for comparison. Widening alone exposed a
false grading levee, and stronger meanders introduced another bottleneck; neither
was accepted without correcting the underlying geometry. Matching-camera Godot
captures cover the low bank, lake-entry contraction and upstream junction.
The plain materials, grid-limited lake shore and some source-driven straight
tributaries still limit realism; this is not final environmental art.

### Lake approaches and submerged inlet aprons

The optional mouth pass widens a river gradually only near its receiving lake's
level. Nearby entries can form a broader shared entrance without relocating
their centerlines or inventing an upstream confluence where their levels differ.
Valley clearance, the configured maximum width and the 0.1 m/m width-transition
limit still apply. The original styles remain unchanged.

```powershell
terrain-water rivers --source .\generated\alluvial-reference --config .\examples\rivers-lake-mouths.json --output .\generated\alluvial-procedural-lake-mouths-v3
terrain-water export-godot --source .\generated\alluvial-procedural-lake-mouths-v3 --output .\generated\godot-lake-mouths-v3
```

- `lake_mouth_widths`: default `0` disables this pass. Values from `1` to `4`
  require the broader floodplain style and set the approach taper length in
  unflared inlet widths. Requested widening is at most 45%, progressively
  suppressed above the lake level plus one quarter of `bank_freeboard_m`.
- A submerged apron cuts away the artificial lip between the carved river and
  the previously protected lakebed. Its influence follows the local lake
  interior, spreads slightly, and fades within two final inlet widths of the
  anchor. It never fills the lake or cuts below the inlet thalweg level.
- Lake IDs, stages, source terrain, drainage topology, endpoint positions and
  water-guide profiles remain fixed. Deep and remote lakebed samples are
  unchanged. `lake_mouth_blend_weight` records the optional apron support;
  diagnostics report its actual cut area, volume and maximum depth.

In the retained reference, the adjacent lake-entry widths increase from
21.21/36.57 m to 27.05/46.59 m over their last approximately 63/108 m.
At 0.5 m intervals along the inspected mouth profiles, maximum adjacent bed
steps decrease from 0.246/0.345 m to 0.050/0.068 m. The existing upstream
dividing land remains; the nearly level final approach becomes broader.
Across nine inlets, lakebed cuts affect 3,248 m2, remove about 1,978 m3, and reach
2.11 m maximum depth. The wet network stays connected and map-wide maximum
cut remains 6.54 m. These are geometric measurements, not hydraulic validation
or a simulated sediment delta.

Matching-camera Godot captures verify the wider approach and close entrance.
The plain lake material still differs visibly from Waterways, and its
node-based shoreline remains stepped. Neither is disguised by changing water
levels or claimed fixed by the terrain pass.

### Inspect the generated map in Godot

The preview adds a separate scene, not a replacement game renderer or main scene.
It uses real M Terrain regions and Waterways river meshes, plus a plain diagnostic
lake surface. The installer does not change `project.godot` or enable editor
plugins globally. Existing plugin directories are refused rather than replaced.

```powershell
python .\tools\install_godot_preview.py --project C:\path\to\game
terrain-water export-godot --source .\generated\alluvial-procedural-natural-banks-v4 --output .\generated\godot-natural-banks-v4
```

`--project` names the folder containing `project.godot`. Installation downloads
pinned, checksum-verified M Terrain 0.18.2-alpha and Waterways commit
`cd4c6330a02b0b57908c33181fd387aad53aa584` from its `godot4_5_1` branch.
Upstream MIT licenses are retained. The installer applies two explicit null
returns in Waterways property callbacks for Godot 4.7 parsing; it does not change
their handled-property behavior. Pins and hashes are in `godot/dependencies.json`.
For offline installation, `--downloads` accepts a folder containing the pinned
archives named `mterrain-0.18.2.zip` and `waterways-cd4c633.zip`.

Open the game in Godot once to import the added plugin assets. Open
`TerrainWaterPreview/preview.tscn`, set its root's `bundle_directory` to the
absolute exported data directory, save, and press **F6**. Alternatively:

```powershell
godot --path C:\path\to\game res://TerrainWaterPreview/preview.tscn -- --data=C:\absolute\path\to\godot-natural-banks-v4
```

Move with **WASD** and **Q/E** down/up without holding a mouse button. Press
**Space** to toggle mouse-look for trackpads; holding **right mouse** also works.
Use **Shift** for faster movement and the wheel to change speed. **1/2/3/4/5**
select bend, lake, upper-valley, overview and lake-mouth views of the reference 4 km map.
**Esc** releases the mouse and clears toggled mouse-look; switching away from the window releases it
too. These are inspection cameras, not a gameplay character controller.

The export preserves meter units and maps `(x, y, elevation)` to
Godot `(x, elevation, z=y)`. It records the measured float32 height error and
rejects errors above 1 mm. Heights are not normalized. Regions use edge-repeated
padding to multiples of 256 samples; `valid_shape_yx` identifies the original
domain. Padding is not new generated terrain. River coordinates, stages and
full widths are preserved; the adapter converts full widths to Waterways'
half-width convention and uses eight longitudinal subdivisions with the plugin's
standard tangent smoothing rather than a coarse ribbon. Lake triangles use wet
lake nodes at their prescribed levels, so shoreline detail remains limited by
the source spacing.

The preview closes the open river ribbons at non-lake endpoints and confluences
with rounded surface patches at the existing water-guide elevation. Native
ribbon triangles and earlier patches are subtracted first, avoiding overlapping
water faces and coplanar flicker. Patches retain the adjacent Waterways material
and UV frame; terrain still occludes dry banks and exposed bars. These are
inspection-mesh closures, not additional channel carving or simulated springs.

M Terrain resources are cached under `user://terrain-water-preview/v1/`, keyed
by the export manifest checksum. The preview checks file hashes, region
round-trips, generated river triangle area/width and, with a display, native
terrain node heights. Normal terrain updates start only after initialization.

```powershell
# Resource and actual river-mesh checks, without constructing a native render grid:
godot --headless --path C:\path\to\game res://TerrainWaterPreview/preview.tscn -- --data=C:\absolute\path\to\godot-natural-banks-v4 --smoke
# Full native terrain check with a display; exits after saving the image:
godot --path C:\path\to\game res://TerrainWaterPreview/preview.tscn -- --data=C:\absolute\path\to\godot-natural-banks-v4 --capture=C:\absolute\path\to\preview.png
```

Headless success prints `TERRAIN_WATER_DATA_SMOKE_OK`, not render validation.
The pinned M Terrain native render grid proved unstable with Godot's headless
dummy renderer, so this mode deliberately checks resources/meshes only.
A displayed run checks native terrain heights within 1 mm and prints
`TERRAIN_WATER_PREVIEW_OK`. Waterways flow/foam maps are **not baked** here; this is
an inspection scene, not final water-material acceptance. The reference export
has 32 reaches and about 0.002 mm maximum float32 height error. Godot 4.7.2
.NET on Windows was tested headlessly and with Vulkan Forward+ rendering.
Native Linux/macOS execution and shipping-game integration remain unverified.

The endpoint geometry regression checks use the installed adapter and plugins:

```powershell
godot --headless --path C:\path\to\game --script C:\absolute\path\to\generator\tests\test_preview_geometry.gd
# Trackpad controls and actual mouse capture require a displayed window:
godot --path C:\path\to\game --script C:\absolute\path\to\generator\tests\test_preview_geometry.gd -- --controls
```

They check subtraction area, contained and reversed triangles, domain clipping,
rounded endpoint coverage, face winding, material reuse and non-overlap with
the original ribbon. Success prints `TERRAIN_WATER_GEOMETRY_TEST_OK`.
The displayed control checks verify button-free movement, Space toggling,
captured-only mouse-look, RMB compatibility, key-repeat suppression and cursor
release on Esc/focus loss. Success prints `TERRAIN_WATER_CONTROLS_TEST_OK`.

## Refine a selected reach

After generating the default 4 km reference bundle:

```powershell
terrain-water refine --source .\generated\reference-4km --config .\examples\reach-reference.json --output .\generated\reach-reference
```

This example selects a 96 x 160 m reach below the lake, using 2 m rectangles
(four finite-volume triangles per rectangle). It is **a transient diagnostic,
not a validated final river or a steady-state solution**. Its discharge is
approximately the regional mean runoff at that reach; roughness, grain size,
concentration and stages are illustrative forcing, not calibrated observations.
Other regional scenarios require their own bounds and boundary conditions.

- `bounds_m` is `[xmin, ymin, xmax, ymax]` in the regional coordinates. Bounds
  must follow coarse control-volume faces `(i+0.5)*spacing`, stay within the
  active domain, and refined spacing must divide coarse spacing exactly.
- A slope-limited, positivity-preserving reconstruction transfers bedrock and
  alluvium cell means. Their integrated volumes are checked independently.
  Higher resolution does not invent fine bathymetry missing from the regional
  terrain; additional geometry must develop through the modeled processes.
- `inflow_m3_s` supplies mixture volume to a buffer along `inlet_side`.
  `inlet_buffer_m` fixes its physical width across resolution changes; it must
  span whole refined cells and at most half the reach length.
  ANUGA's native inlet operator levels that buffer and preserves its local
  velocity. This is a buffered source, **not** a prescribed velocity boundary.
  Exclude it from physical interpretation and place it away from features of
  interest. The opposite edge has prescribed stage with transmissive momentum;
  other edges are walls. This setup is not appropriate for arbitrary confluences,
  lateral tributaries, supercritical outlet flow, or unconfined floodplains.
- `initial_stage_m` defines an initially motionless pool, dry where the bed is
  higher. `outlet_stage_m` prescribes downstream water elevation, not depth.
  Water input and initial storage are both recorded. Local rain is omitted;
  inflow must represent the intended upstream supply.
- `manning_n` uses seconds per meter^(1/3). A positive `sediment_diameter_m`
  enables a single noncohesive fraction, Smith-McLean entrainment, well-mixed
  settling, density 2650 kg/m3 and critical Shields parameter 0.047. Porosity
  comes from the source bundle. `inflow_solid_fraction` is a volumetric fraction
  of that supplied mixture; zero diameter disables sediment entirely.
- The finite bedrock floor is enforced and checked. Bedrock itself is not
  eroded locally. Morphological acceleration is fixed at 1; repose smoothing,
  bedload and a bank-failure/secondary-flow closure are **not enabled** in this
  reach prototype. Separate component tests audit closed and open bedload using
  an independent boundary-solids ledger at every native fractional step. That
  ledger reads ANUGA 4.2.0's limited transport vectors and boundary policies;
  it does not infer exported sediment from the resulting bed change.
- CPU execution uses ANUGA's native `legacy` mode, DE0 and one OpenMP thread,
  without GPU or MPI requirements or silent backend fallback. DE0 was selected
  after checking wet/wet dam-break convergence and observing a small coarse-grid
  undershoot with DE1. This is not a universal monotonicity guarantee.

The local bundle contains triangle connectivity, absolute node/centroid
coordinates, areas, bedrock, initial/final bed, stage, momentum, suspended solid
volume per area and a buffer mask. Its manifest records units, source-manifest
hash, checksums, solver configuration, environment, budgets and limitations;
the PNG shows water depth and bed change. Existing outputs are never overwritten.

The budget distinguishes mixture depth from pure water: sediment deposition
raises the porous bed and reduces column depth while ANUGA holds stage fixed
during exchange. Checks account for bed displacement, suspended solid volume,
porosity, boundary fluxes and inlet supply, rather than incorrectly requiring
column volume alone to remain constant.

For the separate open-bedload component tests, geometric column-plus-bed closure
is **not** sufficient: ANUGA holds stage fixed while importing or exporting bed
grains, which can leave an unexplained liquid-volume change. Diagnostics report
`column_bed_geometric_residual_m3`, `mixture_volume_residual_m3`, and
`liquid_volume_residual_m3` separately, and warn on excessive liquid residuals.
Open bedload is therefore not liquid-conservation validated or enabled in the
reach prototype. No compensating water source is silently added.

Regional files are **never changed or merged** by refinement. Reintegration needs
drainage/backwater/connectivity checks and, where necessary, another catchment
solve. This prototype does not establish realistic banks, meander migration,
bars, oxbows or resolution-independent morphology.

With the same forcing and a fixed 4 m inlet buffer, the 1 m reference run exported
17% less water and 45% less solid sediment than the 2 m run. Although both close
their budgets, **the reach is not grid-converged**. The inherited D8 footprint
remains visible. New exports and CLI output explicitly mark the result
`diagnostic_only`; bank/process validation and case convergence are required
before using it as generated river geometry. Conservation alone is not
morphological accuracy.

## Experimental alluvial solver evaluation

Nays2DH is being evaluated separately because its model includes bank erosion
and secondary-flow options. It has **not** replaced ANUGA or been connected to
regional generation. The pinned source now builds with GNU Fortran and runs a
headless fixed-bed flume on Windows. Linux and native Apple Silicon builds remain
unverified; resolving their dependencies is not equivalent to executing them.

Use the separate environment, not the working generator environment: the iRIC
SDK requires HDF5 **1.12**, incompatible with the newer HDF5 used by the main
environment. Prerequisites are Git, a native C/C++ toolchain, and GNU Fortran
(`gfortran`) on PATH. Windows additionally needs an x64 Visual Studio developer
shell for the SDK's C++ build; GNU Fortran compiles the solver separately.

```text
micromamba create -p .\.build-tools\nays-env -f environment-nays.yml
micromamba activate .\.build-tools\nays-env
python tools/build_nays.py --jobs 2
python tools/smoke_nays.py --output generated/nays-portability-smoke
```

On Linux/macOS, substitute `./.build-tools/nays-env` for the environment path.
In PowerShell use `.\tools\build_nays.py`, `.\tools\smoke_nays.py`, and
`.\generated\nays-portability-smoke`. Choose a new output directory for each run.
The helper fetches and verifies:

- [Nays2DH](https://github.com/iRICsolvers/v4_Nays2DH), commit
  `0cc4087c427b8df6a8aa70b528bb1fa47248ea5a`.
- [iRIC SDK](https://github.com/i-RIC/iriclib_v4), v4.0.58, commit
  `4f9a7d8ba324604819c02fa2408aed312483af96`.

The original checkouts remain untouched. Only a build-tree solver copy replaces
Intel-specific command-line intrinsics with standard Fortran equivalents.
CMake adapts the dependency target name and selects GNU-compatible SDK entry
points. The smoke runner uses the recorded compiler's runtime directory before
Conda's DLL directories, avoiding a Windows pthread-runtime startup conflict.
No GUI, WSL, Intel Fortran, GPU, or macOS-specific API is required by this recipe.
Review upstream and bundled dependency licenses before redistributing binaries.

The smoke case is a 40 x 10 m wet flume at 1 m spacing for 10 physical seconds.
It checks native SDK input/output, final time, field shapes, finite values,
nonnegative depth and a fixed bed. Bed changes compare native initial/final
outputs: Nays2DH reconstructs cell beds at output nodes, changing the initial
boundary samples by half a cell's bed slope. This resampling is reported
separately, not mistaken for erosion.

Successful runs publish the input/result CGNS file, lossless field arrays,
solver log and checksummed report atomically. The result is explicitly
`headless_smoke_only`: it does **not** qualify steady flow, water/sediment budgets,
bedload, bank erosion, bars, meanders or grid convergence. Those benchmarks are
required before selecting this as the alluvial production solver.

### Mobile-bed trench benchmark

`tools/benchmark_nays.py` tests the gentle (1:10) van Rijn (1986b) trench
against the hand-digitized 15-hour profiles distributed with ANUGA at commit
`44ed9a1ff7c676de0d52c6cce72ab6e35a031245`. It fetches a separate immutable
reference checkout, retains attribution, and copies the two reference CSVs into
each result. These are secondary digitizations, not original laboratory tables:
uncertainty is approximately 0.1 m horizontally and 0.003 m vertically. Only
the reported downstream profile is compared; the unmeasured floor is not scored.

Rebuild first. The build now installs a **separate** `terrain-water-nays-audit`
executable. The original executable and upstream source trees remain unchanged.
The benchmark controls explicitly prescribe measured upstream bedload and
depth-averaged suspended concentration, initialize suspension at that same
concentration, and use the measured 0.013 m/s settling velocity separately from
the 160 micrometer bed grain. Stock Nays equilibrium boundaries cannot prescribe
these two sediment supplies independently. Two closure multipliers are calibrated
only against local normal-flow transport capacity on short plane-bed probes,
to within 1% of the measured approach loads; trench profiles are never fitted.
These are not developed-flow qualification runs. Interior transport, native
floor handling, stage-held morphology coupling and stop semantics are unchanged.
MORFAC is **1**; 15 hours means 54,000 actual simulated seconds.

```text
python tools/build_nays.py --jobs 2
python tools/benchmark_nays.py --hours 0.01 --output generated/nays-trench-short
python tools/benchmark_nays.py --output generated/nays-trench-15h
```

In PowerShell use backslashes in these paths. A short run is diagnostic only,
never a substitute for the full experiment. The default grid has 0.1 m axial
spacing, two transverse rows and a 0.02 s timestep. Reusing an output path is
refused. Inputs, results, native logs, actual cell inventories, native face-flux
ledgers, exact observer/CMake sources, calibration history and checksummed reports
are published atomically. The audit executable also emits the requested final
CGNS state when its time falls between regular output intervals, without changing
native integration or stopping early.
Native outputs beyond the requested measurement time are not mistaken for its
final state; the matching CGNS frame and ledger sample are selected explicitly.
A numerically completed but failed benchmark is retained with explicit failed
status and a nonzero command exit code.

Acceptance gates are declared before running:

- At every output sample, true liquid and total-solid residuals must each be
  below **0.1% of absolute throughput/storage scale plus 1e-8 cubic meters**.
  Incoming and outgoing fluxes are accumulated separately at every timestep.
  For solids the scale is the maximum of total sediment throughput, absolute
  bed-solid plus suspended-storage changes, and initial suspended inventory.
  For liquid it is the maximum of total hydraulic throughput, absolute liquid
  storage change, and initial free-column liquid inventory.
- Liquid storage excludes suspended solids and includes the change in
  saturated bed-pore water. A geometric stage/bed identity is reported separately
  and cannot satisfy the physical conservation gate. Native boundary reservoir
  strips (first and last cell columns) are excluded from the control volume.
- Native states must be finite, depths nonnegative and the erodible floor respected.
  The finite 1 m erodible layer must actually be active in the native solver.
  The independent cell sums must agree with the native audit inventories and
  final audit/CGNS times must match.
- Actual mean water and sediment imports must be within 1% of experimental
  forcing for the full benchmark. The prescribed suspended concentration tracks
  actual water discharge; it is not secretly treated as an exact mass flux.
- Only a full 15-hour result can pass the measured-window profile gate:
  bed RMS error below 0.03 m and deepest-profile position error at most 1.5 m.
  No position/datum fitting or extrapolation is allowed.

Even a passing trench case does not qualify migrating banks, bars, bends,
resolution convergence, or regional map integration.

The Windows CPU run at `generated/nays-trench-15h` completed all **54,000 physical
seconds** and passed these gates. The 28 measured stations have **0.025162 m RMS**
bed error and **0.55 m** deepest-position error. Total-solid residual is
`-7.73052e-6 m3`; true-liquid residual is `-0.00628573 m3` across
`10740.62 m3` of hydraulic throughput. These are nonzero native residuals,
not numerical corrections or proof of exact conservation. The bed changed by
up to 0.148593 m and retained at least 0.927024 m of its 1 m erodible layer.
The benchmark uses the explicit experimental controls above, not stock
equilibrium forcing. Passing this broad gate is not a close pointwise fit:
the model overfills the trench, with mean remaining-depth bias `-0.022743 m`,
maximum station error `0.036748 m`, and deepest sampled profile about 0.043 m
versus the measured 0.079 m. This systematic bias still needs investigation;
it must not be hidden by the aggregate RMS result.
Native Mac/Linux runs and grid/bank/bend qualification
remain pending. A separate mobile-bed regression with those controls disabled
produced all six final native fields bit-for-bit equal to the original executable.

### Independent grid/timestep sensitivity

The completed Windows experiment is a full 15-hour **2 x 2 sensitivity matrix**,
not a claim of asymptotic convergence:

| Case | Axial spacing | Physical timestep |
| --- | --- | --- |
| baseline | 0.10 m | 0.010 s |
| half-step | 0.10 m | 0.005 s |
| half-grid | 0.05 m | 0.010 s |
| half-both | 0.05 m | 0.005 s |

The original proposed 0.020 s timestep failed the 0.05 m plane-bed pilot:
native Nays stopped with floating-point invalid/overflow flags before writing
the second state. A 0.010 s timestep completed the short fine-grid check. Before
any full sensitivity run, the matrix was therefore moved to 0.010/0.005 s at
both resolutions, with the comparison limits below unchanged. This establishes
an observed stability constraint, not its precise CFL threshold or root cause.

Use `--dt` to change the physical timestep and `--calibration-from` to freeze
both closure multipliers from the same existing benchmark report. The reference
must have compatible sources, physical forcing and successful numerical/forcing
checks; its measured-profile score is not used to select coefficients. The exact
reference is copied into every new bundle. A frozen run measures normal-flow
capacity without recalibrating it, and records the explicit timestep, source
hashes and calibration provenance.

Before any matrix run, the sensitivity criteria were fixed as:

- Every case must satisfy the existing physical budget, state and actual-forcing
  gates, run 54,000 seconds with MORFAC=1, and use identical frozen coefficients.
- Compare timestep changes at each fixed grid, and grid changes at each fixed
  timestep. Compare native profiles over the same measured physical window,
  without datum/position fitting or extrapolation. Spatial RMS differences use
  the exact integral of the squared piecewise-linear profile difference, not
  an average biased by the number of grid nodes.
- A pair is insensitive at these tested settings only if profile RMS change is
  at most **0.003 m**, maximum change at most **0.006 m**, and deepest-position
  change at most **0.1 m**. These limits use the digitization uncertainty, not
  the size of the observed model bias.
- Cross-case mean water/sediment imports must agree within **0.1%**. Initial
  reconstructed profiles are compared separately; native one-cell boundary
  reservoir strips get narrower under grid refinement, so their total
  inventories must not be directly compared as identical physical volumes.

All four cases completed 54,000 physical seconds with frozen coefficients and
passed the physical budget, state, forcing and broad experimental-profile gates.
The comparison status is `insensitive_at_tested_settings`:

| Independent change | Profile RMS change | Maximum change | Deepest-position shift |
| --- | --- | --- | --- |
| Halve timestep, 0.10 m grid | 0.0393 mm | 0.1104 mm | 0 m |
| Halve timestep, 0.05 m grid | 0.0407 mm | 0.1165 mm | 0 m |
| Halve grid, 0.010 s timestep | 0.2837 mm | 0.5045 mm | 0.025 m |
| Halve grid, 0.005 s timestep | 0.2852 mm | 0.5076 mm | 0.025 m |

Actual mean imports agree within `0.00000921%`. The initial reconstructed
profiles differ by 0.1800 mm RMS and at most 1.2500 mm under grid refinement;
they are identical under timestep changes. These are separate initial-geometry
diagnostics, not corrections to the final-profile differences.

The experimental mismatch remains: RMS errors are 25.09-25.22 mm and signed
remaining-depth biases are -22.89 to -22.71 mm. Deepest sampled model depths
remain 43.05-43.15 mm versus the measured 79 mm. Thus these tested halvings do
not explain the overfilling. This is not asymptotic or transverse convergence,
nor evidence identifying a unique physical closure as the cause. The next
qualification step is investigating the transport/forcing assumptions without
fitting the trench profile, before curved-channel and bank validation.

Results persist in `generated/nays-sensitivity-comparison/report.json` and
`comparison.png`, with the four native bundles retained alongside them. All 72
native-bundle file checksums, input-report/reference hashes, final ledger times
and the comparison image hash were independently verified; dense numerical
quadrature also reproduced all four pairwise profile integrals.

For example, in the isolated Nays environment:

```text
python tools/benchmark_nays.py --dt 0.005 --spacing 0.1 --calibration-from generated/nays-trench-15h/report.json --output generated/nays-sensitivity-half-step
```

In PowerShell use backslashes. All four cases must use the same calibration
reference; do not silently recalibrate each resolution.

After all four runs, use `tools/compare_nays.py` in the **main generator
environment**, where Matplotlib is already installed. In PowerShell:

```powershell
python .\tools\compare_nays.py `
  --baseline .\generated\nays-sensitivity-baseline `
  --half-step .\generated\nays-sensitivity-half-step `
  --half-grid .\generated\nays-sensitivity-half-grid `
  --half-both .\generated\nays-sensitivity-half-both `
  --output .\generated\nays-sensitivity-comparison
```

On Linux/macOS, use forward-slash paths and the shell's continuation syntax.
The comparator checks every input checksum, retained observer source,
frozen-reference hash, exact matrix settings and common build. It independently
recomputes budgets, actual imports and measured-profile scores. Its atomic
output contains a checksummed comparison plot and a JSON report distinguishing
experimental error, numerical sensitivity and failed physical-quality gates.
Changing coefficients between cases is an error, not evidence of convergence.

## Installing without PyPI downloads

Use [micromamba](https://mamba.readthedocs.io/en/latest/installation/micromamba-installation.html)
or Conda to install dependencies from **conda-forge only**. The build helper then
fetches pinned upstream GitHub sources for Landlab and its missing dependencies.
It disables Python package-index access and build isolation; missing dependencies
are errors, not an invitation to fetch from another index.

Prerequisites:

- Git and Python 3.12 (Python is installed by the environment).
- Windows: Visual Studio 2022 C++ tools and a Windows SDK; use the **x64 Native
  Tools Command Prompt** and activate the environment there.
- Linux: a C++17 compiler and OpenMP development runtime.
- macOS: Xcode command-line tools and OpenMP. Install `llvm-openmp` from
  conda-forge, and set `OPENMP_PREFIX` to the activated environment's prefix.

Create and activate the environment (Windows):

```text
micromamba create -p .\.conda -f environment.yml
micromamba activate .\.conda
```

On Linux/macOS, use `./.conda` instead of `.\.conda`. Then:

```text
python tools/build_landlab.py --jobs 2
python -m pip install --no-index --no-deps --no-build-isolation -e .
python -m pip check
terrain-water doctor
python -m pytest
ruff check src tools tests
```

In PowerShell, invoke the build script as `python .\tools\build_landlab.py --jobs 2`.
If micromamba shell activation is unavailable, use
`micromamba run -p .\.conda python ...` on Windows (use `./.conda` on Linux/macOS)
from the appropriate compiler shell.
On macOS, set `export OPENMP_PREFIX="$CONDA_PREFIX"` after installing OpenMP.
Limit `--jobs` according to available memory; the default is two workers.

For the local Windows bootstrap, the verified micromamba executable is retained
in `.build-tools`. Run diagnostics from PowerShell without global installation:

```powershell
$env:MAMBA_ROOT_PREFIX = Join-Path $PWD '.build-tools\mamba25'
& .\.build-tools\micromamba.exe run -p .\.conda terrain-water doctor
```

The helper uses these exact upstream revisions:

| Dependency | Release | Commit |
| --- | --- | --- |
| [Landlab](https://github.com/landlab/landlab) | 2.12.0 | `1cc25c777dc73c1fe83645f1f1c6356f82ff56d6` |
| [requireit](https://github.com/mcflugen/requireit) | 0.12.0 | `b55cd93ee29d08c5d70d63e9a810daf59fd161ad` |
| [py-richdem](https://github.com/mcflugen/py-richdem) | 2.2.0rc3 | `a725da5e6fb32fc7c6dc9cbd7387237fd01398ac` |

`py-richdem` is a prerelease and includes a GPL-3.0-only dependency, unlike
Landlab's MIT license. Review upstream licenses before redistributing this
environment or its compiled libraries. These are offline tooling dependencies,
not proposed additions to the shipped game's runtime.
ANUGA 4.2.0 is installed natively from conda-forge, not built by the Landlab
helper. Native packages are available for the three target architectures;
package availability does not replace native execution tests. Its package
metadata declares Apache-2.0; review the bundled license and source notices
before redistribution.

Sources and native build outputs stay in the ignored `.build-tools` directory.
The helper rejects unexpected source revisions or tracked edits rather than
resetting an existing checkout. Environment dependencies are not yet fully locked
across platforms; record resolved versions when validating a platform.

### Windows package-cache paths

If micromamba fails extracting deeply nested files, use a short package-cache
directory via `CONDA_PKGS_DIRS`. Micromamba 2.5.0 was used for the initial local
setup; 2.10.0's longer cache layout encountered extraction failures here.
Do not disable TLS verification or change global package-index configuration.

## What the tests establish

- Native flow routing accounts for uniform runoff over a small catchment.
- A separate lake-routing surface preserves actual basin bathymetry.
- RichDEM's compiled depression-filling extension executes.
- The diagnostic command works outside the repository directory.
- Lake storage, outlet activation, dry/still-water behavior, and timestep refinement.
- Water/solid budgets and non-duplicated runoff in cascading lakes.
- Repeatable seeded evolution, lossless exports, checksums, and overwrite protection.
- Still-water balance and analytical Manning flow for Landlab's local-inertial
  component. Its uniform-flow test disables neighbor smoothing with theta=1;
  this is not the selected full-momentum reach solver.
- ANUGA still water over a nonflat bed and analytical Manning equilibrium;
  frictionless nonlinear wet/wet dam-break depth and momentum against the
  analytical Stoker solution on two grids.
- Suspended deposition, shear-driven entrainment and closed-domain bedload,
  with pore-corrected solids and mixture-volume accounting.
- Exhaustion of a thin erodible layer without erosion below its base, and the
  dimensional cohesive excess-shear law above/below critical stress. This checks
  the material law, not bank geometry or calibration; cohesive material is not
  enabled in the reach example.
- Conservative coarse/fine material transfer, finite alluvium, nonzero open
  water/sediment fluxes, portable reach exports and source/overwrite protection.

The native workflow builds and tests on Windows, Linux, and Apple Silicon,
retains a quickstart bundle from each platform, and compares their physical
fields in a dependent job. Compare downloaded bundles locally with
`python tools/compare_bundles.py REFERENCE CANDIDATE`; numerical agreement uses
tolerances rather than archive/image byte equality. CI has not yet been run.

These are focused numerical checks, not proof that channel migration or the
coupled geological/hydrological model is scientifically calibrated.
