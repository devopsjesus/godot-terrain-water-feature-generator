"""Experimental migration, channel-belt reconstruction and optional one-way tributaries."""

import hashlib
import importlib
import json
import tempfile
import time
import warnings
from importlib.metadata import version
from pathlib import Path

import numpy as np
from scipy.ndimage import distance_transform_edt, label, map_coordinates

SIZE_M = 4000.0
WIDTH_M = 40.0
DEPTH_M = 1.2
YEAR = 365 * 86400


def _model():
    try:
        model = importlib.import_module("meanderpy")
    except ModuleNotFoundError as error:
        raise RuntimeError(
            f"Missing model dependency {error.name!r}; "
            "create the environment.yml environment and run python tools/build_landlab.py"
        ) from error
    if version("meanderpy") != "0.2.0":
        raise RuntimeError("Meander generation requires meanderpy 0.2.0")
    return model


def _evolve(
    model, seed: int, migration_years: float = 150,
) -> tuple[list[np.ndarray], np.ndarray, list[dict]]:
    state = np.random.get_state()
    try:
        np.random.seed(seed)
        channel = model.generate_initial_channel(WIDTH_M, DEPTH_M, 0, 10, 100, 30)
        channel.y = 2000 + 0.2 * channel.y
    finally:
        np.random.set_state(state)
    belt = model.ChannelBelt([channel], [], [0.0], [])
    steps = round(migration_years / 0.05) + 1
    with warnings.catch_warnings():
        warnings.filterwarnings("error", category=RuntimeWarning)
        warnings.filterwarnings("error", message="CFL condition violated.*", category=UserWarning)
        try:
            belt.migrate(
                nit=steps, saved_ts=50, deltas=10, pad=100, crdist=2 * WIDTH_M,
                depths=np.full(steps, DEPTH_M), Cfs=np.full(steps, 0.011),
                kl=12 / YEAR, kv=0, dt=0.05 * YEAR, dens=1000,
                autoaggradation=True, cfl_factor=0.5,
            )
        except (RuntimeWarning, UserWarning) as error:
            raise RuntimeError(f"Migration failed numerical acceptance: {error}") from error
    history = [np.column_stack((c.x, c.y, c.z)) for c in belt.channels]
    cutoffs = [
        {"time_years": age, "xyz": np.column_stack((x, y, z))}
        for cutoff, age in zip(belt.cutoffs, belt.cutoff_times, strict=True)
        for x, y, z in zip(cutoff.x, cutoff.y, cutoff.z, strict=True)
    ]
    if any(not np.isfinite(c).all() for c in history + [c["xyz"] for c in cutoffs]):
        raise RuntimeError("Nonfinite migration geometry")
    return history, np.asarray(belt.cl_times), cutoffs


def _clip_line(xyz: np.ndarray, origin: np.ndarray, size: float) -> list[np.ndarray]:
    """Clip each original segment without joining disconnected visits to the crop."""
    pieces: list[list[np.ndarray]] = []
    current: list[np.ndarray] = []
    for a, b in zip(xyz[:-1], xyz[1:], strict=True):
        direction = b - a
        low, high = 0.0, 1.0
        for axis in (0, 1):
            if abs(direction[axis]) < 1e-12:
                if not origin[axis] <= a[axis] <= origin[axis] + size:
                    high = -1
                    break
            else:
                bounds = (origin[axis] - a[axis]) / direction[axis], (
                    origin[axis] + size - a[axis]
                ) / direction[axis]
                low, high = max(low, min(bounds)), min(high, max(bounds))
        if low >= high:
            if len(current) > 1:
                pieces.append(current)
            current = []
            continue
        start, end = a + low * direction, a + high * direction
        if current and not np.allclose(current[-1], start, rtol=0, atol=1e-7):
            if len(current) > 1:
                pieces.append(current)
            current = []
        if not current:
            current.append(start)
        if not np.allclose(current[-1], end, rtol=0, atol=1e-10):
            current.append(end)
        if high < 1:
            if len(current) > 1:
                pieces.append(current)
            current = []
    if len(current) > 1:
        pieces.append(current)
    return [np.asarray(piece) for piece in pieces]


