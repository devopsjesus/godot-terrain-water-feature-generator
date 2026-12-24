import hashlib
import json
import subprocess
import sys
from dataclasses import asdict, replace

import numpy as np
import pytest

from terrain_water.refinement import Reach, refine


@pytest.fixture
def regional(tmp_path):
    source = tmp_path / "regional"
    source.mkdir()
    y, x = np.mgrid[:9, :9] * 8.0
    bedrock = -2 + 0.01 * y + 0.02 * x
    soil = 0.5 + 0.01 * x + 0.02 * y
    soil[3, 3] = 0
    np.savez_compressed(
        source / "fields.npz", bedrock_elevation_m=bedrock,
        alluvium_depth_m=soil, elevation_m=bedrock + soil,
    )
    (source / "manifest.json").write_text(json.dumps({
        "schema_version": 1,
        "coordinates": {
            "sample_location": "nodes", "spacing_m": 8.0,
            "shape_yx": [9, 9], "origin": [0.0, 0.0],
        },
        "scenario": {"sediment_porosity": 0.3},
        "sha256": {
            "fields.npz": hashlib.sha256((source / "fields.npz").read_bytes()).hexdigest(),
        },
    }), encoding="utf-8")
    return source


def spec():
    return Reach(
        bounds_m=(12, 12, 52, 52), inlet_side="top", inflow_m3_s=0.4,
        initial_stage_m=2.1, outlet_stage_m=2, duration_s=2,
    )


def test_refinement_conserves_transfer_and_open_water_sediment_fluxes(regional, tmp_path):
    source_hash = hashlib.sha256((regional / "fields.npz").read_bytes()).hexdigest()
    output = tmp_path / "refined"
    reach = replace(spec(), sediment_diameter_m=3e-4, inflow_solid_fraction=0.001)
    report = refine(regional, reach, output)
    result = report["diagnostics"]
    assert abs(result["bedrock_transfer_residual_m3"]) < 1e-9
    assert abs(result["alluvium_transfer_residual_m3"]) < 1e-9
    assert result["source_mixture_volume_m3"] == pytest.approx(0.8, abs=1e-10)
    assert result["source_solid_volume_m3"] == pytest.approx(0.0008, abs=1e-12)
    assert result["boundary_mixture_inflow_m3"] < -0.01
    assert result["boundary_solid_inflow_m3"] < 0
    assert abs(result["solid_volume_residual_m3"]) < 1e-9
    assert abs(result["mixture_volume_residual_m3"]) < 1e-8
    assert result["maximum_bed_change_m"] > 0
    with np.load(output / "fields.npz", allow_pickle=False) as data:
        assert data["triangles"].shape == (1600, 3)
        assert data["centroid_xy_m"].shape == (1600, 2)
        np.testing.assert_array_equal(data["nodes_xy_m"].min(axis=0), [12, 12])
        np.testing.assert_array_equal(data["nodes_xy_m"].max(axis=0), [52, 52])
        assert np.min(data["elevation_m"] - data["bedrock_elevation_m"]) >= -1e-8
        assert data["area_m2"][data["inlet_buffer"].astype(bool)].sum() == 160
    for name, checksum in report["sha256"].items():
        assert hashlib.sha256((output / name).read_bytes()).hexdigest() == checksum
    assert hashlib.sha256((regional / "fields.npz").read_bytes()).hexdigest() == source_hash
    with pytest.raises(FileExistsError, match="already exists"):
        refine(regional, reach, output)


def test_refinement_cli_is_portable_and_keeps_stdout_json(regional, tmp_path):
    config = tmp_path / "reach.json"
    config.write_text(json.dumps(asdict(replace(spec(), spacing_m=1))), encoding="utf-8")
    output = tmp_path / "cli-output"
    command = [
        sys.executable, "-m", "terrain_water.cli", "refine",
        "--source", str(regional), "--config", str(config), "--output", str(output),
    ]
    run = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=True)
    assert json.loads(run.stdout)["elapsed_s"] == 2
    assert json.loads(run.stdout)["validation_status"] == "diagnostic_only"
    with np.load(output / "fields.npz", allow_pickle=False) as data:
        assert data["area_m2"][data["inlet_buffer"].astype(bool)].sum() == 160
    repeated = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert repeated.returncode != 0
    assert "already exists" in repeated.stderr


def test_bad_reach_inputs_fail_without_publishing(regional, tmp_path):
    output = tmp_path / "failed"
    with pytest.raises(ValueError, match="control-volume faces"):
        refine(regional, replace(spec(), bounds_m=(8, 8, 48, 48)), output)
    assert not output.exists()
    fields = regional / "fields.npz"
    fields.write_bytes(fields.read_bytes() + b"corruption")
    with pytest.raises(ValueError, match="checksum"):
        refine(regional, spec(), output)
    assert not output.exists()


def test_bad_reach_configuration_fails_explicitly(tmp_path):
    with pytest.raises(ValueError, match="finite"):
        replace(spec(), initial_stage_m=float("nan"))
    with pytest.raises(ValueError, match="finite"):
        replace(spec(), inflow_m3_s=True)
    with pytest.raises(ValueError, match="Sediment inflow"):
        replace(spec(), inflow_solid_fraction=0.01)
    with pytest.raises(ValueError, match="Inlet buffer"):
        replace(spec(), inlet_buffer_m=3)
    config = tmp_path / "invalid.json"
    config.write_text('{"bounds": [0, 0, 10, 10]}', encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid reach fields"):
        Reach.load(config)
