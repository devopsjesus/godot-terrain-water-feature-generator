"""Lossless-coordinate Godot preview export with measured float32 height error."""

import hashlib
import json
import math
import tempfile
from pathlib import Path

import numpy as np
from scipy.ndimage import binary_dilation, maximum_filter

HORIZONTAL_SCALES = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0)
TILE_PIXELS = 256


def _lake_mesh(bed: np.ndarray, water: np.ndarray, lake: np.ndarray, spacing: float):
    wet = (lake >= 0) & (water > bed)
    # Extend each sheet one node under its banks, so the terrain draws the shoreline.
    reach = binary_dilation(wet, np.ones((3, 3))) & ~wet & (lake < 0)
    stage = np.where(wet, water, -np.inf)
    stage = np.where(reach, maximum_filter(stage, size=3), stage)
    owner = np.where(wet, lake, -1)
    owner = np.where(reach, maximum_filter(owner, size=3), owner)
    covered = wet | (reach & (bed >= stage))
    y, x = np.where(covered)
    vertices = np.column_stack((x * spacing, stage[covered], y * spacing)).astype("<f4")
    indices = np.full(bed.shape, -1, dtype=np.int32)
    indices[covered] = np.arange(len(vertices))
    triangles = []
    for corners in (
        ((slice(None, -1), slice(None, -1)), (slice(1, None), slice(1, None)),
         (slice(None, -1), slice(1, None))),
        ((slice(None, -1), slice(None, -1)), (slice(1, None), slice(None, -1)),
         (slice(1, None), slice(1, None))),
    ):
        ids = np.stack([indices[c] for c in corners], axis=-1)
        lakes = np.stack([owner[c] for c in corners], axis=-1)
        valid = np.all(ids >= 0, axis=-1) & np.all(lakes == lakes[..., :1], axis=-1)
        triangles.append(ids[valid])
    return vertices, np.concatenate(triangles).astype("<u4")


