"""Compare the predeclared two-grid/two-timestep Nays trench sensitivity matrix."""

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

import numpy as np
from benchmark_nays import DENSITY, LENGTH, OFFSET, PHYSICAL_FORCING, REFERENCE_REVISION, WIDTH
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from nays_support import (
    budget_diagnostics,
    calibration_scales,
    profile_difference,
    profile_score,
)

SETTINGS = {
    "baseline": (0.1, 0.01), "half-step": (0.1, 0.005),
    "half-grid": (0.05, 0.01), "half-both": (0.05, 0.005),
}
PAIRS = (
    ("timestep_coarse_grid", "baseline", "half-step"),
    ("timestep_fine_grid", "half-grid", "half-both"),
    ("grid_larger_timestep", "baseline", "half-grid"),
    ("grid_smaller_timestep", "half-step", "half-both"),
)
IMPORTS = (
    "actual_mean_discharge_m3_s",
    "actual_suspended_supply_kg_s_m",
    "actual_bedload_supply_kg_s_m",
)


def load_case(directory: Path) -> dict:
    directory = directory.resolve()
    payload = (directory / "report.json").read_bytes()
    report = json.loads(payload)
    if "fields.npz" not in report["sha256"] or "calibration_reference.json" not in report["sha256"]:
        raise ValueError(f"{directory}: missing checksummed fields or frozen reference")
    for relative, expected in report["sha256"].items():
        path = (directory / relative).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise ValueError(f"{directory}: invalid bundle file: {relative}")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"{path}: checksum mismatch")
    for name, expected in report["build"]["audit_sources_sha256"].items():
        actual = hashlib.sha256((directory / "audit_sources" / name).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"{directory}: observer source does not match the recorded build")
    reference = (directory / "calibration_reference.json").read_bytes()
    if hashlib.sha256(reference).hexdigest() != report["calibration_reference_sha256"]:
        raise ValueError(f"{directory}: frozen-reference provenance mismatch")
    expected_scales = calibration_scales(
        json.loads(reference), expected_forcing=PHYSICAL_FORCING,
        expected_sources=report["build"]["sources"], reference_commit=REFERENCE_REVISION,
    )
    last = report["approach_capacity_calibration"][-1]
    if (last["entrainment_scale"], last["bedload_scale"]) != expected_scales:
        raise ValueError(f"{directory}: coefficients were changed after freezing")
    if (
        report["calibration_mode"] != "frozen_reference"
        or report["physical_duration_s"] != 54000 or report["elapsed_s"] != 54000
        or report["morphological_factor"] != 1 or report["rows"] != 2
        or report["reference"]["commit"] != REFERENCE_REVISION or report["reference"]["test"] != 3
    ):
        raise ValueError(f"{directory}: not a complete frozen-physics 15-hour gentle-trench case")
    for key, value in PHYSICAL_FORCING.items():
        if not np.isclose(report["forcing"][key], value, rtol=1e-12, atol=0):
            raise ValueError(f"{directory}: incompatible physical forcing: {key}")
    with np.load(directory / "fields.npz", allow_pickle=False) as fields:
        x, depth, measured = (
            fields[name].copy()
            for name in ("profile_x_m", "profile_depth_m", "measured_profile")
        )
        cells = fields["initial_cells"]
        physical_x = np.unique(cells["x_m"])
        if not np.allclose(physical_x - OFFSET, x, rtol=0, atol=1e-12):
            raise ValueError(f"{directory}: native initial/final profile coordinates differ")
        initial = np.array([
            PHYSICAL_FORCING["bed_slope"] * (LENGTH - xi)
            - np.average(cells["bed_m"][cells["x_m"] == xi], weights=cells["area_m2"][
                cells["x_m"] == xi
            ])
            for xi in physical_x
        ])
        budgets = budget_diagnostics(fields["ledger"], porosity=PHYSICAL_FORCING["porosity"])
        ledger = fields["ledger"]
        actual_imports = {
            IMPORTS[0]: float(ledger["water_in_m3"][-1] / 54000),
            IMPORTS[1]: float(ledger["suspended_in_m3"][-1] * DENSITY / (54000 * WIDTH)),
            IMPORTS[2]: float(ledger["bed_in_m3"][-1] * DENSITY / (54000 * WIDTH)),
        }
    for key, value in actual_imports.items():
        if not np.isclose(report["forcing"][key], value, rtol=1e-11, atol=1e-14):
            raise ValueError(f"{directory}: recorded actual import disagrees with ledger: {key}")
    forcing_passed = max(
        abs(actual_imports[IMPORTS[0]] / PHYSICAL_FORCING["discharge_m3_s"] - 1),
        abs(actual_imports[IMPORTS[1]] / PHYSICAL_FORCING["suspended_supply_kg_s_m"] - 1),
        abs(actual_imports[IMPORTS[2]] / PHYSICAL_FORCING["bedload_supply_kg_s_m"] - 1),
    ) <= 0.01
    if report["forcing_checks_passed"] is not forcing_passed:
        raise ValueError(f"{directory}: recomputed forcing gate disagrees with report")
    for key, value in budgets.items():
        recorded = report["budgets"][key]
        if isinstance(value, bool):
            matches = recorded is value
        else:
            matches = np.isclose(value, recorded, rtol=1e-9, atol=1e-12)
        if not matches:
            raise ValueError(f"{directory}: recomputed budget disagrees: {key}")
    score = profile_score(x, depth, measured, elapsed_s=54000)
    for key, value in score.items():
        if not np.allclose(value, report["profile"][key], rtol=1e-10, atol=1e-12):
            raise ValueError(f"{directory}: recomputed profile score disagrees: {key}")
    return {
        "report": report, "report_sha256": hashlib.sha256(payload).hexdigest(),
        "directory": directory.name, "x": x, "depth": depth,
        "initial_depth": initial, "measured": measured, "score": score,
        "imports": actual_imports,
        "quality_passed": bool(
            budgets["solid_passed"] and budgets["liquid_passed"]
            and budgets["minimum_alluvium_m"] >= -1e-8 and budgets["minimum_depth_m"] >= 0
            and report["numerical_checks_passed"] and forcing_passed
        ),
    }


