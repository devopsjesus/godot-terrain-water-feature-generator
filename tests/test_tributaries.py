import numpy as np
import pytest

from terrain_water.tributaries import (
    _intersects,
    _paths,
    carve_tributaries,
    network_water_fields,
)


def drainage():
    xy = np.array([[30, 80], [30, 60], [50, 80], [40, 40], [40, 20], [40, 1]], dtype=float)
    receiver = np.array([1, 3, 3, 4, 5, 5])
    area = np.array([300000, 310000, 300000, 620000, 630000, 640000])
    core = np.array([True] * 5 + [False])
    fixed = ~core
    z = np.array([4, 3, 4, 2, 1, 0], dtype=float)
    river = np.array([[0, 0, 0], [25, 0, 0], [75, 0, 0], [100, 0, 0]], dtype=float)
    return receiver, area, core, fixed, xy, z, river


def test_drainage_paths_split_at_confluences_with_exact_mainstem_joins():
    features, roots = _paths(*drainage(), 250000)
    assert roots == 1
    assert len(features) == 5
    starts = {f["source_start_node"]: f for f in features}
    for feature in features:
        assert np.all(np.diff(feature["water_elevation_m"]) <= 0)
        end = feature["source_end_node"]
        if end in starts:
            downstream = starts[end]
            assert feature["points_xy_m"][-1] == downstream["points_xy_m"][0]
            assert feature["water_elevation_m"][-1] == downstream["water_elevation_m"][0]
            assert feature["downstream_reach"] == downstream["id"]
    mouth = next(f for f in features if f["source_end_node"] == 5)
    assert mouth["points_xy_m"][-1] == [40, 0]
    assert mouth["nominal_depth_m"][-1] == pytest.approx(1.2)
    assert sum(f["source_end_node"] == 3 for f in features) == 2


def test_extraction_rejects_uphill_guides_instead_of_flattening_them():
    args = list(drainage())
    args[5][3] = 5
    with pytest.raises(RuntimeError, match="Uphill tributary"):
        _paths(*args, 250000)


def test_subgrid_carving_connects_y_network_without_raising_terrain():
    features, _ = _paths(*drainage(), 250000)
    bed = np.full((51, 51), 5.0)
    water, active = carve_tributaries(bed, features, 2)
    assert np.all(bed <= 5)
    assert active.any()
    # This fixture has no reconstructed main belt; validate its two tributary arms and trunk.
    branches = [f for f in features if any(np.asarray(f["water_elevation_m"]) > 0)]
    arrays = network_water_fields(bed, water, branches, 2)
    assert np.all(arrays["water_depth_m"] >= 0)
    assert arrays["water_depth_m"][40, 15] > 0
    assert arrays["water_depth_m"][40, 25] > 0
    assert arrays["water_depth_m"][0, 20] > 0


def test_wet_component_alone_does_not_hide_a_dry_reach():
    bed = np.zeros((5, 5))
    water = bed.copy()
    water[0, :] = 1
    feature = {"id": 9, "points_xy_m": [[0, 4], [4, 4]]}
    with pytest.raises(RuntimeError, match="Dry gap.*9"):
        network_water_fields(bed, water, [feature], 1)


def test_crossing_guard_distinguishes_crossings_from_shared_junctions():
    a = {"xy": np.array([[0., 0.], [1., 1.]]), "start_node": 0, "end_node": 1}
    b = {"xy": np.array([[0., 1.], [1., 0.]]), "start_node": 2, "end_node": 3}
    assert _intersects([a, b])
    b = {"xy": np.array([[1., 1.], [2., 0.]]), "start_node": 1, "end_node": 3}
    assert not _intersects([a, b])
    b = {"xy": np.array([[0.5, 0.5], [2., 2.]]), "start_node": 2, "end_node": 3}
    assert _intersects([a, b])
    b = {"xy": np.array([[1., 1.], [2., 2.]]), "start_node": 2, "end_node": 3}
    assert _intersects([a, b])