def export_godot(source: Path, output: Path) -> dict:
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    payload = (source / "manifest.json").read_bytes()
    manifest = json.loads(payload)
    if manifest.get("schema_version") != 1 or manifest.get("bundle_type") not in (
        "procedural_rivers", "model_channel_belt", "landscape",
    ):
        raise ValueError("Godot export requires a schema-1 river terrain bundle")
    experimental = manifest["bundle_type"] in ("model_channel_belt", "landscape")
    if experimental and manifest.get("validation_status") != "experimental_model_not_calibrated":
        raise ValueError("Model maps must retain their experimental validation status")
    for name in ("fields.npz", "rivers.json"):
        expected = manifest.get("sha256", {}).get(name)
        if expected is None or hashlib.sha256((source / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Source checksum mismatch: {name}")
    coordinates = manifest.get("coordinates", {})
    spacing = coordinates.get("spacing_m")
    if (
        coordinates.get("units") != "m" or coordinates.get("sample_location") != "nodes"
        or coordinates.get("origin") != [0.0, 0.0] or spacing not in HORIZONTAL_SCALES
    ):
        raise ValueError("Expected meter-based nodes at origin zero with power-of-two spacing")
    with np.load(source / "fields.npz", allow_pickle=False) as archive:
        names = ("elevation_m", "water_elevation_m", "water_depth_m", "lake_id")
        if not set(names) <= set(archive.files):
            raise ValueError("Missing procedural terrain/water fields")
        bed, water, depth, lake = (archive[name] for name in names)
    if (
        bed.ndim != 2 or min(bed.shape) < 2 or list(bed.shape) != coordinates.get("shape_yx")
        or bed.size > 16_000_000 or lake.dtype.kind not in "iu" or np.any(lake < -1)
        or any(a.shape != bed.shape or not np.isfinite(a).all() for a in (bed, water, depth, lake))
        or np.any(depth < 0) or not np.allclose(water - bed, depth, rtol=0, atol=1e-8)
    ):
        raise ValueError("Invalid terrain/water field shapes, values or depth consistency")
    padded_shape = tuple(math.ceil(n / TILE_PIXELS) * TILE_PIXELS for n in bed.shape)
    if math.prod(padded_shape) > 16_000_000:
        raise ValueError("Padded M Terrain map exceeds the 16-million-node limit")
    heights = bed.astype("<f4")
    height_error = float(np.max(np.abs(heights.astype(float) - bed)))
    if height_error > 0.001:
        raise ValueError("Float32 height error exceeds the 1 mm preview limit")
    heights = np.pad(
        heights, tuple((0, p - n) for p, n in zip(padded_shape, bed.shape, strict=True)),
        mode="edge",
    )
    reaches = json.loads((source / "rivers.json").read_text(encoding="utf-8"))
    if not isinstance(reaches, list) or not reaches:
        raise ValueError("Expected a nonempty river reach list")
    rivers = []
    for reach in reaches:
        xy = np.asarray(reach.get("points_xy_m", []), dtype=float)
        levels = np.asarray(reach.get("water_elevation_m", []), dtype=float)
        widths = np.asarray(reach.get("width_m", []), dtype=float)
        if (
            xy.ndim != 2 or xy.shape[1] != 2 or len(xy) < 2
            or levels.shape != (len(xy),) or widths.shape != (len(xy),)
            or not all(np.isfinite(a).all() for a in (xy, levels, widths))
            or np.any(widths <= 0) or np.any(np.diff(levels) > 1e-8)
            or np.any(xy < 0) or np.any(xy > (np.array(bed.shape[::-1]) - 1) * spacing)
        ):
            raise ValueError("Invalid river coordinates, widths or water-guide profile")
        rivers.append({
            "id": reach["id"], "downstream_reach": reach["downstream_reach"],
            "source_start_node": reach["source_start_node"],
            "source_end_node": reach["source_end_node"],
            "start_lake_id": reach["start_lake_id"], "end_lake_id": reach["end_lake_id"],
            "points_xyz_m": np.column_stack((xy[:, 0], levels, xy[:, 1])).tolist(),
            "full_width_m": widths.tolist(),
        })
    vertices, triangles = _lake_mesh(bed, water, lake, spacing)
    scale_index = HORIZONTAL_SCALES.index(spacing)
    max_scale_index = min(scale_index + 3, 7)
    quad_size = max(16, 0.25 * 2**max_scale_index)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        heights.tofile(staging / "terrain.f32")
        vertices.tofile(staging / "lake_vertices.f32")
        triangles.tofile(staging / "lake_indices.u32")
        (staging / "rivers.json").write_text(
            json.dumps(rivers, allow_nan=False) + "\n", encoding="utf-8",
        )
        report = {
            "schema_version": 1, "bundle_type": "godot_terrain_water_preview",
            "validation_status": (
                "experimental_model_not_calibrated" if experimental
                else "procedural_not_physically_validated"
            ),
            "source_manifest_sha256": hashlib.sha256(payload).hexdigest(),
            "coordinates": {
                "units": "m", "axes": ["x", "elevation", "z=source_y"],
                "origin_xyz_m": [0.0, 0.0, 0.0], "spacing_m": spacing,
                "shape_yx": list(padded_shape), "valid_shape_yx": list(bed.shape),
                "padding": "Repeat edge nodes outside valid domain; not generated terrain",
                "byte_order": "little", "terrain_dtype": "float32",
            },
            "m_terrain": {
                "tile_pixels": TILE_PIXELS, "min_h_scale": scale_index,
                "max_h_scale": max_scale_index, "quad_size_min": int(math.log2(quad_size)) - 3,
                "region_quad_count": int(TILE_PIXELS * spacing / quad_size),
                "terrain_quad_count_xy": [
                    int(n * spacing / quad_size) for n in padded_shape[::-1]
                ],
            },
            "diagnostics": {
                "maximum_float32_height_error_m": height_error, "river_count": len(rivers),
                "lake_vertex_count": len(vertices), "lake_index_count": int(triangles.size),
            },
            "limitations": [
                "Preview only; does not replace the game terrain, simulation or renderer.",
                "River widths are full widths; the Waterways adapter halves them.",
                "Lake sheets extend one source node under the banks so terrain draws the shore.",
                "Waterways flow/foam maps are not baked by this preview.",
                "Padded edge nodes are outside the valid source domain.",
            ],
            "sha256": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(staging.iterdir())
            },
        }
        (staging / "manifest.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        staging.rename(output)
    return report
