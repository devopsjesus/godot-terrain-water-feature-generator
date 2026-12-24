import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from landlab import RasterModelGrid
from landlab.components import FlowAccumulator, OverlandFlow

from terrain_water.export import export_result
from terrain_water.lake import Lake
from terrain_water.scenario import Scenario
from terrain_water.simulation import _route_lakes, initial_grid, simulate


def test_hypsometry_and_outlet_activation():
    lake = Lake(np.array([0.0, 1.0, 2.0]), 10.0, 3.0, 2.0, 1.7)
    for stage in (0.0, 0.5, 1.0, 1.5, 3.0, 4.0):
        assert lake.stage(lake.volume(stage)) == pytest.approx(stage)
    below = lake.advance(0.0, 20.0, 100.0)
    assert below.outflow_m3 == 0.0
    assert below.storage_m3 == pytest.approx(20.0)
    overflowing = lake.advance(lake.volume(3.0), 100.0, 100.0)
    assert overflowing.stage_m > 3.0
    assert overflowing.outflow_m3 > 0.0
    assert overflowing.residual_m3 == pytest.approx(0.0, abs=1e-7)


def test_reservoir_dry_and_still_water_and_timestep_convergence():
    lake = Lake(np.array([0.0, 0.0, 1.0]), 10.0, 2.0, 2.0, 1.7)
    assert lake.advance(0.0, 0.0, 100.0).storage_m3 == 0.0
    assert lake.advance(20.0, 0.0, 100.0).storage_m3 == pytest.approx(20.0)

    def replay(dt):
        storage = lake.volume(2.0)
        exported = 0.0
        for _ in range(round(1000 / dt)):
            step = lake.advance(storage, dt, dt)
            storage = step.storage_m3
            exported += step.outflow_m3
        assert storage + exported == pytest.approx(lake.volume(2.0) + 1000, abs=1e-6)
        return storage

    coarse, medium, fine = replay(100), replay(50), replay(25)
    assert abs(medium - fine) < abs(coarse - fine)
    assert medium == pytest.approx(fine, rel=0.001)
    with pytest.raises(ValueError, match="nonnegative"):
        lake.advance(-1.0, 0.0, 1.0)


@pytest.mark.parametrize(
    "values",
    [
        {"spacing_m": 0}, {"size_m": 101.0}, {"seed": True},
        {"evolution_steps": 1.5}, {"sediment_porosity": 1.0},
        {"snapshot_days": float("nan")}, {"initial_lake_capacity_fraction": 2.0},
        {"terrain_template": "unknown"}, {"terrain_template": True},
    ],
)
def test_invalid_scenarios_fail_explicitly(values):
    with pytest.raises(ValueError):
        Scenario(**values)


def test_unknown_configuration_field_fails(tmp_path):
    config = tmp_path / "scenario.json"
    config.write_text('{"spacing": 8}', encoding="utf-8")
    with pytest.raises(ValueError, match="Unknown"):
        Scenario.load(config)


def test_floodplain_template_is_seeded_and_has_off_channel_lake_and_wetland_shelves():
    scenario = Scenario.load(Path(__file__).parents[1] / "examples" / "floodplain-oxbow.json")
    grid = initial_grid(scenario)
    again = initial_grid(scenario)
    z = grid.at_node["topographic__elevation"].reshape(grid.shape)
    np.testing.assert_array_equal(z.ravel(), again.at_node["topographic__elevation"])
    changed = initial_grid(replace(scenario, seed=18))
    assert not np.array_equal(z.ravel(), changed.at_node["topographic__elevation"])
    wetland = grid.at_node["landform__wetland_candidate_weight"]
    assert np.all((wetland >= 0) & (wetland <= 1))
    assert np.count_nonzero(wetland > 0.5) * grid.dx**2 > 100000
    result = simulate(scenario)
    assert result.diagnostics["evolution_years"] == 0
    np.testing.assert_array_equal(
        result.initial_elevation, result.grid.at_node["topographic__elevation"],
    )
    dominant = max(result.lakes, key=lambda lake: lake["storage_m3"])
    lake = result.grid.at_node["lake__id"] == dominant["id"]
    wet = lake & (result.grid.at_node["lake__water_depth"] > 0)
    assert wet.sum() * grid.dx**2 > 10000
    # Compare against the main corridor at the same latitude, not the map center.
    row = int(round(np.mean(np.where(wet.reshape(grid.shape))[0])))
    main_bed = np.where(lake.reshape(grid.shape)[row], np.inf, z[row])
    main_column = np.argmin(main_bed[int(0.35 * grid.shape[1]):int(0.65 * grid.shape[1])])
    main_column += int(0.35 * grid.shape[1])
    assert abs(np.mean(np.where(wet.reshape(grid.shape))[1]) - main_column) * grid.dx > 300
    assert result.diagnostics["water"]["budget_residual_m3"] == pytest.approx(0, abs=1e-5)
    assert dominant["outflow_m3"] > 0
    upstream = int(0.9 * grid.shape[0])
    main_column = np.argmin(z[upstream, int(0.35 * grid.shape[1]):int(0.65 * grid.shape[1])])
    main_column += int(0.35 * grid.shape[1])
    node = upstream * grid.shape[1] + int(main_column)
    receivers = result.grid.at_node["flow__receiver_node"]
    visited = set()
    while node not in visited:
        visited.add(node)
        assert result.grid.at_node["lake__id"][node] < 0
        if receivers[node] == node:
            break
        node = int(receivers[node])
    assert result.grid.status_at_node[node] == grid.BC_NODE_IS_FIXED_VALUE


