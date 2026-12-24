"""Conservative one-way reach extraction; never modifies the regional bundle."""

import hashlib
import json
import math
import platform
import tempfile
from dataclasses import MISSING, asdict, dataclass, fields
from importlib.metadata import version
from pathlib import Path

import numpy as np

from terrain_water.hydraulics import evolve_checked, rectangular_domain


@dataclass(frozen=True)
class Reach:
    bounds_m: tuple[float, float, float, float]
    inlet_side: str
    inflow_m3_s: float
    outlet_stage_m: float
    initial_stage_m: float
    spacing_m: float = 2.0
    inlet_buffer_m: float = 4.0
    duration_s: float = 60.0
    check_interval_s: float = 0.5
    manning_n: float = 0.035
    sediment_diameter_m: float = 0.0
    inflow_solid_fraction: float = 0.0
    max_bed_change_m: float = 0.05

    def __post_init__(self) -> None:
        if not isinstance(self.bounds_m, (tuple, list)) or len(self.bounds_m) != 4:
            raise ValueError("bounds_m must contain [xmin, ymin, xmax, ymax]")
        for value in self.bounds_m:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("bounds_m must contain finite coordinates")
        object.__setattr__(self, "bounds_m", tuple(self.bounds_m))
        xmin, ymin, xmax, ymax = self.bounds_m
        if not (xmax > xmin and ymax > ymin):
            raise ValueError("bounds_m must have positive width and height")
        if self.inlet_side not in ("left", "right", "top", "bottom"):
            raise ValueError("inlet_side must be left, right, top, or bottom")
        for field in fields(self):
            if field.name in ("bounds_m", "inlet_side"):
                continue
            value = getattr(self, field.name)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{field.name} must be a finite number")
            if field.name not in ("outlet_stage_m", "initial_stage_m") and value < 0:
                raise ValueError(f"{field.name} must be nonnegative")
        for name in (
            "spacing_m", "inlet_buffer_m", "duration_s",
            "check_interval_s", "max_bed_change_m",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        axial_length = (
            xmax - xmin if self.inlet_side in ("left", "right") else ymax - ymin
        )
        buffer_cells = self.inlet_buffer_m / self.spacing_m
        if (
            buffer_cells < 1
            or not math.isclose(buffer_cells, round(buffer_cells), rel_tol=0, abs_tol=1e-9)
            or self.inlet_buffer_m > axial_length / 2
        ):
            raise ValueError("Inlet buffer must span whole cells and at most half the reach length")
        if not 0 <= self.inflow_solid_fraction < 0.1:
            raise ValueError("inflow_solid_fraction must be in [0, 0.1) for dilute transport")
        if self.inflow_solid_fraction and not self.sediment_diameter_m:
            raise ValueError("Sediment inflow requires a positive sediment_diameter_m")
        for length in (xmax - xmin, ymax - ymin):
            cells = length / self.spacing_m
            if cells < 4 or not math.isclose(cells, round(cells), abs_tol=1e-9, rel_tol=0):
                raise ValueError("Reach dimensions need at least four whole cells per axis")

    @classmethod
    def load(cls, path: Path) -> "Reach":
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Reach configuration must be a JSON object")
        known = {field.name for field in fields(cls)}
        missing = {field.name for field in fields(cls) if field.default is MISSING} - data.keys()
        if set(data) - known or missing:
            raise ValueError(
                f"Invalid reach fields; unknown={sorted(set(data) - known)}, "
                f"missing={sorted(missing)}"
            )
        return cls(**data)


def _sample_conservatively(values: np.ndarray, xy: np.ndarray, dx: float,
                           *, nonnegative: bool = False) -> np.ndarray:
    col, row = np.floor(xy.T / dx + 0.5).astype(int)
    center = values[row, col]

    def minmod(a, b):
        return np.where(a * b > 0, np.sign(a) * np.minimum(np.abs(a), np.abs(b)), 0.0)

    sx = minmod(center - values[row, col - 1], values[row, col + 1] - center) / dx
    sy = minmod(center - values[row - 1, col], values[row + 1, col] - center) / dx
    if nonnegative:
        excursion = dx / 2 * (np.abs(sx) + np.abs(sy))
        factor = np.ones_like(center)
        np.divide(center, excursion, out=factor, where=excursion > center)
        sx, sy = sx * factor, sy * factor
    return center + sx * (xy[:, 0] - col * dx) + sy * (xy[:, 1] - row * dx)


def refine(source: Path, reach: Reach, output: Path) -> dict:
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    manifest_path = source / "manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("coordinates"), dict):
        raise ValueError("Regional manifest must contain grid coordinates")
    if (
        manifest.get("schema_version") != 1
        or manifest["coordinates"].get("sample_location") != "nodes"
    ):
        raise ValueError("Refinement requires a version-1 regional node-grid bundle")
    expected = manifest.get("sha256", {}).get("fields.npz")
    if expected is None or (
        hashlib.sha256((source / "fields.npz").read_bytes()).hexdigest() != expected
    ):
        raise ValueError("Regional fields.npz checksum mismatch or missing checksum")
    try:
        dx = float(manifest["coordinates"]["spacing_m"])
        shape = tuple(manifest["coordinates"]["shape_yx"])
        origin = manifest["coordinates"]["origin"]
        porosity = float(manifest["scenario"]["sediment_porosity"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid regional metadata: {error}") from error
    if (
        not math.isfinite(dx) or dx <= 0 or len(shape) != 2
        or any(type(n) is not int or n < 3 for n in shape)
        or origin != [0.0, 0.0] or not 0 <= porosity < 1
    ):
        raise ValueError("Invalid regional grid or sediment porosity")
    xmin, ymin, xmax, ymax = reach.bounds_m
    if not (
        dx / 2 <= xmin < xmax <= (shape[1] - 1.5) * dx
        and dx / 2 <= ymin < ymax <= (shape[0] - 1.5) * dx
    ):
        raise ValueError("Reach must lie inside the regional core-cell control volumes")
    for bound in reach.bounds_m:
        if not math.isclose(
            bound / dx - 0.5, round(bound / dx - 0.5), abs_tol=1e-9, rel_tol=0,
        ):
            raise ValueError("Reach bounds must align with control-volume faces: (i+0.5)*dx")
    ratio = dx / reach.spacing_m
    if ratio < 1 or not math.isclose(ratio, round(ratio), abs_tol=1e-9, rel_tol=0):
        raise ValueError("Refined spacing must divide the regional spacing exactly")
    with np.load(source / "fields.npz", allow_pickle=False) as archive:
        required = ("bedrock_elevation_m", "alluvium_depth_m", "elevation_m")
        if not set(required).issubset(archive.files):
            raise ValueError("Regional bundle lacks bedrock/alluvium/elevation fields")
        bedrock, soil, bed = (archive[name].copy() for name in required)
    if any(
        array.shape != shape or array.dtype.kind not in "fi" or not np.isfinite(array).all()
        for array in (bedrock, soil, bed)
    ):
        raise ValueError("Regional fields have invalid shapes or nonfinite values")
    if np.any(soil < 0) or not np.allclose(bed, bedrock + soil, rtol=0, atol=1e-8):
        raise ValueError("Regional bedrock and alluvium are inconsistent")
    nx, ny = round((xmax - xmin) / reach.spacing_m), round((ymax - ymin) / reach.spacing_m)
    domain = rectangular_domain(nx, ny, xmax - xmin, ymax - ymin, (xmin, ymin))
    # Import after the factory so upstream serial-MPI notices remain on stderr.
    from anuga import Inlet_operator, Reflective_boundary, Transmissive_momentum_set_stage_boundary

    xy = domain.centroid_coordinates
    base = _sample_conservatively(bedrock, xy, dx)
    alluvium = _sample_conservatively(soil, xy, dx, nonnegative=True)
    initial_bed = base + alluvium
    domain.set_quantity("elevation", initial_bed, location="centroids")
    domain.set_quantity("stage", np.maximum(initial_bed, reach.initial_stage_m),
                        location="centroids")
    domain.set_quantity("friction", reach.manning_n)
    wall = Reflective_boundary(domain)
    opposite = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
    boundaries = dict.fromkeys(domain.get_boundary_tags(), wall)
    boundaries[opposite[reach.inlet_side]] = Transmissive_momentum_set_stage_boundary(
        domain, reach.outlet_stage_m,
    )
    domain.set_boundary(boundaries)
    if reach.sediment_diameter_m:
        domain.initialize_sediment_operator(porosity=porosity, morphological_factor=1)
        domain.add_sediment_fraction("sediment", diameter=reach.sediment_diameter_m,
                                     rho_s=2650, tau_c_star=0.047)
        domain.set_bed_material("noncohesive", entrainment="smith_mclean")
        domain.set_deposition(adaptation="none")
        domain.set_erodible_base(elevation=base)
    buffer_width = reach.inlet_buffer_m
    inlet_mask = {
        "left": xy[:, 0] < xmin + buffer_width,
        "right": xy[:, 0] > xmax - buffer_width,
        "bottom": xy[:, 1] < ymin + buffer_width,
        "top": xy[:, 1] > ymax - buffer_width,
    }[reach.inlet_side]
    from anuga import Region

    inlet = Inlet_operator(
        domain, Region(domain, indices=np.flatnonzero(inlet_mask)), Q=reach.inflow_m3_s,
        tracer_concentrations=(
            {"sediment": reach.inflow_solid_fraction} if reach.sediment_diameter_m else None
        ),
    )
    rows = np.arange(shape[0]) * dx
    cols = np.arange(shape[1]) * dx
    selected = (rows[:, None] > ymin) & (rows[:, None] < ymax)
    selected = selected & (cols[None, :] > xmin) & (cols[None, :] < xmax)
    transfer = {}
    for name, coarse, fine in (("bedrock", bedrock, base), ("alluvium", soil, alluvium)):
        before, after = float(coarse[selected].sum() * dx**2), float(fine @ domain.areas)
        if not math.isclose(before, after, rel_tol=1e-10, abs_tol=1e-8):
            raise RuntimeError(f"Nonconservative {name} transfer: {before:g} vs {after:g} m3")
        transfer[f"{name}_transfer_residual_m3"] = after - before

    diagnostics = evolve_checked(
        domain, reach.duration_s, reach.check_interval_s, erodible_base_m=base,
        max_bed_change_m=reach.max_bed_change_m,
        solid_source_m3=lambda: (
            sum(inlet.tracers.total_in.values()) - sum(inlet.tracers.total_out.values())
        ),
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        arrays = {
            "centroid_xy_m": xy, "area_m2": domain.areas,
            "initial_elevation_m": initial_bed, "bedrock_elevation_m": base,
            "elevation_m": domain.quantities["elevation"].centroid_values,
            "water_elevation_m": domain.quantities["stage"].centroid_values,
            "xmomentum_m2_s": domain.quantities["xmomentum"].centroid_values,
            "ymomentum_m2_s": domain.quantities["ymomentum"].centroid_values,
            "suspended_solid_m3_per_m2": (
                domain.tracer_conserved_values[0] if reach.sediment_diameter_m
                else np.zeros(len(xy))
            ),
        }
        np.savez_compressed(
            staging / "fields.npz", **{k: v.astype("<f8") for k, v in arrays.items()},
            nodes_xy_m=domain.get_nodes().astype("<f8"),
            triangles=domain.get_triangles().astype("<i8"), inlet_buffer=inlet_mask.astype("<i8"),
        )
        _preview(arrays, staging / "preview.png")
        result = {
            "schema_version": 1, "model": "ANUGA full-momentum local reach (not a regional bundle)",
            "validation_status": "diagnostic_only",
            "reach": asdict(reach), "diagnostics": {**transfer, **diagnostics},
            "source_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "coordinates": {
                "units": "m", "origin": [xmin, ymin], "sample_location": "triangle centroids",
                "axes": "same absolute x,y and vertical datum as regional source",
                "godot_mapping": "simulation (x, y, elevation) -> Godot (x, elevation, z=y)",
            },
            "solver": {
                "algorithm": "DE0", "compute_mode": "legacy CPU", "threads": 1,
                "morphological_factor": 1,
                "sediment": domain.sediment_summary(),
                "porosity": porosity if reach.sediment_diameter_m else None,
            },
            "environment": {
                "python": platform.python_version(), "platform": platform.platform(),
                **{name: version(name) for name in ("anuga", "numpy", "scipy")},
            },
            "limitations": [
                "Diagnostic one-way refinement; regional terrain and routing are not modified.",
                "Inflow uses a fixed-width upstream source buffer, not a velocity boundary.",
                "Other sides are walls except the opposite stage-controlled outlet.",
                "Discharge and stages are supplied forcing, not automatically inferred from lakes.",
                "No local rainfall, tributaries, bedload, bank failure, or secondary-flow closure.",
                "Optional sediment is uniform noncohesive material, not calibrated bank migration.",
                "Fine relief is a conservative reconstruction, not new surveyed bathymetry.",
                "Resolution, boundary placement, steady state and morphology need case validation.",
                "Connectivity/backwater checks are required before regional reintegration.",
            ],
            "sha256": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(staging.iterdir())
            },
        }
        (staging / "manifest.json").write_text(
            json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        staging.rename(output)
    return result


def _preview(arrays: dict[str, np.ndarray], path: Path) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=(12, 5), layout="constrained")
    FigureCanvasAgg(figure)
    wet, change = figure.subplots(1, 2)
    xy = arrays["centroid_xy_m"]
    depth = arrays["water_elevation_m"] - arrays["elevation_m"]
    for axis, values, title, cmap in (
        (wet, depth, "Local water depth (m)", "Blues"),
        (change, arrays["elevation_m"] - arrays["initial_elevation_m"],
         "Local bed change (m)", "RdBu"),
    ):
        points = axis.scatter(xy[:, 0], xy[:, 1], c=values, s=4, cmap=cmap, rasterized=True)
        figure.colorbar(points, ax=axis)
        axis.set(title=title, xlabel="x (m)", ylabel="y (m)", aspect="equal")
    figure.savefig(path, dpi=140)
