"""Hill country carved by running water from causes only: uplift, rock and outlets.

No valley, ridge or river path is supplied. A domain larger than the game map is
eroded from low random relief and the central square is kept.

The domain is an irregular mesh, because a square grid leaves valleys running
along its eight flow directions. Channels follow stream-power erosion (implicit
scheme of Braun and Willett, 2013); hillslopes follow slope-limited soil creep
(Roering et al., 1999). Valleys then fill with sediment up to the slope their
rivers need to carry it, which gives them flat floors.
"""

import hashlib
import json
import tempfile
import time
from dataclasses import asdict, dataclass, fields
from heapq import heappop, heappush
from pathlib import Path

import numpy as np
from numba import njit
from scipy.interpolate import CloughTocher2DInterpolator
from scipy.ndimage import gaussian_filter, map_coordinates
from scipy.spatial import Voronoi

from terrain_water.flood import flood
from terrain_water.water import add_water, chains

MAP_SIZE_M = 4000.0
MAP_SPACING_M = 8.0
MAX_SLOPE_RATIO = 0.9  # keeps the creep law finite as slopes approach critical


@dataclass(frozen=True)
class Causes:
    domain_size_m: float = 8000.0
    spacing_m: float = 16.0
    years: float = 1_500_000.0
    step_years: float = 5_000.0
    uplift_m_per_year: float = 1.5e-4
    erodibility: float = 2e-5
    area_exponent: float = 0.5
    # Rock strength varies as lognormal noise: spread of ln(K) and patch size,
    # with a second, four-times-finer set of patches at `rock_fine_weight`.
    rock_variation: float = 0.8
    rock_patch_m: float = 450.0
    rock_fine_weight: float = 0.5
    # Unevenness inherited from earlier geology; erosion reorganizes it.
    inherited_relief_m: float = 60.0
    inherited_patch_m: float = 800.0
    diffusivity_m2_per_year: float = 0.03
    critical_slope: float = 0.7
    # Regional tilt toward the single open edge (y = 0).
    tilt: float = 0.002
    # Sediment load: the slope a river draining 1 km2 needs to carry it. 0 = no fill.
    sediment_grade: float = 0.009
    sediment_river_area_m2: float = 200_000.0
    # How steeply valley floors rise from the river toward the hillsides.
    valley_side_slope: float = 0.012
    # Climate: flood flow per km2 of catchment, which sets river width and depth.
    flood_runoff_m3_per_s_per_km2: float = 0.5
    stream_area_m2: float = 1_000_000.0  # smallest catchment with a visible river
    # How far a freely eroding bend has moved, in channel widths. 0 = no meanders.
    meander_widths: float = 10.0
    # Manning's n of the channel bed; 0.035 suits a clean natural stream (Chow, 1959).
    channel_roughness: float = 0.035
    # The tallest landslide that may block a river to make the lake. 0 = no slide.
    landslide_dam_height_m: float = 15.0

    def __post_init__(self):
        for item in fields(self):
            value = getattr(self, item.name)
            if type(value) not in (int, float) or not np.isfinite(value) or value < 0:
                raise ValueError(f"{item.name} must be a finite nonnegative number")
        for name in ("spacing_m", "step_years", "erodibility", "critical_slope",
                     "rock_patch_m", "inherited_patch_m", "sediment_river_area_m2",
                     "flood_runoff_m3_per_s_per_km2", "stream_area_m2", "channel_roughness"):
            if getattr(self, name) == 0:
                raise ValueError(f"{name} must be positive")
        if self.domain_size_m < MAP_SIZE_M + 8 * self.spacing_m:
            raise ValueError("domain_size_m must exceed the map by 8 mesh spacings")

@dataclass(frozen=True)
class Mesh:
    points: np.ndarray  # (node, xy)
    outlet: np.ndarray
    neighbors: np.ndarray  # (node, slot), padded with -1
    distances: np.ndarray  # same layout as neighbors
    edges: np.ndarray  # (edge, node pair)
    face_over_distance: np.ndarray
    edge_length: np.ndarray
    cell_area: np.ndarray


