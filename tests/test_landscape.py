import json

import numpy as np
import pytest

from terrain_water import landscape
from terrain_water.flood import fill_depressions
from terrain_water.godot_export import export_godot
from terrain_water.water import add_water, chains

SMALL = {"domain_size_m": 5600.0, "spacing_m": 80.0, "years": 100_000.0}


def test_fill_drains_hollows_toward_the_outlets_only():
    z = np.full((7, 7), 5.0)
    z[0, :] = 0
    z[3, 3] = 1
    outlet = np.zeros(z.shape, bool)
    outlet[0, :] = True
    filled = fill_depressions(z, outlet)
    assert filled[3, 3] > 5
    assert filled[6, 6] > filled[1, 6] > filled[0, 6] == 0
    assert np.array_equal(filled[outlet], z[outlet])


def test_mesh_cells_tile_the_domain_exactly():
    causes = landscape.Causes(**SMALL)
    mesh = landscape.build_mesh(np.random.default_rng(1), causes)
    side = 5600 / 80 + 1
    assert mesh.cell_area.sum() == pytest.approx((side * 80) ** 2)
    assert np.all(mesh.cell_area > 0)


def test_erosion_balances_uplift_at_steady_state():
    """Stream power predicts channel slope = uplift / (erodibility * area^0.5)."""
    causes = landscape.Causes(
        domain_size_m=5000, spacing_m=100, years=20_000_000, step_years=20_000,
        rock_variation=0, inherited_relief_m=0, diffusivity_m2_per_year=0, tilt=0,
    )
    mesh, z, area = landscape.evolve(3, causes)
    drop_rate = []
    for node in np.flatnonzero(~mesh.outlet):
        others = mesh.neighbors[node][mesh.neighbors[node] >= 0]
        slopes = (z[node] - z[others]) / mesh.distances[node][: len(others)]
        drop_rate.append(slopes.max() * causes.erodibility * area[node] ** 0.5)
    # A few nodes switch receiver on the last step, between two near-equal neighbors.
    assert np.mean(np.isclose(drop_rate, causes.uplift_m_per_year, rtol=0.001)) > 0.99
    assert area[mesh.outlet].sum() == pytest.approx(mesh.cell_area.sum())


def test_creep_moves_soil_without_creating_or_losing_it():
    causes = landscape.Causes(**SMALL)
    mesh = landscape.build_mesh(np.random.default_rng(1), causes)
    z = np.random.default_rng(2).uniform(0, 30, len(mesh.points))
    before, spread = float(z @ mesh.cell_area), z.std()
    landscape._creep(
        z, mesh.edges, mesh.face_over_distance, mesh.edge_length, mesh.cell_area,
        np.zeros(len(z), bool), 0.02, 0.7, 50_000.0, 100,
    )
    assert z @ mesh.cell_area == pytest.approx(before)
    assert z.std() < 0.8 * spread


def test_valley_fill_only_adds_ground_and_grades_the_rivers():
    causes = landscape.Causes(**SMALL, sediment_grade=0.03, sediment_river_area_m2=1e6)
    mesh, bedrock, area = landscape.evolve(3, causes)
    ground, _ = landscape.deposit(mesh, bedrock, area, causes)
    assert np.all(ground >= bedrock) and np.any(ground > bedrock + 1)
    inland = np.flatnonzero(~mesh.outlet)
    others = mesh.neighbors[inland]
    slopes = np.where(
        others >= 0,
        (ground[inland, None] - ground[others]) / np.maximum(mesh.distances[inland], 1),
        -np.inf,
    ).max(axis=1)
    assert np.all(slopes > 0)  # no closed hollows
    rivers = (ground[inland] > bedrock[inland] + 0.01) & (area[inland] >= 1e6)
    graded = 0.03 * (area[inland][rivers] / 1e6) ** -0.5
    assert np.median(slopes[rivers] / graded) == pytest.approx(1, abs=0.15)
    unfilled, _ = landscape.deposit(mesh, bedrock, area, landscape.Causes(sediment_grade=0))
    np.testing.assert_array_equal(unfilled, bedrock)


def test_map_is_cut_around_a_lake_wherever_the_valley_lies():
    causes = landscape.Causes(spacing_m=80)
    mesh = landscape.build_mesh(np.random.default_rng(1), causes)
    x, y = mesh.points.T
    ground = 0.01 * y + 0.1 * np.abs(x - 2600)  # one valley, well west of center
    receiver, area = landscape.drainage(mesh, ground)
    paths = chains(receiver, area, causes.stream_area_m2)
    origin, site = landscape.choose_window(1, causes, mesh, ground, area, paths)
    assert origin[0] < 2000 and site is not None
    assert np.all((site[0] >= 500) & (site[0] <= 3500))
    water = add_water(
        paths, mesh.points, area, landscape.crop(mesh, ground, causes, 8.0, origin), 8.0,
        origin, 0.5, causes.landslide_dam_height_m, 0, 0.035, np.random.default_rng(1), site,
    )
    assert water.lakes and np.linalg.norm(np.subtract(water.lakes[0]["dam_xy_m"], site[0])) < 40
    wet = np.argwhere(water.lake_id == 0)
    assert wet.min() > 0 and wet.max() < 500  # the whole lake is on the map
    assert np.all(np.abs(wet.mean(axis=0) * 8 - 2000) < 600)
    dry = landscape.Causes(spacing_m=80, landslide_dam_height_m=0)
    origin, site = landscape.choose_window(1, dry, mesh, ground, area, paths)
    assert np.all(origin == 2000) and site is None


def test_bundle_is_repeatable_seeded_and_protected(tmp_path):
    causes = landscape.Causes(**SMALL)
    first, again, other = (tmp_path / name for name in ("a", "b", "c"))
    report = landscape.generate_landscape(first, seed=5, causes=causes, spacing=8)
    landscape.generate_landscape(again, seed=5, causes=causes, spacing=8)
    landscape.generate_landscape(other, seed=6, causes=causes, spacing=8)
    maps = []
    for path in (first, again, other):
        with np.load(path / "fields.npz") as data:
            maps.append(data["elevation_m"])
            assert np.all(data["water_depth_m"] >= 0) and np.any(data["water_depth_m"] > 0)
    assert maps[0].shape == (501, 501) and np.isfinite(maps[0]).all()
    np.testing.assert_array_equal(maps[0], maps[1])
    assert not np.allclose(maps[0], maps[2])
    assert json.loads((first / "manifest.json").read_text())["causes"] == report["causes"]
    export_godot(first, tmp_path / "godot")
    with pytest.raises(FileExistsError):
        landscape.generate_landscape(first, seed=5, causes=causes, spacing=8)


def test_unknown_or_impossible_causes_fail(tmp_path):
    config = tmp_path / "causes.json"
    config.write_text('{"uplift": 1}')
    with pytest.raises(ValueError, match="Unknown"):
        landscape.load_causes(config)
    with pytest.raises(ValueError, match="domain_size_m"):
        landscape.Causes(domain_size_m=4000)
    with pytest.raises(ValueError, match="step_years"):
        landscape.Causes(step_years=0)
