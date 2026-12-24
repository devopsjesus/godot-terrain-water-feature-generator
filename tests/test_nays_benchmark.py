import json
from pathlib import Path

import numpy as np
import pytest

from tools.nays_support import (
    budget_diagnostics,
    calibration_scales,
    profile_difference,
    profile_score,
    validate_discretization,
)


def ledger(count=2):
    names = (
        "time_s", "column_m3", "bed_bulk_change_m3", "suspended_m3",
        "water_in_m3", "water_out_m3", "bed_in_m3", "bed_out_m3",
        "suspended_in_m3", "suspended_out_m3", "minimum_depth_m",
        "minimum_alluvium_m", "maximum_bed_change_m",
    )
    rows = np.zeros(count, dtype=[(name, "<f8") for name in names])
    rows["time_s"] = np.arange(count)
    rows["column_m3"] = 10
    rows["suspended_m3"] = 0.1
    rows["minimum_alluvium_m"] = rows["minimum_depth_m"] = 1
    return rows


def test_physical_water_budget_distinguishes_stage_held_bed_change():
    rows = ledger()
    rows["bed_bulk_change_m3"][1] = -0.1
    rows["suspended_m3"][1] += 0.01
    rows["bed_out_m3"][1] = 0.05
    rows["column_m3"][1] += 0.05
    conservative = budget_diagnostics(rows, porosity=0.4)
    assert conservative["solid_passed"]
    assert conservative["liquid_passed"]
    rows["column_m3"][1] += 0.05
    stage_held = budget_diagnostics(rows, porosity=0.4)
    assert stage_held["solid_passed"]
    assert stage_held["final_geometric_residual_m3"] == pytest.approx(0, abs=1e-14)
    assert stage_held["final_liquid_residual_m3"] == pytest.approx(0.05)
    assert not stage_held["liquid_passed"]


def test_budget_does_not_hide_intermediate_failure_with_final_cancellation():
    rows = ledger(3)
    rows["column_m3"][1] = 11
    rows["water_in_m3"] = rows["water_out_m3"] = [0, 100, 200]
    result = budget_diagnostics(rows, porosity=0.4)
    assert result["final_liquid_residual_m3"] == 0
    assert result["maximum_liquid_residual_m3"] == 1
    assert not result["liquid_passed"]


def test_solid_tolerance_uses_absolute_throughput_not_cancelled_net_flux():
    rows = ledger()
    rows["suspended_m3"] = 0
    rows["bed_in_m3"][1] = rows["bed_out_m3"][1] = 1
    rows["bed_bulk_change_m3"][1] = 0.0005 / 0.6
    rows["column_m3"][1] -= 0.4 * rows["bed_bulk_change_m3"][1]
    result = budget_diagnostics(rows, porosity=0.4)
    assert result["final_solid_residual_m3"] == pytest.approx(0.0005)
    assert result["solid_passed"] and result["liquid_passed"]


@pytest.mark.parametrize("invalid", ["nonfinite", "reversed_time"])
def test_invalid_native_ledger_is_not_accepted(invalid):
    rows = ledger()
    if invalid == "nonfinite":
        rows["column_m3"][1] = np.nan
    else:
        rows["time_s"][1] = -1
    with pytest.raises(ValueError):
        budget_diagnostics(rows, porosity=0.4)


def test_profile_uses_measured_window_and_requires_full_experimental_duration():
    x = np.arange(-1, 4, dtype=float)
    depths = np.array([2, 0.1, 0.2, 0.1, 3])
    measured = np.array([[0, 0.1], [1, 0.2], [2, 0.1]])
    result = profile_score(x, depths, measured, elapsed_s=54000)
    assert result["passed"]
    assert result["rms_bed_error_m"] == 0
    assert result["deepest_position_error_m"] == 0
    short = profile_score(x, depths, measured, elapsed_s=900)
    assert not short["passed"] and not short["eligible_15h"]
    shifted = profile_score(x, depths + 0.04, measured, elapsed_s=54000)
    assert not shifted["passed"]
    assert shifted["rms_bed_error_m"] == pytest.approx(0.04)


def test_profile_refuses_extrapolation_outside_native_domain():
    with pytest.raises(ValueError, match="extrapolation"):
        profile_score(
            np.array([0, 1]), np.array([0.1, 0.2]),
            np.array([[0, 0.1], [2, 0.1]]), elapsed_s=54000,
        )


def test_small_rms_cannot_hide_wrong_deepest_profile_position():
    measured = np.array([[0, 0], [1, 0.001], [2, 0], [3, 0], [4, 0]])
    result = profile_score(
        np.arange(5, dtype=float), np.array([0, 0, 0, 0.001, 0]),
        measured, elapsed_s=54000,
    )
    assert result["rms_bed_error_m"] < 0.03
    assert result["deepest_position_error_m"] == 2
    assert not result["passed"]


@pytest.mark.parametrize(
    ("spacing", "dt", "duration"),
    [(0.08, 0.02, 36), (0.1, 0.007, 36), (0.1, 0, 36), (np.nan, 0.01, 36)],
)
def test_invalid_discretization_is_rejected_before_native_execution(spacing, dt, duration):
    with pytest.raises(ValueError):
        validate_discretization(
            length_m=21, duration_s=duration, spacing_m=spacing, time_step_s=dt,
        )