def build_mesh(rng: np.random.Generator, causes: Causes) -> Mesh:
    side = round(causes.domain_size_m / causes.spacing_m) + 1
    axis = np.arange(side) * causes.spacing_m
    x, y = np.meshgrid(axis, axis)
    jitter = rng.uniform(-0.3, 0.3, (side * side, 2)) * causes.spacing_m
    points = np.column_stack((x.ravel(), y.ravel())) + jitter
    # Mirroring across each edge bounds every cell exactly at a no-flux outline.
    low, high = -causes.spacing_m / 2, axis[-1] + causes.spacing_m / 2
    everything = points
    for column in (0, 1):
        below = everything[everything[:, column] < low + 3 * causes.spacing_m].copy()
        above = everything[everything[:, column] > high - 3 * causes.spacing_m].copy()
        below[:, column] = 2 * low - below[:, column]
        above[:, column] = 2 * high - above[:, column]
        everything = np.concatenate((everything, below, above))
    voronoi = Voronoi(everything)
    pairs = voronoi.ridge_points
    ours = np.any(pairs < len(points), axis=1)
    pairs, ridges = pairs[ours], np.asarray(voronoi.ridge_vertices)[ours]
    ends = voronoi.vertices[ridges]
    face = np.linalg.norm(ends[:, 0] - ends[:, 1], axis=1)
    length = np.linalg.norm(everything[pairs[:, 0]] - everything[pairs[:, 1]], axis=1)
    area = np.zeros(len(points))
    for end in (0, 1):
        inside = pairs[:, end] < len(points)
        np.add.at(area, pairs[inside, end], (face * length / 4)[inside])
    interior = np.all(pairs < len(points), axis=1) & (face > 1e-6)
    edges, length, face = pairs[interior], length[interior], face[interior]
    both = np.concatenate((edges, edges[:, ::-1]))
    order = np.argsort(both[:, 0], kind="stable")
    both, lengths = both[order], np.concatenate((length, length))[order]
    counts = np.bincount(both[:, 0], minlength=len(points))
    slot = np.arange(len(both)) - np.repeat(np.cumsum(counts) - counts, counts)
    neighbors = np.full((len(points), counts.max()), -1)
    distances = np.zeros(neighbors.shape)
    neighbors[both[:, 0], slot] = both[:, 1]
    distances[both[:, 0], slot] = lengths
    outlet = np.arange(len(points)) < side  # the first row, along y = 0
    return Mesh(points, outlet, neighbors, distances, edges, face / length, length, area)


@njit(cache=True)
def _receivers(filled, neighbors, distances, outlet):
    """Steepest downhill neighbour of every node on a surface without hollows."""
    receiver = np.arange(filled.size)
    reach = np.ones(filled.size)
    for node in range(filled.size):
        steepest = 0.0
        for slot in range(neighbors.shape[1]):
            other = neighbors[node, slot]
            if other < 0 or outlet[node]:
                break
            slope = (filled[node] - filled[other]) / distances[node, slot]
            if slope > steepest:
                steepest = slope
                receiver[node] = other
                reach[node] = distances[node, slot]
    return receiver, reach


@njit(cache=True)
def _erode_channels(z, order, receiver, reach, cell_area, rate, exponent):
    """Accumulate drainage area, then erode from the outlets upward."""
    area = cell_area.copy()
    for index in range(order.size - 1, -1, -1):
        node = order[index]
        if receiver[node] != node:
            area[receiver[node]] += area[node]
    for node in order:
        below = receiver[node]
        if below != node and z[below] < z[node]:
            factor = rate[node] * area[node] ** exponent / reach[node]
            z[node] = (z[node] + factor * z[below]) / (1 + factor)
    return area