def test_wetland_candidates_survive_regional_and_river_exports(tmp_path):
    from terrain_water.procedural import RiverStyle, generate_rivers

    scenario = Scenario(
        terrain_template="floodplain_oxbow", size_m=512, spacing_m=8,
        evolution_steps=0, regional_slope=0.0008, ridge_height_m=10,
        inherited_basin_depth_m=2.8, roughness_m=0, snapshot_days=1,
        channel_threshold_area_m2=8000,
    )
    result = simulate(scenario)
    source, output = tmp_path / "source", tmp_path / "rivers"
    export_result(result, source)
    report = generate_rivers(source, RiverStyle(spacing_m=8, reference_width_m=32), output)
    with np.load(source / "fields.npz") as before, np.load(output / "fields.npz") as after:
        np.testing.assert_array_equal(
            before["wetland_candidate_weight"], after["wetland_candidate_weight"],
        )
    assert "wetland_candidate_weight" in report["fields"]


@pytest.fixture(scope="module")
def reference():
    return simulate(
        Scenario(
            size_m=128, spacing_m=8, evolution_steps=4, evolution_step_years=1,
            ridge_height_m=20, inherited_basin_depth_m=8, roughness_m=0.2,
            snapshot_days=1, channel_threshold_area_m2=128,
        )
    )


def test_evolving_catchment_preserves_solids_and_water_budgets(reference):
    assert reference.lakes
    assert np.min(reference.grid.at_node["soil__depth"]) >= 0
    assert not np.array_equal(
        reference.initial_elevation, reference.grid.at_node["topographic__elevation"]
    )
    assert reference.diagnostics["solid_budget_residual_m3"] == pytest.approx(0, abs=1e-6)
    water = reference.diagnostics["water"]
    assert water["budget_residual_m3"] == pytest.approx(0, abs=1e-5)
    expected_rain = len(reference.grid.core_nodes) * 64 / 365.25
    assert water["precipitation_m3"] == pytest.approx(expected_rain)
    assert water["boundary_outflow_m3"] >= 0


def test_lossless_export_and_existing_output_protection(reference, tmp_path):
    output = tmp_path / "map with spaces"
    export_result(reference, output)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["coordinates"]["shape_yx"] == [17, 17]
    with np.load(output / "fields.npz", allow_pickle=False) as fields:
        np.testing.assert_array_equal(
            fields["elevation_m"].ravel(), reference.grid.at_node["topographic__elevation"]
        )
        edges = fields["channel_edges"]
        assert edges.shape[1] == 2
        assert edges.size
        assert np.all(edges[:, 0] != edges[:, 1])
        assert edges.min() >= 0 and edges.max() < reference.grid.number_of_nodes
    for name, digest in manifest["sha256"].items():
        assert hashlib.sha256((output / name).read_bytes()).hexdigest() == digest
    with pytest.raises(FileExistsError):
        export_result(reference, output)


def test_seeded_evolution_is_repeatable(reference):
    again = simulate(reference.scenario)
    np.testing.assert_array_equal(
        reference.grid.at_node["topographic__elevation"],
        again.grid.at_node["topographic__elevation"],
    )
    assert reference.diagnostics == again.diagnostics


def test_excessive_bed_change_fails_instead_of_exporting(reference):
    scenario = replace(reference.scenario, max_step_bed_change_m=1e-12)
    with pytest.raises(RuntimeError, match="bed changed"):
        simulate(scenario)


