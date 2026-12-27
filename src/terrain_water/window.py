"""Cut a game-sized square around a water feature out of a generated landscape.

The landscape is computed on a coarse mesh. The square is resampled every half
metre and its channels are cut again at that detail. Ground texture finer than
the mesh is added noise, not modelled terrain.
"""

import json
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from scipy.interpolate import CloughTocher2DInterpolator, CubicSpline
from scipy.ndimage import binary_dilation, map_coordinates
from scipy.spatial import cKDTree

from terrain_water.godot_export import _lake_mesh
from terrain_water.water import SPILL_FLARE, SPILL_FLARE_WIDTHS, cut_channels

SPACING_M = 0.5
RIVER_STEP_M = 0.5
FLOODPLAIN_HEIGHT_M = 3.0  # where the game expects grass rather than bare earth
LAKE_LEVEL_M = 2.5  # leaves the shore at about the floodplain height
LAKE_DRIFT = 0.15  # lets the surface shimmer without looking like a current
MOUTH_M = 14.0  # how far an inflow's channel carries on into the lake
BANK_REACH_M = 40.0
LEVEE_M = 2.0
FEATURES = ("river", "junction", "lake")


@dataclass
class River:
    xy: np.ndarray
    stage: np.ndarray
    width: np.ndarray
    depth: np.ndarray
    downstream: int = -1
    into_lake: bool = False
    from_lake: bool = False


def _densify(reach: dict) -> River:
    xy = np.asarray(reach["points_xy_m"], dtype=float)
    keep = np.r_[True, np.linalg.norm(np.diff(xy, axis=0), axis=1) > 1e-6]
    xy = xy[keep]
    arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
    target = np.linspace(0, arc[-1], int(np.ceil(arc[-1] / RIVER_STEP_M)) + 1)
    values = [np.interp(target, arc, np.asarray(reach[name], dtype=float)[keep])
              for name in ("water_elevation_m", "width_m", "nominal_depth_m")]
    return River(
        CubicSpline(arc, xy, axis=0, bc_type="natural")(target), *values,
        reach.get("downstream_reach", -1), reach.get("end_lake_id", -1) >= 0,
        reach.get("start_lake_id", -1) >= 0,
    )


def _open_mouth(river: River) -> River:
    """Carry an inflow on into the lake, widening, so that no stub or sill is left between them."""
    back = min(len(river.xy), round(5 / RIVER_STEP_M) + 1)
    heading = river.xy[-1] - river.xy[-back]
    heading /= max(np.linalg.norm(heading), 1e-9)
    beyond = np.arange(1, round(MOUTH_M / RIVER_STEP_M) + 1) * RIVER_STEP_M
    arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(river.xy, axis=0), axis=1))]
    short_of_mouth = np.r_[arc[-1] - arc, np.zeros(len(beyond))]
    stage, width, depth = (
        np.r_[a, np.full(len(beyond), a[-1])] for a in (river.stage, river.width, river.depth)
    )
    flare = 1 + SPILL_FLARE * np.exp(-short_of_mouth / (SPILL_FLARE_WIDTHS * river.width[-1]))
    xy = np.concatenate((river.xy, river.xy[-1] + beyond[:, None] * heading))
    return replace(river, xy=xy, stage=stage, width=width * flare, depth=depth)


def _junctions(rivers: list[River]) -> list[tuple[np.ndarray, float]]:
    """Where channels meet, with the width of the smaller one."""
    result = []
    for index, river in enumerate(rivers):
        widths = [r.width[-1] for r in rivers if r.downstream == index and not r.into_lake]
        if len(widths) > 1:
            result.append((river.xy[0], float(min(widths))))
    return result


