"""Real native-extension checks, not a validation of a coupled landscape model."""

import json
import subprocess
import sys

import numpy as np
import richdem
from landlab import RasterModelGrid
from landlab.components import FlowAccumulator, LakeMapperBarnes


def test_native_routing_conserves_uniform_runoff():
    grid = RasterModelGrid((7, 7), xy_spacing=8.0)
    grid.add_field("topographic__elevation", grid.x_of_node + grid.y_of_node, at="node")
    grid.at_node["water__unit_flux_in"] = np.full(grid.number_of_nodes, 0.002)
    FlowAccumulator(grid, flow_director="D8").run_one_step()

    expected_area = len(grid.core_nodes) * 8.0**2
    np.testing.assert_allclose(
        grid.at_node["drainage_area"][grid.boundary_nodes].sum(), expected_area
    )
    np.testing.assert_allclose(
        grid.at_node["surface_water__discharge"][grid.boundary_nodes].sum(),
        expected_area * 0.002,
    )


def test_lake_routing_does_not_destroy_basin_bathymetry():
    grid = RasterModelGrid((5, 5))
    bed = np.full(grid.number_of_nodes, 5.0)
    bed[grid.core_nodes] = 1.0
    grid.add_field("topographic__elevation", bed.copy(), at="node")
    grid.add_field("routing__elevation", bed.copy(), at="node")
    FlowAccumulator(grid, flow_director="D8").run_one_step()
    mapper = LakeMapperBarnes(
        grid,
        surface="topographic__elevation",
        fill_surface="routing__elevation",
        method="D8",
        fill_flat=True,
    )
    mapper.run_one_step()
    np.testing.assert_array_equal(grid.at_node["topographic__elevation"], bed)
    np.testing.assert_allclose(grid.at_node["routing__elevation"][grid.core_nodes], 5.0)


def test_richdem_native_depression_filling():
    bed = np.array([[5, 5, 5], [5, 0, 5], [5, 5, 5]], dtype=np.float64)
    terrain = richdem.rdarray(bed, no_data=-9999)
    filled = richdem.fill_depressions(terrain)
    np.testing.assert_allclose(filled, 5.0)


def test_doctor_command_runs_outside_project_directory(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "terrain_water.cli", "doctor"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=True,
    )
    report = json.loads(result.stdout)
    assert report["landlab"] == "2.12.0"
    assert report["meanderpy"] == "0.2.0"
    assert report["native_flow_routing"] == "passed"