def _select_crop(xyz: np.ndarray, spacing: float) -> tuple[np.ndarray, np.ndarray]:
    # Keep 500 m from both initial active/fixed transitions (x=100 and x=6100).
    candidates = np.arange(600, 1600 + spacing / 2, spacing)
    for x in sorted(candidates, key=lambda value: abs(value - 1550)):
        origin = np.array([x, 0.0])
        pieces = _clip_line(xyz, origin, SIZE_M)
        if len(pieces) == 1 and np.allclose(
            pieces[0][[0, -1], 0], [x, x + SIZE_M], rtol=0, atol=1e-7,
        ):
            local = pieces[0] - np.r_[origin, 0]
            local[:, :2] = np.clip(local[:, :2], 0, SIZE_M)
            return origin, local
    raise RuntimeError("No buffered 4 km crop contains one continuous boundary-to-boundary river")


def _distance(xyz: np.ndarray, origin: np.ndarray, spacing: float, nodes: int) -> np.ndarray:
    from PIL import Image, ImageDraw

    image = Image.new("L", (nodes, nodes))
    pixels = np.rint((xyz[:, :2] - origin) / spacing).astype(int)
    ImageDraw.Draw(image).line([tuple(point) for point in pixels.tolist()], fill=1)
    mask = np.asarray(image) > 0
    if not mask.any():
        raise RuntimeError("A channel history frame does not intersect the terrain crop")
    return distance_transform_edt(~mask)


def _reconstruct(model, history, times, origin, spacing, initial_bed=None):
    nodes = round(SIZE_M / spacing) + 1
    bed = np.zeros((nodes, nodes)) if initial_bed is None else initial_bed.copy()
    previous = 0.0
    width = WIDTH_M / spacing
    for xyz, age in zip(history, times, strict=True):
        distance = _distance(xyz, origin, spacing, nodes)
        bed = np.minimum(bed, model.erosion_surface(DEPTH_M, width, distance, 0))
        sand = np.maximum(bed, model.point_bar_surface(distance, 0, DEPTH_M, width)) - bed
        sand[distance > width] = 0
        bed += sand
        bed += model.fluvial_levee(
            distance, bed, 0.2, width, 100 / spacing, 0.001, 0.01,
            (age - previous) * YEAR,
        )
        previous = age
        if not np.isfinite(bed).all():
            raise RuntimeError("Nonfinite reconstructed terrain")
    return bed, distance


def _water_fields(bed, distance, spacing, river):
    wet = (distance * spacing < WIDTH_M / 2) & (bed < 0)
    components, count = label(wet, np.ones((3, 3), dtype=int))
    if count != 1:
        raise RuntimeError(f"Expected one connected experimental river, found {count}")
    sample = np.linspace(0, 1, 21)
    points = np.concatenate([
        a[None, :] + sample[:, None] * (b - a)
        for a, b in zip(river[:-1, :2], river[1:, :2], strict=True)
    ])
    depth = np.where(wet, -bed, 0)
    sampled = map_coordinates(depth, points[:, ::-1].T / spacing, order=1, mode="nearest")
    if np.min(sampled) <= 0:
        raise RuntimeError("Dry gap along the exported model centerline")
    del components
    return {
        "elevation_m": bed, "water_depth_m": depth, "water_elevation_m": bed + depth,
        "lake_id": np.full(bed.shape, -1, dtype=np.int32),
    }


