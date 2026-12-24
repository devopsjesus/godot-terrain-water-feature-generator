"""Shared headless SDK setup, native execution and independent benchmark diagnostics."""

import hashlib
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from contextlib import ExitStack, contextmanager
from pathlib import Path

import numpy as np


def validate_discretization(
    *, length_m: float, duration_s: float, spacing_m: float, time_step_s: float,
) -> int:
    values = [length_m, duration_s, spacing_m, time_step_s]
    if not np.isfinite(values).all() or min(values) <= 0:
        raise ValueError("Length, duration, spacing and timestep must be finite and positive")
    cells, steps = length_m / spacing_m, duration_s / time_step_s
    if (
        not np.isfinite([cells, steps]).all()
        or max(cells, steps) > np.iinfo(np.int32).max - 3
    ):
        raise ValueError("Discretization exceeds native integer limits")
    if round(cells) < 4 or abs(round(cells) * spacing_m - length_m) > 1e-10:
        raise ValueError("Spacing must divide the domain and provide at least four cells")
    if round(steps) < 1 or abs(steps - round(steps)) > 1e-7:
        raise ValueError("Duration must contain a whole number of timesteps")
    return round(cells)


def calibration_scales(
    report: dict, *, expected_forcing: dict, expected_sources: dict, reference_commit: str,
) -> tuple[float, float]:
    if (
        report.get("numerical_checks_passed") is not True
        or report.get("forcing_checks_passed") is not True
    ):
        raise ValueError("Calibration reference must pass numerical and forcing checks")
    if (
        report.get("build", {}).get("sources") != expected_sources
        or report.get("reference", {}).get("commit") != reference_commit
        or report.get("reference", {}).get("test") != 3
        or report.get("morphological_factor") != 1
    ):
        raise ValueError("Calibration reference uses different sources, experiment or MORFAC")
    for name, expected in expected_forcing.items():
        actual = report.get("forcing", {}).get(name)
        if (
            not isinstance(actual, (int, float)) or not np.isfinite(actual)
            or not np.isclose(actual, expected, rtol=1e-12, atol=0)
        ):
            raise ValueError(f"Calibration reference forcing differs: {name}")
    history = report.get("approach_capacity_calibration")
    if not isinstance(history, list) or not history or not isinstance(history[-1], dict):
        raise ValueError("Calibration reference has no approach-capacity history")
    scales = [history[-1].get(name) for name in ("entrainment_scale", "bedload_scale")]
    if any(not isinstance(value, (int, float)) for value in scales):
        raise ValueError("Calibration reference has invalid closure multipliers")
    if not np.isfinite(scales).all() or min(scales) <= 0:
        raise ValueError("Calibration reference has nonpositive/nonfinite closure multipliers")
    return float(scales[0]), float(scales[1])


@contextmanager
def native_sdk(root: Path, *, audited: bool = False):
    install = root / ".build-tools" / "nays-install"
    build = json.loads((install / "build.json").read_text(encoding="utf-8"))
    if audited:
        expected = {
            name: hashlib.sha256((root / "tools" / "nays" / name).read_bytes()).hexdigest()
            for name in ("audit.f90", "CMakeLists.txt")
        }
        if build.get("audit_sources_sha256") != expected:
            raise RuntimeError("The benchmark observer changed; rebuild with tools\\build_nays.py")
    with ExitStack() as stack:
        if sys.platform == "win32":
            stack.enter_context(os.add_dll_directory(str(install / "bin")))
            stack.enter_context(os.add_dll_directory(str(Path(sys.prefix) / "Library" / "bin")))
        sdk_path = str(install / "bin" / "Lib" / "site-packages")
        sys.path.insert(0, sdk_path)
        stack.callback(sys.path.remove, sdk_path)
        import iric

        yield iric, install, build