def compare_cases(cases: dict) -> dict:
    baseline = cases["baseline"]
    for name, (spacing, dt) in SETTINGS.items():
        case = cases[name]
        report = case["report"]
        if (
            report["build"] != baseline["report"]["build"]
            or report["calibration_reference_sha256"]
            != baseline["report"]["calibration_reference_sha256"]
            or not np.array_equal(case["measured"], baseline["measured"])
            or report["spacing_x_m"] != spacing or report["time_step_s"] != dt
        ):
            raise ValueError(f"{name}: mismatched build, frozen reference, data or matrix settings")
    pairs = {}
    for label, first_name, second_name in PAIRS:
        first, second = cases[first_name], cases[second_name]
        difference = profile_difference(
            first["x"], first["depth"], second["x"], second["depth"], first["measured"],
        )
        initial = profile_difference(
            first["x"], first["initial_depth"],
            second["x"], second["initial_depth"], first["measured"],
        )
        if any(value <= 0 for value in first["imports"].values()):
            raise ValueError(f"{first_name}: nonpositive actual import prevents comparison")
        import_changes = {
            key: abs(second["imports"][key] / first["imports"][key] - 1) for key in IMPORTS
        }
        forcing_passed = max(import_changes.values()) <= 0.001
        pairs[label] = {
            **difference, "first": first_name, "second": second_name,
            "initial_profile_difference": initial,
            "actual_import_relative_changes": import_changes,
            "import_relative_limit": 0.001, "forcing_agreement_passed": forcing_passed,
            "passed": difference["passed"] and forcing_passed,
        }
    quality_passed = all(case["quality_passed"] for case in cases.values())
    insensitive = all(pair["passed"] for pair in pairs.values())
    return {
        "validation_status": (
            "sensitivity_quality_failed" if not quality_passed
            else "insensitive_at_tested_settings" if insensitive
            else "sensitive_at_tested_settings"
        ),
        "quality_passed": quality_passed, "pairs": pairs,
        "cases": {
            name: {
                "bundle": case["directory"], "input_report_sha256": case["report_sha256"],
                "spacing_x_m": case["report"]["spacing_x_m"],
                "time_step_s": case["report"]["time_step_s"],
                "profile": case["score"], "budgets": case["report"]["budgets"],
                "quality_passed": case["quality_passed"],
                "approach_capacity_check_passed": case["report"]["approach_capacity_check_passed"],
                "actual_imports": case["imports"],
            }
            for name, case in cases.items()
        },
        "calibration_reference_sha256": baseline["report"]["calibration_reference_sha256"],
        "build": baseline["report"]["build"],
        "limitations": [
            "Two grid sizes and two timesteps; not asymptotic grid convergence.",
            "Profile agreement between settings is separate from agreement with the experiment.",
            "Sensitivity is axial only: both cases retain two transverse cell rows.",
            "Native one-cell boundary reservoir widths vary with grid spacing.",
            "No claim that remaining bias is uniquely attributable to a particular closure.",
            "No bank/bend, production-map or cross-platform physics qualification.",
        ],
    }


