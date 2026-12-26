"""Cut a game-sized square around a river out of a generated landscape.

The landscape is computed on a coarse mesh. The square is resampled every half
metre and its channels are cut again at that detail. Ground texture finer than
the mesh is added noise, not modelled terrain.
"""

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.interpolate import CloughTocher2DInterpolator, CubicSpline
from scipy.ndimage import map_coordinates
from scipy.spatial import cKDTree

from terrain_water.godot_export import _lake_mesh
from terrain_water.water import cut_channels

SPACING_M = 0.5
RIVER_STEP_M = 0.5
FLOODPLAIN_HEIGHT_M = 3.0  # where the game expects grass rather than bare earth
DAM_CLEARANCE_M = 400.0  # the slide body is not in the mesh, so stay away from it
BANK_REACH_M = 40.0
LEVEE_M = 2.0


@dataclass
class River:
    xy: np.ndarray
    stage: np.ndarray
    width: np.ndarray
    depth: np.ndarray


def _densify(reach: dict) -> River:
    xy = np.asarray(reach["points_xy_m"], dtype=float)
    keep = np.r_[True, np.linalg.norm(np.diff(xy, axis=0), axis=1) > 1e-6]
    xy = xy[keep]
    arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
    target = np.linspace(0, arc[-1], int(np.ceil(arc[-1] / RIVER_STEP_M)) + 1)
    values = [np.interp(target, arc, np.asarray(reach[name], dtype=float)[keep])
              for name in ("water_elevation_m", "width_m", "nominal_depth_m")]
    return River(CubicSpline(arc, xy, axis=0, bc_type="natural")(target), *values)


def choose_origin(
    rivers: list[River], ground: np.ndarray, spacing: float, lake: np.ndarray,
    dam: np.ndarray | None, size: float,
) -> np.ndarray:
    """The square with the most river in gentle country, clear of lake and dam."""
    extent = (ground.shape[0] - 1) * spacing
    xy = np.concatenate([r.xy for r in rivers])
    width = np.concatenate([r.width for r in rivers])
    slope = np.hypot(*np.gradient(ground, spacing))
    best, best_score = None, 0.0
    nodes = int(size / spacing) + 1
    for center in xy[::int(20 / RIVER_STEP_M)]:
        origin = np.round(np.clip(center - size / 2, 0, extent - size) / spacing) * spacing
        if dam is not None and np.linalg.norm(origin + size / 2 - dam) < DAM_CLEARANCE_M + size / 2:
            continue
        column, row = (origin / spacing).astype(int)
        square = (slice(row, row + nodes), slice(column, column + nodes))
        if lake[square].any():
            continue
        inside = np.all((xy >= origin) & (xy <= origin + size), axis=1)
        relief = np.subtract(*np.percentile(ground[square], (98, 2)))
        # Room to build and walk, and hills that do not wall the map in.
        score = width[inside].sum() * (0.2 + np.mean(slope[square] < 0.08))
        score *= min(1.0, (35.0 / max(relief, 1.0)) ** 2)
        if score > best_score:
            best, best_score = origin, float(score)
    if best is None:
        raise RuntimeError("No river square clear of the lake and dam")
    return best


def _noise(rng: np.random.Generator, side: int, patch_m: float) -> np.ndarray:
    cells = int(np.ceil(side * SPACING_M / patch_m)) + 3
    lattice = rng.standard_normal((cells, cells))
    at = np.arange(side) * SPACING_M / patch_m + 1
    return map_coordinates(lattice, np.meshgrid(at, at, indexing="ij"), order=3, mode="nearest")


def fine_ground(
    base: np.ndarray, rivers: list[River], roughness: float, rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray]:
    """Roughen the half-metre ground and cut its channels; return ground and water."""
    xy = np.concatenate([r.xy for r in rivers])
    stage, width, depth = (
        np.concatenate([getattr(r, name) for r in rivers]) for name in ("stage", "width", "depth")
    )
    side = len(base)
    steps = np.arange(side) * SPACING_M
    x, y = np.meshgrid(steps, steps)
    distance, nearest = cKDTree(xy).query(np.column_stack((x.ravel(), y.ravel())))
    distance, nearest = distance.reshape(base.shape), nearest.reshape(base.shape)
    beyond_bank = distance - width[nearest] / 2
    if roughness:
        slope = np.hypot(*np.gradient(base, SPACING_M))
        height = np.minimum(0.08 + 1.5 * slope, 0.6) * np.clip(beyond_bank / 10, 0, 1)
        texture = sum(
            _noise(rng, side, patch) * share for patch, share in ((24, 0.6), (9, 0.3), (3, 0.1))
        )
        base = base + roughness * height * texture
    ground, water = cut_channels(xy, stage, width, depth, base, SPACING_M, BANK_REACH_M)
    # A low bank keeps the water sheet from ending in mid air over a hollow.
    levee = (beyond_bank >= 0) & (beyond_bank < LEVEE_M)
    ground = np.where(levee, np.maximum(ground, stage[nearest] + 0.05), ground)
    return ground, np.where(water > ground, water, ground)


