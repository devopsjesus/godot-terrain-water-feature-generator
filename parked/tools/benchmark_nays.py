"""Run the van Rijn gentle-trench benchmark with independently audited Nays transport."""

import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

import numpy as np
from build_landlab import checkout
from nays_support import (
    budget_diagnostics,
    calibration_scales,
    native_sdk,
    profile_score,
    run_native,
    validate_discretization,
    write_case,
)

REFERENCE_REVISION = "44ed9a1ff7c676de0d52c6cce72ab6e35a031245"
REFERENCE_URL = "https://github.com/anuga-community/anuga_core.git"
REFERENCE_DIRECTORY = "validation_tests/sediment/van_rijn_trench"
REFERENCE_FILES = ("van_rijn_1986_fig16_initial.csv", "van_rijn_1986_fig16_measured.csv")
LENGTH, WIDTH, OFFSET = 21.0, 0.5, 5.0
DEPTH, SPEED, ROUGHNESS, DENSITY = 0.39, 0.51, 0.025, 2650.0
SUSPENDED_LOAD, BEDLOAD, SETTLING, POROSITY = 0.03, 0.01, 0.013, 0.4
MANNING = ROUGHNESS**(1 / 6) / (8.1 * np.sqrt(9.81))
SLOPE = MANNING**2 * SPEED**2 / DEPTH**(4 / 3)
DT = 0.02
PHYSICAL_FORCING = {
    "depth_m": DEPTH, "velocity_m_s": SPEED, "width_m": WIDTH,
    "discharge_m3_s": DEPTH * SPEED * WIDTH, "manning_n": float(MANNING),
    "bed_slope": float(SLOPE), "bed_d50_m": 0.00016,
    "settling_m_s": SETTLING, "porosity": POROSITY,
    "suspended_supply_kg_s_m": SUSPENDED_LOAD, "bedload_supply_kg_s_m": BEDLOAD,
    "initial_suspended_fraction": SUSPENDED_LOAD / (DENSITY * DEPTH * SPEED),
    "initial_alluvium_m": 1.0,
}


def read_csv(path: Path) -> np.ndarray:
    rows = np.atleast_1d(np.genfromtxt(path, delimiter=",", names=True, encoding="utf-8"))
    if len(rows) < 1 or not all(np.isfinite(rows[name]).all() for name in rows.dtype.names):
        raise RuntimeError(f"Invalid native cell/ledger CSV: {path}")
    return rows