def choose_origin(
    rivers: list[River], ground: np.ndarray, spacing: float, lake: np.ndarray,
    size: float, feature: str = "river",
) -> np.ndarray:
    """The square showing the feature best, preferring gentle country to build on.

    `river` and `junction` squares stay clear of the lake.
    """
    extent = (ground.shape[0] - 1) * spacing
    xy = np.concatenate([r.xy for r in rivers])
    width = np.concatenate([r.width for r in rivers])
    slope = np.hypot(*np.gradient(ground, spacing))
    junctions = _junctions(rivers)
    mouths = np.array([r.xy[-1] for r in rivers if r.into_lake]).reshape(-1, 2)
    spillways = np.array([r.xy[0] for r in rivers if r.from_lake]).reshape(-1, 2)
    if feature == "river":
        centers = xy[::int(20 / RIVER_STEP_M)]
    elif feature == "junction":
        offsets = np.array([(x, y) for x in range(-80, 81, 40) for y in range(-80, 81, 40)])
        centers = [c for point, _ in junctions for c in point + offsets]
    else:
        rows, columns = np.nonzero(lake)
        every = round(20 / spacing)
        centers = [
            np.array([x, y]) * spacing
            for y in range(rows.min(), rows.max() + 1, every)
            for x in range(columns.min(), columns.max() + 1, every)
        ] if rows.size else []
    best, best_score = None, 0.0
    nodes = int(size / spacing) + 1
    for center in centers:
        origin = np.round(np.clip(center - size / 2, 0, extent - size) / spacing) * spacing
        column, row = (origin / spacing).astype(int)
        square = (slice(row, row + nodes), slice(column, column + nodes))
        relief = np.subtract(*np.percentile(ground[square], (98, 2)))
        # Room to build and walk, and hills that do not wall the map in.
        score = 0.2 + np.mean(slope[square] < 0.08)
        score *= min(1.0, (35.0 / max(relief, 1.0)) ** 2)
        if feature == "lake":
            if not 0.12 <= lake[square].mean() <= 0.45:
                continue
            inlets = np.sum(np.all((mouths >= origin) & (mouths <= origin + size), axis=1))
            dam = np.any(np.all((spillways >= origin) & (spillways <= origin + size), axis=1))
            # As much of the whole lake as fits, with the rivers that feed it and its dam.
            score *= lake[square].sum() / lake.sum() * (inlets > 0) * (1 + inlets) * (1 + 2 * dam)
        else:
            if lake[square].any():
                continue
            score *= width[np.all((xy >= origin) & (xy <= origin + size), axis=1)].sum()
        if feature == "junction":
            inner = [w for point, w in junctions
                     if np.all((point >= origin + size / 5) & (point <= origin + 4 * size / 5))]
            score *= max(inner, default=0.0) ** 2
        if score > best_score:
            best, best_score = origin, float(score)
    if best is None:
        raise RuntimeError(f"No square of this size shows a {feature}")
    return best


def _noise(rng: np.random.Generator, side: int, patch_m: float) -> np.ndarray:
    cells = int(np.ceil(side * SPACING_M / patch_m)) + 3
    lattice = rng.standard_normal((cells, cells))
    at = np.arange(side) * SPACING_M / patch_m + 1
    return map_coordinates(lattice, np.meshgrid(at, at, indexing="ij"), order=3, mode="nearest")