def _preview(arrays, history, origin, output):
    from matplotlib import colormaps
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import LightSource
    from matplotlib.figure import Figure

    figure = Figure(figsize=(13, 6), layout="constrained")
    FigureCanvasAgg(figure)
    terrain, evolution = figure.subplots(1, 2)
    bed = arrays["elevation_m"]
    stride = max(1, bed.shape[0] // 1000)
    terrain.imshow(
        LightSource(315, 40).shade(
            bed[::stride, ::stride], cmap=colormaps["terrain"],
            vert_exag=3, dx=SIZE_M / (bed.shape[0] - 1) * stride,
            dy=SIZE_M / (bed.shape[0] - 1) * stride,
        ), origin="lower", extent=[0, SIZE_M, 0, SIZE_M],
    )
    water = arrays["water_depth_m"][::stride, ::stride]
    terrain.imshow(np.ma.masked_where(water <= 0, water), origin="lower",
                   extent=[0, SIZE_M, 0, SIZE_M], cmap="Blues", vmin=0, vmax=DEPTH_M)
    for xyz in history[::5]:
        evolution.plot(*(xyz[:, :2] - origin).T, color="gray", alpha=0.25, linewidth=0.6)
    evolution.plot(*(history[-1][:, :2] - origin).T, color="royalblue", linewidth=1)
    terrain.set_title("History-reconstructed terrain; 3x shading exaggeration")
    evolution.set_title("Model migration history; no prescribed bends")
    for axis in (terrain, evolution):
        axis.set(xlim=(0, SIZE_M), ylim=(0, SIZE_M), aspect="equal",
                 xlabel="x (m)", ylabel="y (m)")
    figure.savefig(output, dpi=150)


def generate_meander(
    output: Path, *, seed: int = 101, spacing: float = 2.0,
    migration_years: float = 150, tributaries: bool = False,
) -> dict:
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**32:
        raise ValueError("seed must be an integer in [0, 2**32)")
    if spacing not in (2.0, 4.0, 8.0):
        raise ValueError("Experimental spacing must be 2, 4 or 8 meters")
    if (
        not np.isfinite(migration_years) or not 25 <= migration_years <= 150
        or not np.isclose(migration_years / 2.5, round(migration_years / 2.5))
    ):
        raise ValueError("migration_years must be 25..150 in 2.5-year increments")
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    started = time.perf_counter()
    model = _model()
    history, times, cutoffs = _evolve(model, seed, migration_years)
    origin, river = _select_crop(history[-1], spacing)
    regional, drainage, tributary_diagnostics = None, {}, {}
    if tributaries:
        from terrain_water.tributaries import carve_tributaries, evolve_tributaries

        regional, features, drainage, tributary_diagnostics = evolve_tributaries(
            river, seed, spacing, SIZE_M,
        )
    if tributaries:
        bed, distance = _reconstruct(model, history, times, origin, spacing, regional)
    else:
        bed, distance = _reconstruct(model, history, times, origin, spacing)
    if tributaries:
        from terrain_water.tributaries import network_water_fields

        branch_water, branch_mask = carve_tributaries(bed, features, spacing)
        main_mask = distance * spacing < WIDTH_M / 2
        water = np.where(main_mask, 0, np.where(branch_mask, branch_water, bed))
        arrays = network_water_fields(bed, water, features, spacing)
    else:
        arrays = _water_fields(bed, distance, spacing, river)
    interior = [
        c for c in cutoffs if np.all(
            (c["xyz"][:, :2] >= origin) & (c["xyz"][:, :2] <= origin + SIZE_M),
        )
    ]
    diagnostics = {
        "seed": seed, "migration_years": float(times[-1]), "history_frames": len(history),
        "river_count": len(features) if tributaries else 1,
        "lake_count": 0, "wet_network_components": 1,
        "regional_cutoff_count": len(cutoffs), "interior_cutoff_candidates": len(interior),
        "minimum_elevation_m": float(bed.min()), "maximum_elevation_m": float(bed.max()),
        "river_length_m": float(np.linalg.norm(np.diff(river[:, :2], axis=0), axis=1).sum()),
        "crop_origin_in_model_xy_m": origin.tolist(),
        "generation_seconds_before_serialization": time.perf_counter() - started,
        "mainstem_sinuosity": float(
            np.linalg.norm(np.diff(river[:, :2], axis=0), axis=1).sum()
            / np.linalg.norm(river[-1, :2] - river[0, :2])
        ),
        **tributary_diagnostics,
    }
    if not tributaries:
        features = [{
            "id": 0, "source_start_node": 0, "source_end_node": 1, "downstream_reach": -1,
            "start_lake_id": -1, "end_lake_id": -1, "points_xy_m": river[:, :2].tolist(),
            "water_elevation_m": np.zeros(len(river)).tolist(),
            "width_m": np.full(len(river), WIDTH_M).tolist(),
            "nominal_depth_m": np.full(len(river), DEPTH_M).tolist(),
        }]
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        np.savez_compressed(staging / "fields.npz", **arrays)
        if tributaries:
            np.savez_compressed(staging / "drainage.npz", **drainage)
        np.savez_compressed(
            staging / "history.npz", channel_times_years=times,
            cutoff_times_years=np.array([c["time_years"] for c in cutoffs]),
            **{f"channel_{i}": xyz for i, xyz in enumerate(history)},
            **{f"cutoff_{i}": c["xyz"] for i, c in enumerate(cutoffs)},
        )
        (staging / "rivers.json").write_text(json.dumps(features, allow_nan=False) + "\n")
        (staging / "lakes.json").write_text("[]\n")
        _preview(arrays, history, origin, staging / "preview.png")
        if tributaries:
            from terrain_water.tributaries import preview_network

            preview_network(arrays, features, staging / "network.png")
        report = {
            "schema_version": 1, "bundle_type": "model_channel_belt",
            "validation_status": "experimental_model_not_calibrated",
            "model": "meanderpy 0.2.0 Howard-Knutson migration and history-based reconstruction",
            "diagnostics": diagnostics,
            "coordinates": {
                "units": "m", "origin": [0.0, 0.0], "sample_location": "nodes",
                "spacing_m": spacing, "shape_yx": list(bed.shape),
                "no_data": "none; lake_id=-1; dry water_elevation_m=bed",
            },
            "parameters": {
                "initial_reach_length_m": 7100, "width_m": WIDTH_M, "depth_m": DEPTH_M,
                "initial_perturbation_m": 0.4, "centerline_spacing_m": 10,
                "timestep_years": 0.05, "steps": round(migration_years / 0.05) + 1,
                "migration_coefficient_m_per_year": 12, "tributaries": tributaries,
                "friction_factor": 0.011, "cutoff_distance_m": 80,
                "overbank_cap_m": 0.2, "overbank_diffusion_length_m": 100,
                "overbank_fine_coefficient": 0.001, "overbank_coarse_coefficient": 0.01,
            },
            "lake_decision": (
                "Interior cutoff candidates retained in history, but no lake wetness inferred "
                "without hydrological qualification."
                if interior else "No fully interior cutoff; no lake invented."
            ),
            "limitations": [
                "Experimental single reach, not a regional drainage-network generator.",
                "Flat initial floodplain and constant width/depth are model inputs.",
                "Migration is kinematic; no solved velocity, sediment budget or calibrated time.",
                "Upstream point-bar/overbank rules reconstructed one frame at a time.",
                "Rasterization keeps all clipped pieces; distance maps differ from upstream "
                "pixel flooring/longest-piece clipping. Node rounding error is at most "
                "sqrt(2)*spacing/2 per centerline vertex.",
                "Deposition uses actual saved intervals, with no deposition before time zero.",
                "Water is a zero-level visual guide only in the current channel; no discharge "
                "or off-channel lake/groundwater replay.",
                "Cutoff candidates are not confirmed lakes; fixed-end regions excluded.",
                "source_start_node/source_end_node are distinct synthetic endpoint identities, "
                "not regional raster node indices.",
                "Timestep/resolution convergence and Linux/macOS execution remain unverified.",
            ],
            "sha256": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(staging.iterdir())
            },
        }
        if tributaries:
            report["model"] += "; one-way Landlab stream-power tributary evolution"
            report["tributary_parameters"] = {
                "initial_relief_m": 0.1, "uplift_m_per_year": 0.0001,
                "steps": 300, "timestep_years": 2000, "bedrock_erodibility": 0.0005,
                "area_exponent": 0.45, "slope_exponent": 1, "diffusivity_m2_per_year": 0.02,
                "subgrid_width_m": "clip(10*(area/250000)^0.3,10,22)",
                "subgrid_depth_m": "clip(0.5*(area/250000)^0.2,0.5,1.0); 80 m mouth blend",
            }
            report["limitations"] = [
                line for line in report["limitations"]
                if not line.startswith(("Experimental single reach", "Flat initial", "Water is"))
            ] + [
                "One-way coupling: regional erosion drains to the frozen main river; "
                "tributary feedback on main-river migration or confluence hydraulics is absent.",
                "Seeded near-flat regional noise, uniform uplift and closed map edges are "
                "boundary/forcing assumptions, not prescribed tributary paths.",
                "Barnes depression filling is recorded separately from model erosion.",
                "Tributary paths follow D8 contributing area, with 16 m grid-scale "
                "corner filtering; subgrid cross-sections use parameterized widths/depths.",
                "Closed regional edge heights are repeated from their nearest interior nodes.",
                "Water stages are terrain-based visual guides, not solved discharge.",
            ]
        (staging / "manifest.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
        staging.rename(output)
    return report