def water_mesh(
    ground: np.ndarray, level: np.ndarray, rivers: list[River],
) -> tuple[np.ndarray, np.ndarray]:
    """A one-metre water sheet: vertices as x, level, z, flow x, flow z, and triangles."""
    bed, surface = ground[::2, ::2], level[::2, ::2]
    vertices, triangles = _lake_mesh(bed, surface, np.where(surface > bed, 0, -1), 2 * SPACING_M)
    xy = np.concatenate([r.xy for r in rivers])
    flow = np.concatenate([np.gradient(r.xy, axis=0) for r in rivers])
    flow /= np.maximum(np.linalg.norm(flow, axis=1, keepdims=True), 1e-9)
    nearest = cKDTree(xy).query(vertices[:, [0, 2]])[1]
    vertices = np.column_stack((vertices, flow[nearest])).astype("<f4")
    # Godot draws clockwise faces seen from above.
    return vertices, triangles[:, ::-1].astype("<u4")


def export_window(
    source: Path, output: Path, *, size: int = 320, roughness: float = 1.0,
) -> dict:
    """Write heights, water and a manifest for a `size` metre square of `source`."""
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    if size <= 0 or size % 32:
        raise ValueError("size must be a positive multiple of 32 m")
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
    dam = np.asarray(lakes[0]["dam_xy_m"]) if lakes else None
    origin = choose_origin(rivers, coarse, spacing, lake, dam, size)

    steps = np.arange(int(size / SPACING_M) + 1) * SPACING_M
    near = np.all((points >= origin - 100) & (points <= origin + size + 100), axis=1)
    surface = CloughTocher2DInterpolator(points[near], elevation[near])
    base = surface(*np.meshgrid(origin[0] + steps, origin[1] + steps))
    # The map's heights start from its own lowest point; most of its nodes are uncut.
    column, row = np.round(origin / spacing).astype(int)
    stride, nodes = round(spacing / SPACING_M), int(size / spacing) + 1
    base += np.median(coarse[row:row + nodes, column:column + nodes]
                      - base[::stride, ::stride][:nodes, :nodes])

    local = []
    for river in rivers:
        xy = river.xy - origin
        keep = np.all((xy > -BANK_REACH_M) & (xy < size + BANK_REACH_M), axis=1)
        if keep.sum() > 1:
            local.append(River(xy[keep], river.stage[keep], river.width[keep], river.depth[keep]))
    ground, level = fine_ground(
        base, local, roughness, np.random.default_rng([manifest["seed"], 3]),
    )

    xy = np.concatenate([r.xy for r in local])
    width = np.concatenate([r.width for r in local])
    x, y = np.meshgrid(steps, steps)
    distance, nearest = cKDTree(xy).query(np.column_stack((x.ravel(), y.ravel())))
    beside = distance - width[nearest] / 2
    banks = ground.ravel()[(beside > 3) & (beside < 15)]
    shift = FLOODPLAIN_HEIGHT_M - float(np.median(banks))
    ground, level = ground + shift, level + shift
    vertices, triangles = water_mesh(ground, level, local)

    output.mkdir(parents=True)
    ground.astype("<f4").tofile(output / "heights.f32")
    vertices.tofile(output / "water_vertices.f32")
    triangles.tofile(output / "water_indices.u32")
    wet = level > ground
    report = {
        "schema_version": 1, "bundle_type": "game_window", "size_m": size,
        "height_spacing_m": SPACING_M, "seed": manifest["seed"],
        "origin_in_map_m": origin.tolist(), "roughness": roughness,
        "diagnostics": {
            "height_range_m": [float(ground.min()), float(ground.max())],
            "water_fraction": float(wet.mean()),
            "maximum_water_depth_m": float((level - ground).max()),
            "largest_river_width_m": float(width[np.all((xy >= 0) & (xy <= size), axis=1)].max()),
        },
    }
    (output / "window.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