def test_cascading_lakes_do_not_double_count_upstream_runoff():
    grid = RasterModelGrid((9, 9))
    bed = 10 * np.abs(grid.x_of_node - 4) + grid.y_of_node
    bed.reshape(9, 9)[:, 4] = [0, 1, 2, 0, 4, 0, 8, 7, 10]
    grid.add_field("topographic__elevation", bed, at="node")
    grid.set_closed_boundaries_at_grid_edges(True, True, True, True)
    grid.status_at_node[4] = grid.BC_NODE_IS_FIXED_VALUE
    router = FlowAccumulator(
        grid, flow_director="D8", depression_finder="DepressionFinderAndRouter"
    )
    router.run_one_step()
    lakes, budget = _route_lakes(
        grid, router, Scenario(size_m=8, spacing_m=1, evolution_steps=0, snapshot_days=1)
    )
    assert len(lakes) == 3
    assert sum(lake["downstream_lake"] >= 0 for lake in lakes) == 2
    assert budget["precipitation_m3"] == pytest.approx(49 / 365.25)
    assert budget["budget_residual_m3"] == pytest.approx(0, abs=1e-7)
    assert lakes[0]["outflow_m3"] > lakes[1]["outflow_m3"] > lakes[2]["outflow_m3"]


def test_local_hydraulic_solver_preserves_a_still_water_surface():
    grid = RasterModelGrid((9, 9), xy_spacing=2.0)
    bed = 0.005 * ((grid.x_of_node - 8) ** 2 + (grid.y_of_node - 8) ** 2)
    grid.add_field("topographic__elevation", bed, at="node")
    grid.add_field("surface_water__depth", 2.0 - bed, at="node")
    grid.set_closed_boundaries_at_grid_edges(True, True, True, True)
    flow = OverlandFlow(grid, h_init=0.0)
    initial = flow.h.copy()
    flow.run_one_step(60.0)
    np.testing.assert_allclose(flow.h, initial, rtol=0, atol=1e-12)
    np.testing.assert_allclose(grid.at_link["surface_water__discharge"], 0, atol=1e-12)


def test_local_hydraulic_solver_matches_uniform_manning_flow():
    grid = RasterModelGrid((5, 21), xy_spacing=2.0)
    slope, depth, roughness = 0.001, 1.0, 0.03
    grid.add_field("topographic__elevation", -slope * grid.x_of_node, at="node")
    grid.add_full("surface_water__depth", depth, at="node")
    grid.set_closed_boundaries_at_grid_edges(True, False, True, False)
    # theta=1 excludes boundary-neighbor smoothing from the analytical steady-state check.
    flow = OverlandFlow(grid, h_init=0.0, mannings_n=roughness, theta=1.0)
    expected = depth ** (5 / 3) * np.sqrt(slope) / roughness
    grid.at_link["surface_water__discharge"][grid.horizontal_links] = expected
    flow.run_one_step(60.0)
    np.testing.assert_allclose(flow.h[grid.core_nodes], depth, rtol=0, atol=1e-10)
    np.testing.assert_allclose(
        grid.at_link["surface_water__discharge"][grid.horizontal_links],
        expected, rtol=1e-10,
    )


def test_zero_rain_and_no_lake_does_not_invent_storage():
    result = simulate(
        Scenario(
            size_m=128, spacing_m=8, evolution_steps=1, evolution_step_years=1,
            inherited_basin_depth_m=0, roughness_m=0, precipitation_m_per_year=0,
            snapshot_days=1,
        )
    )
    assert result.lakes == []
    assert result.diagnostics["water"]["initial_storage_m3"] == 0
    assert result.diagnostics["water"]["precipitation_m3"] == 0
    assert result.diagnostics["water"]["boundary_outflow_m3"] == 0
    assert result.diagnostics["water"]["budget_residual_m3"] == 0


def test_generation_cli_publishes_bundle_and_rejects_reuse(reference, tmp_path):
    config = tmp_path / "scenario.json"
    config.write_text(json.dumps(reference.scenario.to_dict()), encoding="utf-8")
    output = tmp_path / "generated map"
    command = [
        sys.executable, "-m", "terrain_water.cli", "generate",
        "--config", str(config), "--output", str(output),
    ]
    first = subprocess.run(command, capture_output=True, text=True, check=True)
    assert json.loads(first.stdout)["output"] == str(output.resolve())
    assert (output / "preview.png").is_file()
    second = subprocess.run(command, capture_output=True, text=True)
    assert second.returncode != 0
    assert "Output already exists" in second.stderr


def test_portable_comparison_rejects_numerically_different_valid_bundles(reference, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    export_result(reference, a)
    export_result(reference, b)
    command = [
        sys.executable, str(Path(__file__).parents[1] / "tools" / "compare_bundles.py"),
        str(a), str(b),
    ]
    subprocess.run(command, capture_output=True, text=True, check=True)
    with np.load(b / "fields.npz", allow_pickle=False) as archive:
        fields = {name: archive[name] for name in archive.files}
    fields["elevation_m"][5, 5] += 0.1
    np.savez_compressed(b / "fields.npz", **fields)
    manifest_path = b / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sha256"]["fields.npz"] = hashlib.sha256((b / "fields.npz").read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode != 0
    assert "Cross-platform numerical divergence: elevation_m" in result.stderr
