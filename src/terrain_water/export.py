"""Versioned, lossless result bundles independent of Godot and host OS."""

import hashlib
import json
import platform
import tempfile
from importlib.metadata import version
from pathlib import Path

import numpy as np

from terrain_water.simulation import Result


def export_result(result: Result, output: Path) -> None:
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists; choose a new directory: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        grid = result.grid
        arrays = {
            "initial_elevation_m": result.initial_elevation,
            "elevation_m": grid.at_node["topographic__elevation"],
            "bedrock_elevation_m": grid.at_node["bedrock__elevation"],
            "alluvium_depth_m": grid.at_node["soil__depth"],
            "drainage_area_m2": grid.at_node["drainage_area"],
            "steady_runoff_m3_per_year": grid.at_node["surface_water__discharge"],
            "lake_depth_m": grid.at_node["lake__water_depth"],
            "lake_water_elevation_m": grid.at_node["lake__water_elevation"],
            "receiver_node": grid.at_node["flow__receiver_node"],
            "lake_id": grid.at_node["lake__id"],
            "node_status": grid.status_at_node,
        }
        if "landform__wetland_candidate_weight" in grid.at_node:
            arrays["wetland_candidate_weight"] = grid.at_node["landform__wetland_candidate_weight"]
        arrays = {
            key: value.reshape(grid.shape).astype(
                "<i8" if np.issubdtype(value.dtype, np.integer) else "<f8"
            )
            for key, value in arrays.items()
        }
        nodes = np.arange(grid.number_of_nodes)
        receivers = grid.at_node["flow__receiver_node"]
        channel = (
            (grid.at_node["drainage_area"] >= result.scenario.channel_threshold_area_m2)
            & (receivers != nodes) & (grid.at_node["lake__id"] < 0)
            & (grid.status_at_node == grid.BC_NODE_IS_CORE)
        )
        edges = np.column_stack((nodes[channel], receivers[channel])).astype("<i8")
        arrays["channel_edges"] = edges
        np.savez_compressed(staging / "fields.npz", **arrays)
        (staging / "lakes.json").write_text(
            json.dumps(result.lakes, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        _preview(result, edges, staging / "preview.png")
        manifest = {
            "schema_version": 1,
            "model": (
                "SPACE catchment evolution + fixed-terrain level-pool lake replay"
                if result.scenario.evolution_steps else
                "Procedural terrain template + drainage routing + level-pool lake replay"
            ),
            "scenario": result.scenario.to_dict(),
            "diagnostics": result.diagnostics,
            "coordinates": {
                "units": "m", "origin": [0.0, 0.0], "shape_yx": list(grid.shape),
                "spacing_m": result.scenario.spacing_m,
                "sample_location": "nodes", "array_order": "C; row 0 is y=0",
                "node_id": "row * number_of_columns + column",
                "godot_mapping": "simulation (x, y, elevation) -> Godot (x, elevation, z=y)",
                "no_data": "none; lake_id=-1 means no lake; dry lake depth=0",
                "lake_elevation_dry_samples": "bed elevation; not a river water surface",
            },
            "fields": {
                name: {"shape": list(array.shape), "dtype": array.dtype.str}
                for name, array in arrays.items()
            },
            "environment": {
                "python": platform.python_version(), "platform": platform.platform(),
                "machine": platform.machine(),
                **{name: version(name) for name in ("landlab", "numpy", "scipy")},
            },
            "limitations": [
                "Inherited basin and regional structure are supplied initial geology.",
                "Long-term erosion uses steady runoff and depression-routed sediment transport.",
                "Water replay follows erosion on fixed terrain; river travel time is omitted.",
                "Rainfall equals runoff: no infiltration, evaporation, seepage, or groundwater.",
                "Lake storage uses a fixed spill footprint, vertically extrapolated above crest.",
                "Channel edges are drainage topology, not resolved banks or water-surface paths.",
                "No local channel hydraulics, migration, coastal processes, or Godot adapter yet.",
            ],
            "sha256": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(staging.iterdir())
            },
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        staging.rename(output)


def _preview(result: Result, edges: np.ndarray, output: Path) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import LineCollection
    from matplotlib.figure import Figure

    grid = result.grid
    x = grid.x_of_node.reshape(grid.shape)
    y = grid.y_of_node.reshape(grid.shape)
    bed = grid.at_node["topographic__elevation"].reshape(grid.shape)
    depth = grid.at_node["lake__water_depth"].reshape(grid.shape)
    figure = Figure(figsize=(13, 6), layout="constrained")
    FigureCanvasAgg(figure)
    terrain, changes = figure.subplots(1, 2)
    terrain.pcolormesh(x, y, bed, cmap="terrain", shading="nearest", rasterized=True)
    terrain.pcolormesh(
        x, y, np.ma.masked_where(depth <= 0, depth),
        cmap="Blues", shading="nearest", rasterized=True,
    )
    points = np.column_stack((grid.x_of_node, grid.y_of_node))
    terrain.add_collection(LineCollection(points[edges], colors="royalblue", linewidths=0.6))
    terrain.set_title("Terrain, lake storage, and drainage topology")
    delta = bed - result.initial_elevation.reshape(grid.shape)
    limit = max(float(np.max(np.abs(delta))), 1e-6)
    image = changes.pcolormesh(
        x, y, delta, cmap="RdBu", vmin=-limit, vmax=limit,
        shading="nearest", rasterized=True,
    )
    figure.colorbar(image, ax=changes, label="Bed elevation change (m)")
    changes.set_title(f"Evolution: {result.diagnostics['evolution_years']:g} years")
    for axis in (terrain, changes):
        axis.set(xlabel="x (m)", ylabel="y (m)", aspect="equal")
    figure.savefig(output, dpi=140)