def test_half_timestep_and_grid_have_integral_native_steps():
    assert validate_discretization(
        length_m=21, duration_s=54000, spacing_m=0.05, time_step_s=0.01,
    ) == 420


def calibration_reference():
    return {
        "numerical_checks_passed": True, "forcing_checks_passed": True,
        "build": {"sources": {"solver": "pin"}}, "morphological_factor": 1,
        "reference": {"commit": "reference", "test": 3},
        "forcing": {"settling_m_s": 0.013},
        "approach_capacity_calibration": [{
            "entrainment_scale": 0.03, "bedload_scale": 0.15,
        }],
        "profile": {"passed": False},
    }


def test_frozen_calibration_does_not_depend_on_measured_profile_fit():
    report = calibration_reference()
    assert calibration_scales(
        report, expected_forcing={"settling_m_s": 0.013},
        expected_sources={"solver": "pin"}, reference_commit="reference",
    ) == (0.03, 0.15)


@pytest.mark.parametrize("change", ["forcing", "source", "scale", "budget"])
def test_frozen_calibration_refuses_incompatible_or_invalid_physics(change):
    report = calibration_reference()
    if change == "forcing":
        report["forcing"]["settling_m_s"] = 0.014
    elif change == "source":
        report["build"]["sources"]["solver"] = "different"
    elif change == "scale":
        report["approach_capacity_calibration"][-1]["bedload_scale"] = np.nan
    else:
        report["numerical_checks_passed"] = False
    with pytest.raises(ValueError):
        calibration_scales(
            report, expected_forcing={"settling_m_s": 0.013},
            expected_sources={"solver": "pin"}, reference_commit="reference",
        )


def test_profile_difference_uses_common_physical_window_not_node_count():
    measured = np.array([[0, 0.1], [1, 0.2], [2, 0.1]])
    first_x = np.array([-1, 0, 1, 2, 3], dtype=float)
    first_depth = np.array([3, 0.1, 0.2, 0.1, 4])
    fine_x = np.linspace(0, 2, 41)
    fine_depth = np.interp(fine_x, first_x, first_depth) + 0.002
    result = profile_difference(first_x, first_depth, fine_x, fine_depth, measured)
    assert result["profile_rms_change_m"] == pytest.approx(0.002)
    assert result["profile_maximum_change_m"] == pytest.approx(0.002)
    assert result["deepest_position_change_m"] == 0
    assert result["passed"]
    failed = profile_difference(first_x, first_depth, fine_x, fine_depth + 0.005, measured)
    assert not failed["passed"]


def test_profile_difference_integrates_squared_linear_difference_exactly():
    measured = np.array([[0, 0], [1, 0]])
    result = profile_difference(
        np.array([0, 1]), np.array([0, 0]), np.array([0, 1]),
        np.array([0, 0.006]), measured,
    )
    assert result["profile_rms_change_m"] == pytest.approx(0.006 / np.sqrt(3))
    assert not result["passed"]


@pytest.fixture
def comparison_module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import compare_nays

    return compare_nays


def sensitivity_cases(module):
    measured = np.array([[0, 0], [1, 0.05], [2, 0.1], [3, 0.05], [4, 0]])
    cases = {}
    for name, (spacing, dt) in module.SETTINGS.items():
        x = np.linspace(0, 4, round(4 / spacing) + 1)
        depth = 0.1 * (1 - abs(x - 2) / 2)
        cases[name] = {
            "report": {
                "build": {"sources": {"solver": "pin"}},
                "calibration_reference_sha256": "same-reference",
                "spacing_x_m": spacing, "time_step_s": dt, "budgets": {},
                "approach_capacity_check_passed": True,
            },
            "directory": name, "report_sha256": "report", "x": x, "depth": depth,
            "initial_depth": depth.copy(), "measured": measured,
            "score": profile_score(x, depth, measured, elapsed_s=54000),
            "quality_passed": True,
            "imports": dict(zip(module.IMPORTS, (0.1, 0.03, 0.01), strict=True)),
        }
    return cases


def test_matrix_separates_numerical_sensitivity_from_quality(comparison_module):
    cases = sensitivity_cases(comparison_module)
    assert comparison_module.compare_cases(cases)["validation_status"] == (
        "insensitive_at_tested_settings"
    )
    cases["half-both"]["depth"] += 0.01
    sensitive = comparison_module.compare_cases(cases)
    assert sensitive["validation_status"] == "sensitive_at_tested_settings"
    assert not sensitive["pairs"]["grid_smaller_timestep"]["passed"]
    cases["half-grid"]["quality_passed"] = False
    assert comparison_module.compare_cases(cases)["validation_status"] == (
        "sensitivity_quality_failed"
    )


def test_matrix_refuses_recalibrated_physics_even_when_profiles_match(comparison_module):
    cases = sensitivity_cases(comparison_module)
    cases["half-step"]["report"]["calibration_reference_sha256"] = "different-reference"
    with pytest.raises(ValueError, match="mismatched"):
        comparison_module.compare_cases(cases)


def test_comparison_refuses_corrupted_native_bundle(comparison_module, tmp_path):
    (tmp_path / "fields.npz").write_bytes(b"corrupted")
    (tmp_path / "calibration_reference.json").write_text("{}", encoding="utf-8")
    (tmp_path / "report.json").write_text(json.dumps({
        "sha256": {"fields.npz": "wrong", "calibration_reference.json": "wrong"},
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="checksum mismatch"):
        comparison_module.load_case(tmp_path)