def run_case(
    iric, root: Path, install: Path, build: dict, directory: Path, initial: np.ndarray,
    *, duration: float, spacing: float, entrainment: float, bedload: float,
    with_trench: bool, timeout_s: float, dt: float = DT,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    nx = validate_discretization(
        length_m=LENGTH, duration_s=duration, spacing_m=spacing, time_step_s=dt,
    )
    directory.mkdir()
    x, y = np.meshgrid(np.linspace(0, LENGTH, nx + 1), np.linspace(0, WIDTH, 3))
    bed = SLOPE * (LENGTH - x)
    if with_trench:
        bed -= np.interp(x - OFFSET, initial[:, 0], initial[:, 1], left=0, right=0)
    overrides = {
        "edition": 1, "j_qbs": 1, "j_bank": 0, "j_mix": 0, "j_conf": 0,
        "j_qbqs": 2, "j_qb_vec": 0, "j_bedload": 0, "j_qsu": 0,
        "j_collaps": 0, "j_sf": 0, "j_qbup": 0, "j_zb": 1,
        "diam": 0.16, "slambda": POROSITY, "csm": 1.0, "cse": 1.0,
        "n_parallel": 1, "i_sec_hour": 1, "i_flow": 0, "j_wl": 0,
        "j_upv": 1, "j_upv_slope": 1,
        "h_down": DEPTH, "h_slope": SLOPE, "upv_slope": SLOPE,
        "tuk": min(900.0, duration), "dt": dt, "ster": 0.0, "t_out_start": 0.0,
    }
    definition = root / ".build-tools" / "sources" / "nays2dh" / "install" / "definition.xml"
    write_case(
        iric, directory / "case.cgn", definition, x, y, bed, manning=MANNING,
        overrides=overrides, duration=duration, discharge=DEPTH * SPEED * WIDTH, stage=DEPTH,
    )
    (directory / "benchmark.nml").write_text(
        "&benchmark\n"
        f" end_time_s={duration:.17g}, settling_m_s={SETTLING:.17g},\n"
        f" inlet_suspended_fraction={SUSPENDED_LOAD / (DENSITY * DEPTH * SPEED):.17g},\n"
        f" inlet_bedload_m2_s={BEDLOAD / DENSITY:.17g}, audit_prescribed=.true.,\n"
        f" entrainment_scale={entrainment:.17g}, bedload_scale={bedload:.17g}\n/\n",
        encoding="ascii",
    )
    run_native(install, build, directory, audited=True, timeout_s=timeout_s)
    fid = iric.cg_iRIC_Open(str(directory / "case.cgn"), iric.IRIC_MODE_READ)
    try:
        count = iric.cg_iRIC_Read_Sol_Count(fid)
        if count < 2:
            details = (directory / "solver.log").read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"Native solver wrote only {count} states:\n{details[-8000:]}")
        times = np.array([iric.cg_iRIC_Read_Sol_Time(fid, index) for index in range(1, count + 1)])
        if (
            not np.isfinite(times).all() or abs(times[0]) > dt * 1e-6
            or np.any(np.diff(times) <= 0)
        ):
            raise RuntimeError("Invalid native output times or missing initial state")
        matches = np.flatnonzero(abs(times - duration) <= dt * 1e-6)
        if len(matches) != 1:
            details = (directory / "solver.log").read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(
                f"Missing/duplicate state at {duration:g} s; last is {times[-1]:g} s\n"
                + details[-8000:],
            )
        final_index = int(matches[0]) + 1
        for field in (
            "Depth(m)", "Elevation(m)", "WaterSurfaceElevation(m)",
            "Velocity(ms-1)X", "Velocity(ms-1)Y", "SuspendedSedimentConcentration",
        ):
            values = np.asarray(iric.cg_iRIC_Read_Sol_Node_Real(fid, final_index, field))
            if values.shape != x.ravel().shape or not np.isfinite(values).all():
                raise RuntimeError(f"Invalid native output: {field}")
    finally:
        iric.cg_iRIC_Close(fid)
    ledger = read_csv(directory / "native_budget.csv")
    if abs(ledger["time_s"][-1] - duration) > dt * 1e-6:
        raise RuntimeError("The native ledger does not align with the final CGNS state")
    before = read_csv(directory / "native_initial_cells.csv")
    after = read_csv(directory / "native_final_cells.csv")
    if len(before) != 2 * (nx - 2) or not np.array_equal(before[["i", "j"]], after[["i", "j"]]):
        raise RuntimeError("Native cell control-volume dimensions changed")
    if not np.allclose(before["area_m2"], after["area_m2"], rtol=0, atol=1e-12):
        raise RuntimeError("Native cell areas changed")
    if not np.array_equal(before["bedrock_m"], after["bedrock_m"]):
        raise RuntimeError("Native erodible floor changed")
    bed_bulk_change = np.sum((after["bed_m"] - before["bed_m"]) * before["area_m2"])
    if not np.isclose(bed_bulk_change, ledger["bed_bulk_change_m3"][-1], rtol=1e-11, atol=1e-12):
        raise RuntimeError("Independent bed inventory and native ledger disagree")
    if not np.allclose(before["bed_m"] - before["bedrock_m"], 1.0, rtol=0, atol=1e-10):
        raise RuntimeError("The native solver did not retain the prescribed 1 m erodible layer")
    expected_bed_in = (duration - dt) * BEDLOAD / DENSITY * WIDTH
    expected_suspended_in = ledger["water_in_m3"][-1] * SUSPENDED_LOAD / (DENSITY * DEPTH * SPEED)
    if not np.isclose(ledger["bed_in_m3"][-1], expected_bed_in, rtol=1e-9, atol=1e-14):
        raise RuntimeError("Actual native bedload import differs from the prescribed supply")
    if not np.isclose(
        ledger["suspended_in_m3"][-1], expected_suspended_in, rtol=1e-9, atol=1e-14,
    ):
        raise RuntimeError("Actual suspended import differs from the prescribed concentration")
    for cell_rows, audit in ((before, ledger[0]), (after, ledger[-1])):
        for actual, expected in (
            (sum(cell_rows["area_m2"]), (LENGTH - 2 * spacing) * WIDTH),
            (sum(cell_rows["area_m2"] * cell_rows["depth_m"]), audit["column_m3"]),
            (
                sum(cell_rows["area_m2"] * cell_rows["depth_m"]
                    * cell_rows["suspended_fraction"]),
                audit["suspended_m3"],
            ),
        ):
            if not np.isclose(actual, expected, rtol=1e-11, atol=1e-12):
                raise RuntimeError("Independent cell inventory and native ledger disagree")
    return before, after, ledger