@njit(cache=True)
def _creep(z, edges, face_over_distance, length, cell_area, outlet, diffusivity, critical,
           duration, substeps):
    step = duration / substeps
    change = np.zeros(z.size)
    for _ in range(substeps):
        change[:] = 0
        for edge in range(edges.shape[0]):
            first, second = edges[edge, 0], edges[edge, 1]
            difference = z[second] - z[first]
            ratio = min(abs(difference) / length[edge] / critical, MAX_SLOPE_RATIO)
            flux = diffusivity * face_over_distance[edge] * difference / (1 - ratio * ratio)
            change[first] += flux
            change[second] -= flux
        for node in range(z.size):
            if not outlet[node]:
                z[node] += step * change[node] / cell_area[node]


@njit(cache=True)
def _fill_valleys(z, neighbors, distances, area, outlet, grade, river_area, side_slope):
    """Raise ground to the slope rivers need to carry their load (graded-river approximation).

    Spreads from the outlets. Where a river's bed is gentler than
    `grade * (area / 1 km2) ** -0.5`, sediment builds up to that slope. The fill
    reaches sideways across the valley until it meets higher ground, rising at
    `side_slope` away from the river as slope debris does.
    """
    filled = z.copy()
    seen = outlet.copy()
    queue = [(0.0, 0)]
    queue.pop()
    for node in range(z.size):
        if outlet[node]:
            heappush(queue, (filled[node], node))
    while queue:
        level, node = heappop(queue)
        for slot in range(neighbors.shape[1]):
            other = neighbors[node, slot]
            if other >= 0 and not seen[other]:
                seen[other] = True
                slope = side_slope
                if area[other] >= river_area:
                    slope = grade * (area[other] / 1e6) ** -0.5
                filled[other] = max(z[other], level + max(slope * distances[node, slot], 1e-9))
                heappush(queue, (filled[other], other))
    return filled