def fine_ground(
    base: np.ndarray, rivers: list[River], roughness: float, rng: np.random.Generator,
    lake: np.ndarray, stage: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Roughen the half-metre ground, cut its channels and fill the lake.

    `lake` marks where the lake may reach. Returns the ground, the water level
    (the ground where dry) and each node's distance beyond the nearest bank.
    """
    side = len(base)
    steps = np.arange(side) * SPACING_M
    points = np.column_stack([a.ravel() for a in np.meshgrid(steps, steps)])
    beyond = np.full(base.size, np.inf)
    bank_stage = np.zeros(base.size)
    for river in rivers:
        distance, nearest = cKDTree(river.xy).query(points)
        outside = distance - river.width[nearest] / 2
        closer = outside < beyond
        beyond[closer], bank_stage[closer] = outside[closer], river.stage[nearest[closer]]
    beyond, bank_stage = beyond.reshape(base.shape), bank_stage.reshape(base.shape)
    if roughness:
        slope = np.hypot(*np.gradient(base, SPACING_M))
        height = np.minimum(0.08 + 1.5 * slope, 0.6) * np.clip(beyond / 10, 0, 1)
        texture = sum(
            _noise(rng, side, patch) * share for patch, share in ((24, 0.6), (9, 0.3), (3, 0.1))
        )
        base = base + roughness * height * texture
    ground, water = base, np.full(base.shape, -np.inf)
    # One channel at a time, so a stream cannot shape the bed of the river it joins.
    for river in rivers:
        cut, level = cut_channels(
            river.xy, river.stage, river.width, river.depth, base, SPACING_M, BANK_REACH_M,
        )
        ground, water = np.minimum(ground, cut), np.maximum(water, level)
    # A low bank keeps the water sheet from ending in mid air over a hollow.
    levee = (beyond >= 0) & (beyond < LEVEE_M) & ~lake
    ground = np.where(levee, np.maximum(ground, bank_stage + 0.05), ground)
    water = np.where(lake & (ground < stage), np.maximum(water, stage), water)
    return ground, np.where(water > ground, water, ground), beyond


def water_mesh(
    ground: np.ndarray, level: np.ndarray, rivers: list[River],
    lake: np.ndarray, outlet: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray]:
    """A one-metre water sheet: vertices as x, level, z, flow x, flow z, and triangles.

    Water on `lake` drifts slowly toward `outlet`; the rest follows its river.
    """
    bed, surface = ground[::2, ::2], level[::2, ::2]
    vertices, triangles = _lake_mesh(bed, surface, np.where(surface > bed, 0, -1), 2 * SPACING_M)
    at = vertices[:, [0, 2]]
    xy = np.concatenate([r.xy for r in rivers])
    flow = np.concatenate([np.gradient(r.xy, axis=0) for r in rivers])
    flow /= np.maximum(np.linalg.norm(flow, axis=1, keepdims=True), 1e-9)
    flow = flow[cKDTree(xy).query(at)[1]]
    column, row = np.round(at / SPACING_M).astype(int).T
    still = lake[row, column]
    if outlet is not None and still.any():
        toward = outlet - at[still]
        flow[still] = LAKE_DRIFT * toward / np.maximum(
            np.linalg.norm(toward, axis=1, keepdims=True), 1e-9)
    vertices = np.column_stack((vertices, flow)).astype("<f4")
    # Godot draws clockwise faces seen from above.
    return vertices, triangles[:, ::-1].astype("<u4")


def export_window(
    source: Path, output: Path, *, size: int = 320, roughness: float = 1.0,
    feature: str = "river",
) -> dict:
    """Write heights, water and a manifest for a `size` metre square of `source`."""
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    if size <= 0 or size % 32:
        raise ValueError("size must be a positive multiple of 32 m")
    if feature not in FEATURES:
        raise ValueError(f"feature must be one of {', '.join(FEATURES)}")
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("bundle_type") != "landscape":
        raise ValueError("Source must be a landscape bundle")
    spacing = manifest["coordinates"]["spacing_m"]
    offset = np.asarray(manifest["coordinates"]["map_origin_in_domain_m"])
    with np.load(source / "fields.npz", allow_pickle=False) as fields:
        coarse, lake = fields["elevation_m"], fields["lake_id"] >= 0
    with np.load(source / "domain.npz", allow_pickle=False) as domain:
        points, elevation = domain["points_xy_m"] - offset, domain["elevation_m"]
    rivers = [_densify(r)
              for r in json.loads((source / "rivers.json").read_text(encoding="utf-8"))]
    lakes = json.loads((source / "lakes.json").read_text(encoding="utf-8"))
    origin = choose_origin(rivers, coarse, spacing, lake, size, feature)

    steps = np.arange(int(size / SPACING_M) + 1) * SPACING_M
    near = np.all((points >= origin - 100) & (points <= origin + size + 100), axis=1)
    surface = CloughTocher2DInterpolator(points[near], elevation[near])
    base = surface(*np.meshgrid(origin[0] + steps, origin[1] + steps))
    column, row = np.round(origin / spacing).astype(int)
    nodes = int(size / spacing) + 1
    square = (slice(row, row + nodes), slice(column, column + nodes))
    along = np.arange(nodes) * spacing
    raised = coarse[square] - surface(*np.meshgrid(origin[0] + along, origin[1] + along))
    # The map's heights start from its own lowest point; most of its nodes are uncut.
    datum = np.median(raised)
    # What stands above the mesh is the landslide that dams the lake.
    fine = np.meshgrid(steps / spacing, steps / spacing, indexing="ij")
    base += datum + map_coordinates(np.maximum(raised - datum, 0), fine, order=1)
    wet_nodes = lake[square]
    reach = (binary_dilation(wet_nodes, iterations=4) if wet_nodes.any() else wet_nodes)
    reach = map_coordinates(reach.astype(np.uint8), fine, order=0) > 0
    stage = lakes[0]["stage_m"] if wet_nodes.any() else -np.inf

    local = []
    for river in rivers:
        if river.into_lake:
            river = _open_mouth(river)
        xy = river.xy - origin
        keep = np.all((xy > -BANK_REACH_M) & (xy < size + BANK_REACH_M), axis=1)
        if keep.sum() > 1:
            local.append(replace(
                river, xy=xy[keep], stage=river.stage[keep], width=river.width[keep],
                depth=river.depth[keep],
            ))
    ground, level, beyond = fine_ground(
        base, local, roughness, np.random.default_rng([manifest["seed"], 3]), reach, stage,
    )

    if wet_nodes.any():
        # The slide dams the river far above the ground below it. The game draws low ground as
        # bare earth, so lift the whole square until the low ground is grassed, whatever level
        # that gives the lake.
        dry = ground[~(reach & (ground < stage)) & (beyond > 3)]
        shift = max(LAKE_LEVEL_M - stage, FLOODPLAIN_HEIGHT_M - float(np.percentile(dry, 10)))
    else:
        # Set by the low end of the floodplain, so that falling ground does not read as mud.
        banks = ground[(beyond > 3) & (beyond < 15)]
        shift = FLOODPLAIN_HEIGHT_M - float(np.percentile(banks, 10))
    in_lake = reach & (ground < stage)
    ground, level = ground + shift, level + shift
    outlet = np.asarray(lakes[0]["dam_xy_m"]) - origin if wet_nodes.any() else None
    vertices, triangles = water_mesh(ground, level, local, in_lake, outlet)

    output.mkdir(parents=True)
    ground.astype("<f4").tofile(output / "heights.f32")
    vertices.tofile(output / "water_vertices.f32")
    triangles.tofile(output / "water_indices.u32")
    xy = np.concatenate([r.xy for r in local])
    width = np.concatenate([r.width for r in local])
    report = {
        "schema_version": 1, "bundle_type": "game_window", "size_m": size, "feature": feature,
        "height_spacing_m": SPACING_M, "seed": manifest["seed"],
        "origin_in_map_m": origin.tolist(), "roughness": roughness,
        "diagnostics": {
            "height_range_m": [float(ground.min()), float(ground.max())],
            "water_fraction": float((level > ground).mean()),
            "lake_fraction": float(in_lake.mean()),
            "junctions": sum(bool(np.all((p >= origin) & (p <= origin + size)))
                             for p, _ in _junctions(rivers)),
            "maximum_water_depth_m": float((level - ground).max()),
            "largest_river_width_m": float(width[np.all((xy >= 0) & (xy <= size), axis=1)].max()),
        },
    }
    (output / "window.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