def run_benchmark(
    output: Path, *, hours: float, spacing: float, timeout_s: float,
    dt: float = DT, calibration_from: Path | None = None,
) -> dict:
    duration = hours * 3600
    validate_discretization(
        length_m=LENGTH, duration_s=duration, spacing_m=spacing, time_step_s=dt,
    )
    if duration < dt * 2 or not np.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError(
            "Duration needs at least two timesteps; timeout must be positive and finite",
        )
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    root = Path(__file__).resolve().parents[1]
    reference = checkout(
        root / ".build-tools", "anuga-benchmark", REFERENCE_URL, None, REFERENCE_REVISION,
    ) / Path(REFERENCE_DIRECTORY)
    initial_all, measured_all = (
        np.loadtxt(reference / name, delimiter=",", comments="#") for name in REFERENCE_FILES
    )
    initial = initial_all[initial_all[:, 0] == 3, 1:]
    measured = measured_all[measured_all[:, 0] == 3, 1:]
    first_center, last_center = 1.5 * spacing - OFFSET, LENGTH - 1.5 * spacing - OFFSET
    if first_center > measured[0, 0] or last_center < measured[-1, 0]:
        raise ValueError("Control-volume cell centers do not cover the measured profile")
    reference_bytes = calibration_from.read_bytes() if calibration_from is not None else None
    output.parent.mkdir(parents=True, exist_ok=True)
    with (
        native_sdk(root, audited=True) as (iric, install, build),
        tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as temp,
    ):
        staging = Path(temp) / "bundle"
        staging.mkdir()
        observer_sources = staging / "audit_sources"
        observer_sources.mkdir()
        for name in build["audit_sources_sha256"]:
            shutil.copyfile(root / "tools" / "nays" / name, observer_sources / name)
        for name in REFERENCE_FILES:
            shutil.copyfile(reference / name, staging / name)
        history = []
        entrainment, bedload = 1.0, 1.0
        if reference_bytes is not None:
            entrainment, bedload = calibration_scales(
                json.loads(reference_bytes), expected_forcing=PHYSICAL_FORCING,
                expected_sources=build["sources"], reference_commit=REFERENCE_REVISION,
            )
            (staging / "calibration_reference.json").write_bytes(reference_bytes)
        for iteration in range(3):
            _, plane, _ = run_case(
                iric, root, install, build, staging / f"approach-{iteration}", initial,
                duration=10.0, spacing=spacing, entrainment=entrainment, bedload=bedload,
                with_trench=False, timeout_s=min(timeout_s, 120), dt=dt,
            )
            sample = plane[(plane["x_m"] > 0.5 * LENGTH) & (plane["x_m"] < 0.9 * LENGTH)]
            if len(sample) == 0 or np.any(sample["nearbed_ratio"] <= 0):
                raise RuntimeError("No valid approach-flow calibration cells")
            equilibrium_c = sample["pickup_m_s"] / (SETTLING * sample["nearbed_ratio"])
            suspended_capacity = float(np.mean(
                equilibrium_c * sample["depth_m"] * sample["velocity_x_m_s"] * DENSITY,
            ))
            bedload_capacity = float(np.mean(sample["bedload_x_m2_s"]) * DENSITY)
            if not np.isfinite([suspended_capacity, bedload_capacity]).all() or min(
                suspended_capacity, bedload_capacity,
            ) <= 0:
                raise RuntimeError("Native approach capacity is nonpositive/nonfinite")
            history.append({
                "entrainment_scale": entrainment, "bedload_scale": bedload,
                "suspended_capacity_kg_s_m": suspended_capacity,
                "bedload_capacity_kg_s_m": bedload_capacity,
                "duration_s": 10.0, "time_step_s": dt,
            })
            capacity_passed = max(
                abs(suspended_capacity / SUSPENDED_LOAD - 1),
                abs(bedload_capacity / BEDLOAD - 1),
            ) < 0.01
            if capacity_passed or reference_bytes is not None:
                break
            entrainment *= SUSPENDED_LOAD / suspended_capacity
            bedload *= BEDLOAD / bedload_capacity
        else:
            raise RuntimeError(f"Approach-flow capacities did not reach the 1% target: {history}")
        before, after, ledger = run_case(
            iric, root, install, build, staging / "trench", initial,
            duration=duration, spacing=spacing, entrainment=entrainment, bedload=bedload,
            with_trench=True, timeout_s=timeout_s, dt=dt,
        )
        budgets = budget_diagnostics(ledger, porosity=POROSITY)
        x = np.unique(after["x_m"])
        physical_bed = np.array([
            np.average(
                after["bed_m"][after["x_m"] == xi],
                weights=after["area_m2"][after["x_m"] == xi],
            )
            for xi in x
        ])
        depth_below_plane = SLOPE * (LENGTH - x) - physical_bed
        score = profile_score(x - OFFSET, depth_below_plane, measured, elapsed_s=duration)
        actual_discharge = float(ledger["water_in_m3"][-1] / duration)
        actual_suspended = float(ledger["suspended_in_m3"][-1] * DENSITY / (duration * WIDTH))
        actual_bedload = float(ledger["bed_in_m3"][-1] * DENSITY / (duration * WIDTH))
        forcing_passed = max(
            abs(actual_discharge / (DEPTH * SPEED * WIDTH) - 1),
            abs(actual_suspended / SUSPENDED_LOAD - 1), abs(actual_bedload / BEDLOAD - 1),
        ) <= 0.01
        numerical_passed = (
            budgets["solid_passed"] and budgets["liquid_passed"]
            and budgets["minimum_alluvium_m"] >= -1e-8 and budgets["minimum_depth_m"] >= 0
        )
        status = (
            "trench_benchmark_passed" if numerical_passed and score["passed"] and forcing_passed
            else "diagnostic_short_run" if numerical_passed and not score["eligible_15h"]
            else "trench_benchmark_failed"
        )
        np.savez_compressed(
            staging / "fields.npz", initial_cells=before, final_cells=after, ledger=ledger,
            profile_x_m=x - OFFSET, profile_depth_m=depth_below_plane, measured_profile=measured,
        )
        report = {
            "validation_status": status, "numerical_checks_passed": bool(numerical_passed),
            "forcing_checks_passed": bool(forcing_passed),
            "build": build, "elapsed_s": duration, "spacing_x_m": spacing, "rows": 2,
            "time_step_s": dt,
            "physical_duration_s": duration, "morphological_factor": 1,
            "calibration_mode": (
                "frozen_reference" if reference_bytes is not None else "local_approach_capacity"
            ),
            "calibration_reference_sha256": (
                hashlib.sha256(reference_bytes).hexdigest() if reference_bytes is not None else None
            ),
            "approach_capacity_check_passed": bool(capacity_passed),
            "reference": {
                "repository": REFERENCE_URL, "commit": REFERENCE_REVISION,
                "directory": REFERENCE_DIRECTORY, "test": 3,
                "citation": (
                    "van Rijn (1986b), Mathematical modeling of suspended sediment in "
                    "nonuniform flows, J. Hydraul. Eng. 112(6), Figs. 16-17"
                ),
                "data_kind": "Upstream hand-digitized profiles, not original laboratory tables",
            },
            "forcing": {
                **PHYSICAL_FORCING,
                "actual_mean_discharge_m3_s": actual_discharge,
                "actual_suspended_supply_kg_s_m": actual_suspended,
                "actual_bedload_supply_kg_s_m": actual_bedload,
            },
            "approach_capacity_calibration": history, "budgets": budgets, "profile": score,
            "limitations": [
                "A benchmark-control executable, not an unmodified Nays2DH experiment.",
                "Measured suspension, bedload, settling and approach-only scales are explicit.",
                (
                    "Frozen multipliers; 10 s capacity probe does not recalibrate physics."
                    if reference_bytes is not None else
                    "Local-capacity calibration on a 10 s plane; not developed-flow qualification."
                ),
                "Native interior numerics, floor handling and stage-held coupling are unchanged.",
                "Control volume excludes the native first/last boundary-reservoir cell strips.",
                "Liquid inventory includes bed-pore change and excludes suspended solids.",
                "Geometric stage closure cannot substitute for physical budgets.",
                "First bed update is after time zero; first-step exchange imbalance is audited.",
                "Comparison covers digitized stations, not the unmeasured trench floor.",
                "No bars, banks, bends, grid convergence or map geometry qualification.",
            ],
            "sha256": {
                path.relative_to(staging).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(staging.rglob("*")) if path.is_file()
            },
        }
        (staging / "report.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        staging.rename(output)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--hours", type=float, default=15)
    parser.add_argument("--spacing", type=float, default=0.1)
    parser.add_argument("--dt", type=float, default=DT, help="Physical timestep in seconds")
    parser.add_argument(
        "--calibration-from", type=Path,
        help="Freeze both closure multipliers from this compatible report; never refit them",
    )
    parser.add_argument("--timeout-seconds", type=float, default=7200)
    args = parser.parse_args()
    report = run_benchmark(
        args.output, hours=args.hours, spacing=args.spacing, timeout_s=args.timeout_seconds,
        dt=args.dt, calibration_from=args.calibration_from,
    )
    print(json.dumps(report, indent=2, allow_nan=False))
    if report["validation_status"] == "trench_benchmark_failed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