def _route(
    mesh: Mesh, z: np.ndarray, rate: np.ndarray, exponent: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Receivers and drainage area of the surface; a nonzero `rate` also erodes `z`."""
    filled = z.copy()
    order = flood(filled, mesh.neighbors, mesh.outlet)
    receiver, reach = _receivers(filled, mesh.neighbors, mesh.distances, mesh.outlet)
    return receiver, _erode_channels(
        z, order, receiver, reach, mesh.cell_area, rate, exponent,
    )


def drainage(mesh: Mesh, z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Where each node drains and how much land drains through it."""
    return _route(mesh, z.copy(), np.zeros(len(z)), 1.0)


def deposit(
    mesh: Mesh, z: np.ndarray, area: np.ndarray, causes: Causes,
) -> tuple[np.ndarray, np.ndarray]:
    """Return the ground after valleys fill with sediment, and its drainage area."""
    if not causes.sediment_grade:
        return z.copy(), area
    ground = _fill_valleys(
        z, mesh.neighbors, mesh.distances, area, mesh.outlet, causes.sediment_grade,
        causes.sediment_river_area_m2, causes.valley_side_slope,
    )
    return ground, drainage(mesh, ground)[1]


def _noise(rng: np.random.Generator, side: int, patch_cells: float) -> np.ndarray:
    field = gaussian_filter(rng.standard_normal((side, side)), patch_cells, mode="reflect")
    field -= field.mean()
    return field / field.std()


def evolve(seed: int, causes: Causes = Causes()) -> tuple[Mesh, np.ndarray, np.ndarray]:
    """Return the mesh with its final elevation and drainage area."""
    mesh_rng, rock_rng, fine_rng, relief_rng, surface_rng = (
        np.random.default_rng(child) for child in np.random.SeedSequence(seed).spawn(5)
    )
    mesh = build_mesh(mesh_rng, causes)
    side = round(causes.domain_size_m / causes.spacing_m) + 1

    def field(rng: np.random.Generator, patch_m: float) -> np.ndarray:
        values = _noise(rng, side, patch_m / causes.spacing_m)
        return map_coordinates(values, mesh.points[:, ::-1].T / causes.spacing_m, order=1,
                               mode="nearest")

    strength = field(rock_rng, causes.rock_patch_m) + causes.rock_fine_weight * field(
        fine_rng, causes.rock_patch_m / 4,
    )
    rock = causes.erodibility * np.exp(
        causes.rock_variation * strength / np.hypot(1, causes.rock_fine_weight),
    )
    z = (
        causes.tilt * mesh.points[:, 1]
        + causes.inherited_relief_m * field(relief_rng, causes.inherited_patch_m)
        + surface_rng.uniform(0, 1, len(mesh.points))
    )
    z[mesh.outlet] = 0

    # Largest stable explicit creep step at the steepest permitted slope.
    conductance = np.zeros(len(z))
    for end in (0, 1):
        np.add.at(conductance, mesh.edges[:, end], mesh.face_over_distance)
    conductance *= causes.diffusivity_m2_per_year / (1 - MAX_SLOPE_RATIO**2)
    stable = float(np.min(mesh.cell_area / np.maximum(conductance, 1e-30)))
    substeps = max(1, int(np.ceil(causes.step_years / stable)))

    def erode(years: float) -> np.ndarray:
        return _route(mesh, z, rock * years, causes.area_exponent)[1]

    for _ in range(round(causes.years / causes.step_years)):
        z[~mesh.outlet] += causes.uplift_m_per_year * causes.step_years
        erode(causes.step_years)
        _creep(
            z, mesh.edges, mesh.face_over_distance, mesh.edge_length, mesh.cell_area,
            mesh.outlet, causes.diffusivity_m2_per_year, causes.critical_slope,
            causes.step_years, substeps,
        )
        if not np.isfinite(z).all():
            raise RuntimeError("Landscape evolution became nonfinite")
    return mesh, z, erode(0.0)


def crop(
    mesh: Mesh, z: np.ndarray, causes: Causes, spacing: float = MAP_SPACING_M,
) -> np.ndarray:
    """Central game map on a square grid at `spacing`, with its lowest point at zero."""
    first = (causes.domain_size_m - MAP_SIZE_M) / 2
    axis = first + np.arange(0, MAP_SIZE_M + spacing / 2, spacing)
    margin = 4 * causes.spacing_m
    near = np.all(
        (mesh.points >= first - margin) & (mesh.points <= first + MAP_SIZE_M + margin), axis=1,
    )
    surface = CloughTocher2DInterpolator(mesh.points[near], z[near])
    result = surface(*np.meshgrid(axis, axis))
    return result - result.min()


def load_causes(path: Path) -> Causes:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Causes must be a JSON object")
    unknown = set(data) - {item.name for item in fields(Causes)}
    if unknown:
        raise ValueError(f"Unknown causes: {', '.join(sorted(unknown))}")
    return Causes(**data)


def _preview(water, spacing: float, seed: int, output: Path) -> None:
    from matplotlib import colormaps
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import LightSource, ListedColormap
    from matplotlib.figure import Figure

    figure = Figure(figsize=(8, 7), layout="constrained")
    FigureCanvasAgg(figure)
    axis = figure.subplots()
    extent = [0, MAP_SIZE_M, 0, MAP_SIZE_M]
    stride = max(1, round(MAP_SPACING_M / spacing))
    z = water.ground[::stride, ::stride]
    # Skip the blue end of the ramp: low ground here is not water.
    land = ListedColormap(colormaps["terrain"](np.linspace(0.25, 1, 256)))
    axis.imshow(z, origin="lower", extent=extent, cmap=land)
    axis.imshow(LightSource(315, 40).hillshade(z, vert_exag=2, dx=MAP_SPACING_M,
                                               dy=MAP_SPACING_M),
                origin="lower", extent=extent, cmap="gray", alpha=0.6)
    lake = water.lake_id[::stride, ::stride] >= 0
    axis.imshow(np.ma.masked_where(~lake, lake), origin="lower", extent=extent,
                cmap=ListedColormap(["#1d5f99"]))
    for river in water.rivers:
        axis.plot(*np.transpose(river["points_xy_m"]), color="#1d5f99",
                  linewidth=max(0.6, np.median(river["width_m"]) / 8))
    axis.set(title=f"Seed {seed}", xlabel="x (m)", ylabel="y (m)", xlim=(0, MAP_SIZE_M),
             ylim=(0, MAP_SIZE_M))
    figure.savefig(output, dpi=150)


def generate_landscape(
    output: Path, *, seed: int = 101, causes: Causes = Causes(), spacing: float = 2.0,
) -> dict:
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("seed must be a nonnegative integer")
    if spacing not in (2.0, 4.0, 8.0):
        raise ValueError("Map spacing must be 2, 4 or 8 meters")
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    started = time.perf_counter()
    mesh, bedrock, area = evolve(seed, causes)
    ground, area = deposit(mesh, bedrock, area, causes)
    sediment = float((ground - bedrock) @ mesh.cell_area)
    origin = (causes.domain_size_m - MAP_SIZE_M) / 2
    water = add_water(
        chains(drainage(mesh, ground)[0], area, causes.stream_area_m2), mesh.points, area,
        crop(mesh, ground, causes, spacing), spacing, origin,
        causes.flood_runoff_m3_per_s_per_km2, causes.landslide_dam_height_m,
        causes.meander_widths, causes.channel_roughness, np.random.default_rng([seed, 1]),
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        np.savez_compressed(
            staging / "fields.npz", elevation_m=water.ground, water_elevation_m=water.level,
            water_depth_m=water.level - water.ground, lake_id=water.lake_id,
        )
        np.savez_compressed(
            staging / "domain.npz", points_xy_m=mesh.points, elevation_m=ground,
            bedrock_elevation_m=bedrock, drainage_area_m2=area,
        )
        (staging / "rivers.json").write_text(
            json.dumps(water.rivers, allow_nan=False) + "\n", encoding="utf-8",
        )
        (staging / "lakes.json").write_text(
            json.dumps(water.lakes, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        _preview(water, spacing, seed, staging / "preview.png")
        report = {
            "schema_version": 1, "bundle_type": "landscape",
            "validation_status": "experimental_model_not_calibrated",
            "seed": seed, "causes": asdict(causes),
            "coordinates": {
                "units": "m", "origin": [0.0, 0.0], "sample_location": "nodes",
                "spacing_m": spacing, "shape_yx": list(water.ground.shape),
                "map_origin_in_domain_m": origin,
            },
            "diagnostics": {
                "elevation_range_m": float(np.ptp(water.ground)),
                "domain_sediment_m3": sediment,
                "maximum_sediment_m": float(np.max(ground - bedrock)),
                "river_reaches": len(water.rivers),
                "lake_area_m2": water.lakes[0]["area_m2"] if water.lakes else 0.0,
                "meander_cutoffs": water.cutoffs,
                "rejected_dam_sites": water.rejected_dam_sites,
                "seconds": time.perf_counter() - started,
            },
            "limitations": [
                "River width and depth follow empirical flow relations; no flow is simulated.",
                "The landslide is placed by rule; its failure and lake infill are not modelled.",
                "Meanders are kinematic bank erosion between fixed junctions; junctions and "
                "valley floors do not move, and cutoffs leave no oxbow lakes.",
                "Valley fill is a graded-river approximation, not simulated sediment transport; "
                "its volume is not balanced against what was eroded.",
                "Time and erosion rates are not calibrated to a real place.",
                "Terrain detail finer than the mesh spacing is interpolated, not modelled.",
            ],
            "sha256": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(staging.iterdir())
            },
        }
        (staging / "manifest.json").write_text(json.dumps(report, indent=2) + "\n",
                                               encoding="utf-8")
        _publish(staging, output)
    return report


def _publish(staging: Path, output: Path, attempts: int = 10) -> None:
    # Windows virus scanners can briefly lock freshly written files.
    for attempt in range(attempts):
        try:
            staging.rename(output)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(1)
