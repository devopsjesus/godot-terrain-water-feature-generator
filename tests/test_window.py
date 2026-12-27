import json

import numpy as np

from terrain_water.window import River, choose_origin, export_window


def _bundle(root):
    """A gently tilted plain with one straight 10 m river along y = 240."""
    steps = np.arange(-96.0, 577.0, 16.0)
    points = np.column_stack([a.ravel() for a in np.meshgrid(steps, steps)])
    np.savez(root / "domain.npz", points_xy_m=points, elevation_m=40 + 0.004 * points[:, 0])
    nodes = np.arange(0.0, 481.0, 2.0)
    x, _ = np.meshgrid(nodes, nodes)
    np.savez(root / "fields.npz", elevation_m=0.004 * x, lake_id=np.full(x.shape, -1))
    along = np.arange(0.0, 481.0, 8.0)
    river = {
        "points_xy_m": np.column_stack((along, np.full_like(along, 240))).tolist(),
        "water_elevation_m": (0.004 * along - 0.3).tolist(),
        "width_m": [10.0] * len(along), "nominal_depth_m": [0.8] * len(along),
    }
    (root / "rivers.json").write_text(json.dumps([river]))
    (root / "lakes.json").write_text("[]")
    (root / "manifest.json").write_text(json.dumps({
        "bundle_type": "landscape", "seed": 1,
        "coordinates": {"spacing_m": 2.0, "map_origin_in_domain_m": [0, 0]},
    }))


def test_window_cuts_the_channel_at_half_metre_detail(tmp_path):
    _bundle(tmp_path)
    export_window(tmp_path, tmp_path / "window", size=64, roughness=0)

    ground = np.fromfile(tmp_path / "window" / "heights.f32", "<f4").reshape(129, 129)
    vertices = np.fromfile(tmp_path / "window" / "water_vertices.f32", "<f4").reshape(-1, 5)
    triangles = np.fromfile(tmp_path / "window" / "water_indices.u32", "<u4").reshape(-1, 3)
    level = np.median(vertices[:, 1])
    column = ground[:, 64]
    wet = column < level - 0.05
    assert 8.5 <= wet.sum() * 0.5 <= 10.5  # a 10 m channel, narrower just above the bed
    assert abs((level - column.min()) - 0.8) < 0.05
    bank = column[np.abs(np.arange(129) - np.argmin(column)) == 20]  # 10 m from midstream
    assert np.all(np.abs(bank - 3.0) < 0.6)
    assert vertices[:, [0, 2]].min() >= 0 and vertices[:, [0, 2]].max() <= 64
    np.testing.assert_allclose(np.abs(vertices[:, 3]), 1, atol=1e-5)  # flows along the river
    a, b, c = (vertices[triangles[:, i]][:, [0, 2]] for i in range(3))
    turn = (b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0]
    assert np.all(turn > 0)  # clockwise from above, as Godot draws


def test_window_stays_clear_of_the_lake():
    along = np.arange(0.0, 480.0, 0.5)
    rivers = [
        River(np.column_stack((along, np.full_like(along, y))), along,
              np.full_like(along, width), along)
        for y, width in ((100, 30.0), (380, 8.0))
    ]
    lake = np.zeros((241, 241), dtype=bool)
    lake[:120] = True  # covers the wider river

    origin = choose_origin(rivers, np.zeros(lake.shape), 2.0, lake, 96)

    assert origin[1] >= 240
    assert origin[1] <= 380 <= origin[1] + 96