def write_case(
    iric, case: Path, definition: Path, x: np.ndarray, y: np.ndarray, bed: np.ndarray,
    *, manning: float, overrides: dict, duration: float, discharge: float, stage: float,
) -> None:
    if x.ndim != 2 or x.shape != y.shape or x.shape != bed.shape or min(x.shape) < 3:
        raise ValueError("Grid and bed must be matching 2D arrays with at least 3 nodes")
    if not all(np.isfinite(values).all() for values in (x, y, bed)):
        raise ValueError("Nonfinite grid inputs")
    nj, ni = x.shape
    conditions = ET.parse(definition).getroot().find("{*}CalculationCondition")
    items = conditions.findall(".//{*}Item")
    unknown = overrides.keys() - {item.attrib["name"] for item in items}
    if unknown:
        raise ValueError(f"Unknown upstream conditions: {sorted(unknown)}")
    fid = iric.cg_iRIC_Open(str(case), iric.IRIC_MODE_WRITE)
    try:
        iric.cg_iRIC_Write_Grid2d_Coords(fid, ni, nj, x.ravel(), y.ravel())
        for item in items:
            spec = item.find("{*}Definition")
            if spec is None:
                raise ValueError(f"No definition for upstream item {item.attrib['name']}")
            if spec.get("conditionType") == "functional":
                continue
            kind = spec.attrib["valueType"]
            name = item.attrib["name"]
            value = overrides.get(name, spec.attrib["default"])
            if kind == "integer":
                iric.cg_iRIC_Write_Integer(fid, name, int(value))
            elif kind == "real":
                iric.cg_iRIC_Write_Real(fid, name, float(value))
            elif kind in ("string", "filename"):
                iric.cg_iRIC_Write_String(fid, name, str(value))
            else:
                raise ValueError(f"Unsupported upstream condition type: {kind}")
        for name, values in {
            "time": [0.0, duration], "discharge": [discharge, discharge],
            "water_level": [stage, stage],
        }.items():
            iric.cg_iRIC_Write_FunctionalWithName(
                fid, "discharge_waterlevel", name, np.array(values),
            )
        iric.cg_iRIC_Write_Grid_Real_Node(fid, "Elevation", bed.ravel())
        iric.cg_iRIC_Write_Grid_Real_Node(fid, "Elevation_zb", (bed - 1).ravel())
        cells = (ni - 1) * (nj - 1)
        for name in ("Obstacle", "Fix_movable", "mix_cell"):
            iric.cg_iRIC_Write_Grid_Integer_Cell(fid, name, np.zeros(cells, dtype=np.int32))
        for name, value in (
            ("vege_density", 0), ("vege_height", 0), ("roughness_cell", manning),
        ):
            iric.cg_iRIC_Write_Grid_Real_Cell(fid, name, np.full(cells, value, dtype=float))
        iric.cg_iRIC_Write_Grid_Integer_IFace(
            fid, "Permeability_i", np.zeros(ni * (nj - 1), dtype=np.int32),
        )
        iric.cg_iRIC_Write_Grid_Integer_JFace(
            fid, "Permeability_j", np.zeros((ni - 1) * nj, dtype=np.int32),
        )
    finally:
        iric.cg_iRIC_Close(fid)