def plot_comparison(cases: dict, output: Path) -> None:
    figure = Figure(figsize=(11, 8), layout="constrained")
    FigureCanvasAgg(figure)
    profile, difference = figure.subplots(2, 1, sharex=True)
    baseline = cases["baseline"]
    measured = baseline["measured"]
    lo, hi = measured[0, 0], measured[-1, 0]
    profile.plot(baseline["x"], baseline["initial_depth"], "--", color="0.6", label="Initial")
    profile.errorbar(
        measured[:, 0], measured[:, 1], xerr=0.1, yerr=0.003,
        fmt="o", markersize=3, color="black", label="Digitized experiment",
    )
    for name, case in cases.items():
        dx, dt = SETTINGS[name]
        line, = profile.plot(case["x"], case["depth"], label=f"dx={dx:g} m, dt={dt:g} s")
        knots = np.unique(np.concatenate(([lo, hi], baseline["x"], case["x"])))
        knots = knots[(knots >= lo) & (knots <= hi)]
        delta = np.interp(knots, case["x"], case["depth"]) - np.interp(
            knots, baseline["x"], baseline["depth"],
        )
        difference.plot(knots, delta * 1000, color=line.get_color(), label=name)
    profile.invert_yaxis()
    profile.set(ylabel="Depth below initial bed plane (m)")
    profile.legend(fontsize=8, loc="lower right")
    difference.axhspan(-3, 3, color="0.9", label="3 mm digitization scale")
    difference.set(
        xlim=(lo, hi), xlabel="Distance from reference station (m)",
        ylabel="Change from baseline (mm)",
    )
    for axis in (profile, difference):
        axis.grid(alpha=0.2)
    figure.suptitle("15-hour numerical sensitivity: frozen coefficients, MORFAC=1")
    figure.savefig(output, dpi=160)


def run_comparison(paths: dict[str, Path], output: Path) -> dict:
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    cases = {name: load_case(directory) for name, directory in paths.items()}
    report = compare_cases(cases)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        plot_comparison(cases, staging / "comparison.png")
        report["sha256"] = {
            "comparison.png": hashlib.sha256((staging / "comparison.png").read_bytes()).hexdigest(),
        }
        (staging / "report.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        staging.rename(output)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in SETTINGS:
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = run_comparison(
        {name: getattr(args, name.replace("-", "_")) for name in SETTINGS}, args.output,
    )
    print(json.dumps(report, indent=2, allow_nan=False))
    if report["validation_status"] != "insensitive_at_tested_settings":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