def test_window_shows_the_lake_and_its_dam(tmp_path):
    _bundle(tmp_path)
    # A slide at x = 320 holds a lake around the river, over the plain at 40 m.
    nodes = np.arange(0.0, 481.0, 2.0)
    x, y = np.meshgrid(nodes, nodes)
    plain = 0.004 * x
    across = np.abs(y - 240) < 40
    lake = across & (x > 240) & (x < 312)
    slide = across & (x >= 312) & (x <= 328)
    ground = np.where(slide, 6.0, np.where(lake, plain - 2.0, plain))
    np.savez(tmp_path / "fields.npz", elevation_m=ground, lake_id=np.where(lake, 0, -1))
    (tmp_path / "lakes.json").write_text(json.dumps([{"stage_m": 3.0, "dam_xy_m": [320, 240]}]))
    river = json.loads((tmp_path / "rivers.json").read_text())[0]
    along = np.arange(0.0, 249.0, 8.0)
    river.update({
        "points_xy_m": np.column_stack((along, np.full_like(along, 240))).tolist(),
        "water_elevation_m": [3.0] * len(along), "width_m": [10.0] * len(along),
        "nominal_depth_m": [0.8] * len(along), "end_lake_id": 0,
    })
    (tmp_path / "rivers.json").write_text(json.dumps([river]))

    report = export_window(tmp_path, tmp_path / "window", size=160, roughness=0, feature="lake")

    heights = np.fromfile(tmp_path / "window" / "heights.f32", "<f4").reshape(321, 321)
    vertices = np.fromfile(tmp_path / "window" / "water_vertices.f32", "<f4").reshape(-1, 5)
    def at(x, y):
        column, row = np.round((np.array([x, y]) - report["origin_in_map_m"]) * 2).astype(int)
        return heights[row, column]

    drifting = np.linalg.norm(vertices[:, 3:], axis=1) < 0.5
    assert drifting.any()
    surface = vertices[drifting, 1]
    assert np.ptp(surface) < 1e-5
    assert abs(at(320, 240) - surface[0] - (6.0 - 3.0)) < 0.1  # the slide stands in the valley
    assert np.percentile(heights[heights > surface[0]], 1) >= 2.9  # no dry ground drawn as earth
    assert report["diagnostics"]["lake_fraction"] > 0.12


def test_inflow_runs_into_the_lake_without_a_sill(tmp_path):
    _bundle(tmp_path)
    nodes = np.arange(0.0, 481.0, 2.0)
    x, y = np.meshgrid(nodes, nodes)
    across = np.abs(y - 240) < 40
    lake = across & (x > 240) & (x < 312)
    # Ground just under the lake's surface, right where the river stops.
    sill = across & (x >= 248) & (x <= 256)
    np.savez(tmp_path / "fields.npz", elevation_m=np.where(sill, 2.98, 0.004 * x),
             lake_id=np.where(lake, 0, -1))
    (tmp_path / "lakes.json").write_text(json.dumps([{"stage_m": 3.0, "dam_xy_m": [320, 240]}]))
    river = json.loads((tmp_path / "rivers.json").read_text())[0]
    along = np.arange(0.0, 249.0, 8.0)
    river.update({
        "points_xy_m": np.column_stack((along, np.full_like(along, 240))).tolist(),
        "water_elevation_m": [3.0] * len(along), "width_m": [6.0] * len(along),
        "nominal_depth_m": [0.5] * len(along), "end_lake_id": 0,
    })
    (tmp_path / "rivers.json").write_text(json.dumps([river]))

    report = export_window(tmp_path, tmp_path / "window", size=160, roughness=0, feature="lake")

    heights = np.fromfile(tmp_path / "window" / "heights.f32", "<f4").reshape(321, 321)
    vertices = np.fromfile(tmp_path / "window" / "water_vertices.f32", "<f4").reshape(-1, 5)
    surface = np.median(vertices[:, 1])
    start, row = np.round((np.array([240, 240]) - report["origin_in_map_m"]) * 2).astype(int)
    assert np.all(surface - heights[row, start:start + 2 * 20] > 0.3)


def test_window_frames_a_junction():
    def river(start, end, width, downstream=-1):
        xy = np.linspace(start, end, 601)
        return River(xy, np.zeros(601), np.full(601, width), np.ones(601), downstream)

    rivers = [
        river((300, 300), (480, 300), 14.0),
        river((100, 300), (300, 300), 10.0, 0),
        river((300, 80), (300, 300), 8.0, 0),
        river((0, 40), (480, 40), 40.0),  # more river, but no junction
    ]
    flat = np.zeros((241, 241))

    origin = choose_origin(rivers, flat, 2.0, flat.astype(bool), 96, "junction")

    assert np.all((origin < 300) & (origin + 96 > 300))