def run_native(
    install: Path, build: dict, staging: Path, *, audited: bool = False, timeout_s: float = 120,
) -> None:
    name = "terrain-water-nays-audit" if audited else "terrain-water-nays"
    executable = install / "bin" / (f"{name}.exe" if sys.platform == "win32" else name)
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join((
        str(install / "bin"), build["fortran_bin"], env.get("PATH", ""),
    ))
    env["OMP_NUM_THREADS"] = "1"
    env["GFORTRAN_UNBUFFERED_ALL"] = "y"
    try:
        completed = subprocess.run(
            [str(executable), "case.cgn"], cwd=staging, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            check=False, timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as error:
        details = (error.stdout or b"").decode("utf-8", errors="replace")[-8000:]
        raise RuntimeError(
            f"Native solver exceeded {timeout_s:g} s. Last output:\n{details}",
        ) from error
    (staging / "solver.log").write_bytes(completed.stdout)
    if completed.returncode:
        raise RuntimeError(
            f"Native solver exited with {completed.returncode}:\n"
            + completed.stdout.decode("utf-8", errors="replace")[-8000:],
        )


def budget_diagnostics(rows: np.ndarray, *, porosity: float) -> dict:
    """Audit the interior cells using native inventories and independently sampled face fluxes."""
    if not 0 < porosity < 1:
        raise ValueError("Porosity must be between zero and one")
    rows = np.atleast_1d(rows)
    if len(rows) < 2 or rows["time_s"][0] != 0 or np.any(np.diff(rows["time_s"]) <= 0):
        raise ValueError("A ledger must include time zero and strictly increasing samples")
    if not all(np.isfinite(rows[name]).all() for name in rows.dtype.names):
        raise ValueError("Nonfinite native ledger")
    column_change = rows["column_m3"] - rows["column_m3"][0]
    suspension_change = rows["suspended_m3"] - rows["suspended_m3"][0]
    bed_change = rows["bed_bulk_change_m3"] - rows["bed_bulk_change_m3"][0]
    water_net = rows["water_in_m3"] - rows["water_out_m3"]
    suspended_net = rows["suspended_in_m3"] - rows["suspended_out_m3"]
    bed_net = rows["bed_in_m3"] - rows["bed_out_m3"]
    solid_storage = (1 - porosity) * bed_change + suspension_change
    liquid_storage = column_change - suspension_change + porosity * bed_change
    geometric = column_change + bed_change - water_net
    solid = solid_storage - suspended_net - bed_net
    liquid = liquid_storage - water_net + suspended_net
    solid_scale = np.maximum.reduce([
        rows["bed_in_m3"] + rows["bed_out_m3"]
        + rows["suspended_in_m3"] + rows["suspended_out_m3"],
        abs((1 - porosity) * bed_change) + abs(suspension_change),
        np.full(len(rows), rows["suspended_m3"][0]),
    ])
    liquid_scale = np.maximum.reduce([
        rows["water_in_m3"] + rows["water_out_m3"],
        abs(liquid_storage),
        np.full(len(rows), rows["column_m3"][0] - rows["suspended_m3"][0]),
    ])
    absolute, relative = 1e-8, 0.001
    solid_limit = absolute + relative * solid_scale
    liquid_limit = absolute + relative * liquid_scale
    return {
        "relative_tolerance": relative, "absolute_tolerance_m3": absolute,
        "solid_passed": bool(np.all(abs(solid) <= solid_limit)),
        "liquid_passed": bool(np.all(abs(liquid) <= liquid_limit)),
        "final_solid_residual_m3": float(solid[-1]),
        "final_liquid_residual_m3": float(liquid[-1]),
        "final_geometric_residual_m3": float(geometric[-1]),
        "maximum_solid_residual_m3": float(np.max(abs(solid))),
        "maximum_liquid_residual_m3": float(np.max(abs(liquid))),
        "maximum_solid_tolerance_ratio": float(np.max(abs(solid) / solid_limit)),
        "maximum_liquid_tolerance_ratio": float(np.max(abs(liquid) / liquid_limit)),
        "final_bed_solid_storage_change_m3": float((1 - porosity) * bed_change[-1]),
        "final_suspended_storage_change_m3": float(suspension_change[-1]),
        "final_solid_throughput_m3": float(
            rows["bed_in_m3"][-1] + rows["bed_out_m3"][-1]
            + rows["suspended_in_m3"][-1] + rows["suspended_out_m3"][-1],
        ),
        "final_water_throughput_m3": float(rows["water_in_m3"][-1] + rows["water_out_m3"][-1]),
        "minimum_alluvium_m": float(np.min(rows["minimum_alluvium_m"])),
        "minimum_depth_m": float(np.min(rows["minimum_depth_m"])),
        "maximum_bed_change_m": float(np.max(rows["maximum_bed_change_m"])),
    }


def profile_score(
    x: np.ndarray, depth: np.ndarray, measured: np.ndarray, *, elapsed_s: float,
) -> dict:
    """Score only the digitized measured window, without datum/position fitting."""
    if (
        x.ndim != 1 or x.shape != depth.shape or len(x) < 2
        or measured.ndim != 2 or measured.shape[1] != 2 or len(measured) < 2
        or not all(np.isfinite(v).all() for v in (x, depth, measured))
        or np.any(np.diff(x) <= 0) or np.any(np.diff(measured[:, 0]) <= 0)
    ):
        raise ValueError("Profiles must be finite and strictly increasing in x")
    lo, hi = measured[0, 0], measured[-1, 0]
    if lo < x[0] or hi > x[-1]:
        raise ValueError("Model must cover the entire measured window; extrapolation is forbidden")
    predicted = np.interp(measured[:, 0], x, depth)
    rms = float(np.sqrt(np.mean((predicted - measured[:, 1])**2)))
    window_x = np.unique(np.concatenate(([lo, hi], x[(x >= lo) & (x <= hi)])))
    window_depth = np.interp(window_x, x, depth)
    deepest_model = float(np.mean(window_x[np.isclose(
        window_depth, np.max(window_depth), rtol=0, atol=1e-12,
    )]))
    deepest_measured = float(np.mean(measured[np.isclose(
        measured[:, 1], np.max(measured[:, 1]), rtol=0, atol=1e-12,
    ), 0]))
    offset = abs(deepest_model - deepest_measured)
    eligible = bool(np.isfinite(elapsed_s) and abs(elapsed_s - 15*3600) < 1e-6)
    return {
        "eligible_15h": eligible,
        "passed": eligible and rms < 0.03 and offset <= 1.5,
        "rms_bed_error_m": rms, "rms_limit_m": 0.03,
        "mean_signed_depth_error_m": float(np.mean(predicted - measured[:, 1])),
        "maximum_station_error_m": float(np.max(abs(predicted - measured[:, 1]))),
        "deepest_model_position_m": deepest_model,
        "deepest_measured_position_m": deepest_measured,
        "deepest_model_depth_m": float(np.max(window_depth)),
        "deepest_position_error_m": offset, "deepest_position_limit_m": 1.5,
        "measured_window_m": [float(lo), float(hi)], "measured_stations": len(measured),
        "digitization_uncertainty_x_m": 0.1, "digitization_uncertainty_z_m": 0.003,
    }


def profile_difference(
    first_x: np.ndarray, first_depth: np.ndarray,
    second_x: np.ndarray, second_depth: np.ndarray, measured: np.ndarray,
) -> dict:
    first = profile_score(first_x, first_depth, measured, elapsed_s=54000)
    second = profile_score(second_x, second_depth, measured, elapsed_s=54000)
    lo, hi = measured[0, 0], measured[-1, 0]
    knots = np.unique(np.concatenate(([lo, hi], first_x, second_x)))
    knots = knots[(knots >= lo) & (knots <= hi)]
    delta = np.interp(knots, second_x, second_depth) - np.interp(knots, first_x, first_depth)
    left, right = delta[:-1], delta[1:]
    integral_squared = np.sum(np.diff(knots) * (left**2 + left * right + right**2) / 3)
    rms = float(np.sqrt(integral_squared / (hi - lo)))
    maximum = float(np.max(abs(delta)))
    position = abs(second["deepest_model_position_m"] - first["deepest_model_position_m"])
    return {
        "profile_rms_change_m": rms,
        "profile_maximum_change_m": maximum,
        "mean_depth_change_m": float(np.trapezoid(delta, knots) / (hi - lo)),
        "deepest_position_change_m": position,
        "rms_limit_m": 0.003, "maximum_limit_m": 0.006, "position_limit_m": 0.1,
        "passed": rms <= 0.003 and maximum <= 0.006 and position <= 0.1,
    }
