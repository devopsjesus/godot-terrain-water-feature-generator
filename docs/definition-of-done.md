# Definition of done: hill-country valley

**Status: approved on 2026-12-24.** Change a range or threshold only by
agreement, not to make a map pass.

Target: a 4 x 4 km map of rolling hill country where a winding river flows
through a natural lake.

## The test

Five maps, seeds 101 to 105, with identical causes (uplift, rock, rain, dam).

| Part | Requirement | How many maps |
| --- | --- | --- |
| Must-haves | Water never flows uphill; a river enters and leaves the lake; closed hollows cover no more than 8.9% of the land | All five |
| Measures | No more than 2 of the measures below outside the real range | At least four |
| Your eyes | You approve the fixed views | The set of five |

Passing the numbers is necessary, not sufficient.

## Measures

Ranges come from 20 real 4 km sites. All values are measured at 8 m spacing by
the same code for real terrain and for our maps.

| Measure | What it catches | Real range | Real median |
| --- | --- | --- | --- |
| Relief (m), 5th to 95th percentile | Flat maps | 83 to 282 * | 138 |
| Median slope (degrees) | Flat ground | 4.7 to 28.4 | 7.0 |
| Steep slope (degrees), 90th percentile | No valley sides | 12.2 to 40.6 | 18.3 |
| Closed hollows (share of land) | Ground no water has shaped | up to 0.089 | 0.006 |
| Valley depth (m) below surroundings within 200 m | Rivers scratched onto a plain | 2.5 to 41.5 | 6.4 |
| Profile concavity | Rivers that do not flatten downstream | 0.20 to 1.22 | 0.60 |
| Junction angle (degrees) | Comb-like tributaries | 45 to 76 | 60 |
| Spread of channel directions, 0 to 1 | Parallel or grid-aligned channels | 0.95 to 0.99 | 0.98 |
| Lake area (km2) | Puddles or inland seas | 0.049 to 0.81 * | 0.11 |
| Shoreline development (circle = 1) | Oval bowl lakes | 1.24 to 2.21 | 1.53 |
| Main river sinuosity | Ruler-straight or looping rivers | 1.04 to 1.56 | 1.18 |
| Bend wavelength / channel width, when bends exist | Wiggles or oversized bends | 7 to 15 ** | about 11 |

\* Partly set by how sites were chosen (relief 50 to 300 m, lake 0.03 to
0.8 km2), so these are choices more than findings.

\*\* From published river surveys (Leopold and Wolman, 1960), not measured here.

## Where current maps stand

`landscape` maps (2026-12-26):

| Seeds | Meet must-haves | Pass | Chance a set of five passes |
| --- | --- | --- | --- |
| 101 to 105 (the test) | 5 of 5 | 5 of 5 | The set passes |
| 401 to 424 (used for tuning) \*\*\* | 24 of 24 | 22 of 24 | 94% |
| 501 to 524 (held back) | 24 of 24 | 22 of 24 | 94% |

\*\*\* Measured before bends were limited to a radius of 1.5 channel widths and
kept clear of neighbouring channels, and before the landslide dam got a lobed,
hummocky surface, banked debris and a spillway that finds its own way over it.

Trust the held-back row, though these seeds have now been re-run after each of
those changes, so it is no longer a first look. Before the reliability changes,
401 to 424 scored 16 of 24, with 20 meeting the must-haves and a 30% chance for a
set.

**Read this with the following in mind.** Each map is now cut from the eroded
world by the rule used for the real sites (around a lake, 50 to 300 m of relief),
so relief no longer tests anything and lake area only partly does. Shoreline
development is still the most common miss: our drowned valleys branch more than
real lakes.

The C# generator, which draws its own random numbers and so makes different maps
from the same seeds, scored 20 of 24 on seeds 501 to 524, with all 24 meeting the
must-haves.

The visual review is still open.

The earlier maps this target replaced all failed, with 7 to 10 measures outside.

## Fixed views

Keys 1 to 4 in the Godot preview. Each is placed from map features, so it works
for any seed:

1. Straight down, whole map.
2. High above the river outlet, looking upstream.
3. 20 m above the lake inlet, looking across the lake.
4. 10 m above the main river halfway along, looking upstream.

Look for: rivers sitting in valleys, a shoreline that follows the land, no
grid-aligned lines or right-angle joins, and five maps that are clearly
different places.

## How far to trust this

- **The rule was tried on real places.** Judging each site against ranges from
  the other 19, 17 of 20 pass.
- **Noise can come close.** Random fractal surfaces with no physics missed only
  1 to 4 of the 8 terrain measures. Seven of eight had too many hollows, which
  is one reason that limit is mandatory.
- **US sites only**, from Vermont, Pennsylvania and New York, Maine, Washington,
  Oregon and California.
- **Many reference lakes are probably glacial.** We do not model glaciers, so
  our lake needs another cause, such as a landslide dam.
- **Man-made lakes** were screened with mapped dams and names, then two more
  were excluded by eye. Some may remain.
- **8 m spacing** cannot judge banks, bars or streams a few metres wide.

## Reproduce

Sites are in [hills-sites.json](../references/hills-sites.json) and measurements
in [hills-measured.json](../references/hills-measured.json). Data is USGS 3DEP
and NHDPlus HR, both public domain; downloads are cached in `generated/`.

```powershell
python .\tools\references.py score .\generated\meander-tributaries-v1   # offline
python .\tools\references.py measure   # downloads and re-measures the sites
python .\tools\references.py select    # picks a new site set; changes the ranges
```

`select` queries live services, so a later run may choose different sites.
