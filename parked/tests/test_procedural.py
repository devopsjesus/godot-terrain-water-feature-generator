import hashlib
import json
import subprocess
import sys
from dataclasses import replace

import numpy as np
import pytest

from terrain_water.godot_export import export_godot
from terrain_water.procedural import (
    RiverStyle,
    _confine_widths,
    _intersects,
    _join_widths,
    _load,
    _paths,
    _place_meanders,
    _round_confluences,
    _shape,
    generate_rivers,
)


@pytest.fixture
def regional(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    y, x = np.indices((65, 65))
    bed = 0.005 * y * 8 + 0.0002 * ((x - 32) * 8) ** 2
    lake = (x - 32) ** 2 + (y - 32) ** 2 <= 25
    bed[lake] -= 3
    lake_id = np.where(lake, 0, -1).astype("<i8")
    stage = np.where(lake, 1.7, bed)
    status = np.zeros_like(lake_id)
    status[[0, -1], :] = 1
    status[:, [0, -1]] = 1
    edges = [(row * 65 + 32, (row - 1) * 65 + 32) for row in range(60, 0, -1)
             if not lake[row, 32]]
    branch = [(row, 76 - row) for row in range(60, 47, -1)]
    branch += [(48, col) for col in range(29, 33)]
    edges += [(a[0] * 65 + a[1], b[0] * 65 + b[1]) for a, b in zip(
        branch[:-1], branch[1:], strict=True,
    )]
    np.savez_compressed(
        source / "fields.npz", elevation_m=bed, lake_id=lake_id,
        lake_water_elevation_m=stage, node_status=status,
        drainage_area_m2=np.full_like(bed, 150000),
        channel_edges=np.array(edges, dtype="<i8"),
    )
    (source / "lakes.json").write_text(json.dumps([{
        "id": 0, "outlet_node": 26 * 65 + 32, "stage_m": 1.7,
    }]), encoding="utf-8")
    manifest = {
        "schema_version": 1,
        "coordinates": {
            "sample_location": "nodes", "origin": [0.0, 0.0], "units": "m",
            "spacing_m": 8.0, "shape_yx": [65, 65],
        },
        "sha256": {name: hashlib.sha256((source / name).read_bytes()).hexdigest()
                   for name in ("fields.npz", "lakes.json")},
    }
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return source


def test_connected_paths_preserve_junctions_lake_stages_and_repeatability(regional):
    _, arrays, lakes, _ = _load(regional)
    style = RiverStyle()
    reaches, diagnostics = _paths(arrays, lakes, 8, style)
    again, repeated = _paths(arrays, lakes, 8, style)
    assert diagnostics == repeated
    assert not _intersects(reaches)
    assert any(r["start_lake_id"] == 0 for r in reaches)
    assert any(r["end_lake_id"] == 0 for r in reaches)
    anchors = {}
    for r, other in zip(reaches, again, strict=True):
        np.testing.assert_array_equal(r["xy"], other["xy"])
        assert np.all(np.diff(r["water"]) <= 1e-8)
        for node, i, lake_id in (
            (r["start_node"], 0, r["start_lake_id"]),
            (r["end_node"], -1, r["end_lake_id"]),
        ):
            expected = np.array([node % 65, node // 65]) * 8
            np.testing.assert_allclose(r["xy"][i], expected, atol=1e-10)
            anchor = (*r["xy"][i], r["water"][i], r["width"][i], r["depth"][i])
            if node in anchors:
                np.testing.assert_allclose(anchor, anchors[node], atol=1e-10)
            anchors[node] = anchor
            if lake_id >= 0:
                assert r["water"][i] == pytest.approx(1.7)
    changed, _ = _paths(arrays, lakes, 8, replace(style, seed=5))
    assert any(not np.array_equal(a["xy"], b["xy"]) for a, b in zip(
        reaches, changed, strict=True,
    ))


def test_shaping_makes_beds_banks_and_bars_without_altering_lakes(regional):
    _, original, lakes, _ = _load(regional)
    style = RiverStyle()
    paths, _ = _paths(original, lakes, 8, style)
    arrays = _shape(original, paths, 8, style)
    for array in arrays.values():
        assert array.shape == (257, 257)
        assert np.isfinite(array).all()
    lake = arrays["lake_id"] >= 0
    np.testing.assert_array_equal(arrays["elevation_m"][lake], arrays["source_elevation_m"][lake])
    np.testing.assert_allclose(
        arrays["water_elevation_m"][lake & (arrays["water_depth_m"] > 0)], 1.7,
    )
    assert np.all(arrays["water_depth_m"] >= 0)
    assert np.count_nonzero((arrays["water_depth_m"] > 0) & ~lake) > 100
    assert arrays["point_bar_height_m"].max() > 0.05
    delta = arrays["elevation_m"] - arrays["source_elevation_m"]
    assert delta.min() < -0.5
    assert delta.max() > 0.05
    outside = arrays["channel_mask"] == 0
    assert np.all(arrays["elevation_m"][outside] >= arrays["source_elevation_m"][outside])
    untouched = (arrays["bank_blend_weight"] == 0) & (arrays["channel_mask"] == 0)
    np.testing.assert_array_equal(
        arrays["elevation_m"][untouched], arrays["source_elevation_m"][untouched],
    )


def test_lake_mouth_flare_preserves_anchors_and_stays_near_lake_level(regional):
    _, original, lakes, _ = _load(regional)
    style = RiverStyle(floodplain_widths=3)
    baseline, _ = _paths(original, lakes, 8, style)
    mouths, _ = _paths(original, lakes, 8, replace(style, lake_mouth_widths=3))
    for before, after in zip(baseline, mouths, strict=True):
        np.testing.assert_array_equal(before["xy"], after["xy"])
        np.testing.assert_array_equal(before["water"], after["water"])
        if after["end_lake_id"] < 0:
            np.testing.assert_array_equal(before["width"], after["width"])
            continue
        assert after["width"][-1] > before["width"][-1]
        assert after["width"][-1] <= 1.45 * before["width"][-1]
        incompatible = after["water"] > after["water"][-1] + style.bank_freeboard_m / 4
        np.testing.assert_array_equal(before["width"][incompatible], after["width"][incompatible])
        distance = np.linalg.norm(np.diff(after["xy"], axis=0), axis=1)
        assert np.all(np.abs(np.diff(after["width"])) <= 0.1 * distance + 1e-8)


def test_lake_apron_is_local_cut_only_and_preserves_stage_and_deep_basin():
    y, x = np.indices((81, 81), dtype=float)
    lake = y < 40
    bed = np.where(lake, -0.1 - (40 - y) * 0.01, 1.0)
    bed[:10] = -4
    original = {
        "elevation_m": bed, "lake_id": np.where(lake, 0, -1),
        "lake_water_elevation_m": np.zeros_like(bed),
    }
    xy = np.column_stack((np.full(32, 40.), np.linspace(70, 39, 32)))
    reach = {
        "id": 0, "xy": xy, "width": np.full(32, 12.), "depth": np.full(32, 1.2),
        "water": np.zeros(32), "bend": np.zeros(32), "end_lake_id": 0,
    }
    style = RiverStyle(spacing_m=1, floodplain_widths=3)
    before = _shape(original, [reach], 1, style)
    after = _shape(original, [reach], 1, replace(style, lake_mouth_widths=3))
    changed = after["elevation_m"] != before["elevation_m"]
    assert changed.any()
    assert after["elevation_m"][39, 40] == pytest.approx(-1.2)
    assert abs(after["elevation_m"][40, 40] - after["elevation_m"][39, 40]) < 0.1
    assert np.all(lake[changed])
    assert np.all(after["elevation_m"] <= before["elevation_m"])
    assert np.all(np.hypot(x[changed] - 40, y[changed] - 39) < 24)
    np.testing.assert_array_equal(after["elevation_m"][:10], bed[:10])
    np.testing.assert_array_equal(after["water_elevation_m"][lake], np.zeros(lake.sum()))
    assert np.all(after["water_depth_m"][changed] > 0)
    other = {**reach, "id": 1, "xy": xy + [8, 0], "depth": np.full(32, 0.8)}
    together = _shape(original, [reach, other], 1, replace(style, lake_mouth_widths=3))
    reordered = _shape(original, [other, reach], 1, replace(style, lake_mouth_widths=3))
    np.testing.assert_array_equal(together["elevation_m"], reordered["elevation_m"])


def test_lake_mouth_flare_respects_maximum_width_and_valley_clearance(regional):
    _, original, lakes, _ = _load(regional)
    style = RiverStyle(floodplain_widths=3, lake_mouth_widths=3, maximum_width_m=16)
    reaches, _ = _paths(original, lakes, 8, style)
    inlet = next(r for r in reaches if r["end_lake_id"] >= 0)
    assert inlet["width"][-1] <= 16
    tight = {**original, "elevation_m": original["elevation_m"].copy()}
    # A high side wall blocks flaring, without moving the fixed drainage anchors.
    tight["elevation_m"][:, 33:] += 30
    confined, _ = _paths(tight, lakes, 8, style)
    narrowed = next(r for r in confined if r["end_node"] == inlet["end_node"])
    assert narrowed["width"][-1] < inlet["width"][-1]


@pytest.mark.parametrize("kwargs", [
    {"lake_mouth_widths": -1},
    {"lake_mouth_widths": 0.5, "floodplain_widths": 3},
    {"lake_mouth_widths": 5, "floodplain_widths": 3},
    {"lake_mouth_widths": 3},
])
def test_lake_mouth_style_rejects_unbounded_or_legacy_use(kwargs):
    with pytest.raises(ValueError, match="lake_mouth_widths"):
        RiverStyle(**kwargs)


def test_bundle_cli_provenance_and_overwrite_protection(regional, tmp_path):
    output = tmp_path / "river map"
    before = (regional / "fields.npz").read_bytes()
    command = [
        sys.executable, "-m", "terrain_water.cli", "rivers",
        "--source", str(regional), "--output", str(output),
    ]
    first = subprocess.run(command, capture_output=True, text=True, check=True)
    assert json.loads(first.stdout)["validation_status"] == "procedural_not_physically_validated"
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source_manifest_sha256"] == hashlib.sha256(
        (regional / "manifest.json").read_bytes(),
    ).hexdigest()
    for name, digest in manifest["sha256"].items():
        assert hashlib.sha256((output / name).read_bytes()).hexdigest() == digest
    features = json.loads((output / "rivers.json").read_text(encoding="utf-8"))
    assert any(r["downstream_reach"] >= 0 for r in features)
    assert (regional / "fields.npz").read_bytes() == before
    assert (output / "detail.png").is_file()
    snapshot = (output / "manifest.json").read_bytes()
    second = subprocess.run(command, capture_output=True, text=True)
    assert second.returncode != 0
    assert "Output already exists" in second.stderr
    assert (output / "manifest.json").read_bytes() == snapshot


def test_corrupt_source_and_invalid_graph_fail_without_publication(regional, tmp_path):
    _, arrays, lakes, _ = _load(regional)
    original = arrays["channel_edges"].copy()
    arrays["channel_edges"] = np.array([[10, 11], [11, 10]])
    with pytest.raises(ValueError, match="cycle"):
        _paths(arrays, lakes, 8, RiverStyle())
    arrays["channel_edges"] = original[:-1]
    with pytest.raises(ValueError, match="inland"):
        _paths(arrays, lakes, 8, RiverStyle())
    with (regional / "fields.npz").open("ab") as stream:
        stream.write(b"corruption")
    output = tmp_path / "failed"
    with pytest.raises(ValueError, match="checksum"):
        generate_rivers(regional, RiverStyle(), output)
    assert not output.exists()


def test_godot_export_preserves_heights_river_coordinates_and_lake_levels(regional, tmp_path):
    source = tmp_path / "procedural"
    generate_rivers(regional, RiverStyle(), source)
    original_manifest = (source / "manifest.json").read_bytes()
    output = tmp_path / "godot"
    report = export_godot(source, output)
    with np.load(source / "fields.npz") as arrays:
        bed = arrays["elevation_m"]
        water = arrays["water_elevation_m"]
        lake_id = arrays["lake_id"]
    shape = report["coordinates"]["shape_yx"]
    heights = np.fromfile(output / "terrain.f32", dtype="<f4").reshape(shape)
    np.testing.assert_allclose(heights[:bed.shape[0], :bed.shape[1]], bed, atol=1e-6, rtol=0)
    np.testing.assert_array_equal(
        heights[-1, :bed.shape[1]], heights[bed.shape[0] - 1, :bed.shape[1]],
    )
    assert report["diagnostics"]["maximum_float32_height_error_m"] < 0.001
    before = json.loads((source / "rivers.json").read_text())
    after = json.loads((output / "rivers.json").read_text())
    for old, new in zip(before, after, strict=True):
        points = np.array(new["points_xyz_m"])
        np.testing.assert_array_equal(points[:, [0, 2]], old["points_xy_m"])
        np.testing.assert_array_equal(points[:, 1], old["water_elevation_m"])
        assert new["full_width_m"] == old["width_m"]
        assert new["downstream_reach"] == old["downstream_reach"]
    vertices = np.fromfile(output / "lake_vertices.f32", dtype="<f4").reshape(-1, 3)
    indices = np.fromfile(output / "lake_indices.u32", dtype="<u4").reshape(-1, 3)
    assert len(indices) > 100
    assert indices.max() < len(vertices)
    x, y = np.rint(vertices[:, [0, 2]].T / 2).astype(int)
    assert np.all(lake_id[y, x] >= 0)
    np.testing.assert_allclose(vertices[:, 1], water[y, x], atol=1e-6, rtol=0)
    for name, digest in report["sha256"].items():
        assert hashlib.sha256((output / name).read_bytes()).hexdigest() == digest
    assert (source / "manifest.json").read_bytes() == original_manifest
    with pytest.raises(FileExistsError, match="already exists"):
        export_godot(source, output)
    assert export_godot(source, tmp_path / "repeated") == report


@pytest.mark.parametrize("corruption", ["checksum", "nonfinite"])
def test_godot_export_rejects_bad_source_without_publishing(regional, tmp_path, corruption):
    source = tmp_path / "procedural"
    generate_rivers(regional, RiverStyle(), source)
    if corruption == "checksum":
        with (source / "fields.npz").open("ab") as stream:
            stream.write(b"broken")
    else:
        with np.load(source / "fields.npz") as archive:
            arrays = {name: archive[name] for name in archive.files}
        arrays["elevation_m"][0, 0] = np.nan
        np.savez_compressed(source / "fields.npz", **arrays)
        manifest = json.loads((source / "manifest.json").read_text())
        manifest["sha256"]["fields.npz"] = hashlib.sha256(
            (source / "fields.npz").read_bytes(),
        ).hexdigest()
        (source / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="checksum|Invalid terrain"):
        export_godot(source, tmp_path / "bad export")
    assert not (tmp_path / "bad export").exists()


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


def junction_paths():
    paths = [
        np.column_stack((np.full(29, 32.), np.linspace(60, 32, 29))),
        np.column_stack((np.linspace(60, 32, 29), np.full(29, 32.))),
        np.column_stack((np.full(29, 32.), np.linspace(32, 4, 29))),
    ]
    return [
        {"id": i, "xy": p, "base_xy": p.copy(), "width": np.full(len(p), 8.),
         "start_node": (10, 11, 12)[i], "end_node": (12, 12, 13)[i],
         "upstream_area_m2": (1e6, 1e5, 1.1e6)[i]}
        for i, p in enumerate(paths)
    ]


def test_right_angle_confluence_is_rounded_with_shared_anchor_and_local_support():
    reaches = junction_paths()
    before = [r["xy"].copy() for r in reaches]
    arrays = {"elevation_m": np.zeros((65, 65)), "lake_id": np.full((65, 65), -1)}
    diagnostics = _round_confluences(reaches, arrays, 1, RiverStyle())
    record = diagnostics["confluences"][0]
    assert record["before_angles_deg"][1] == pytest.approx(90)
    assert 20 < record["after_angles_deg"][1] < 60
    assert diagnostics["rounded_confluences"] == 1
    assert not _intersects(reaches)
    for i, r in enumerate(reaches):
        np.testing.assert_array_equal(r["xy"][[0, -1]], before[i][[0, -1]])
        section = np.s_[:16] if i < 2 else np.s_[13:]
        np.testing.assert_array_equal(r["xy"][section], before[i][section])
    incoming = reaches[1]["xy"][-1] - reaches[1]["xy"][-2]
    outgoing = reaches[2]["xy"][1] - reaches[2]["xy"][0]
    angle = np.degrees(np.arccos(incoming @ outgoing / (
        np.linalg.norm(incoming) * np.linalg.norm(outgoing)
    )))
    assert angle < 60
    for r in reaches:
        r["depth"] = np.full(len(r["xy"]), 1.2)
        r["water"] = np.zeros(len(r["xy"]))
        r["bend"] = np.zeros(len(r["xy"]))
    original = _shape(arrays, reaches, 1, RiverStyle(spacing_m=1))
    reaches[2]["confluence_strength"] = 0
    unblended = _shape(arrays, reaches, 1, RiverStyle(spacing_m=1))
    changed = np.abs(original["elevation_m"] - unblended["elevation_m"]) > 1e-8
    assert changed.sum() > 20
    assert original["water_depth_m"][32, 32] > 0.5
    y, x = np.indices(changed.shape)
    assert np.all(np.hypot(x[changed] - 32, y[changed] - 32) < 16)


@pytest.mark.parametrize("barrier", ["lake", "valley", "crossing"])
def test_confluence_rounding_does_not_override_lake_or_crossing_constraints(barrier):
    reaches = junction_paths()
    y, x = np.indices((257, 257)) / 4
    arrays = {"elevation_m": np.zeros_like(x), "lake_id": np.full(x.shape, -1)}
    if barrier == "lake":
        arrays["lake_id"][(x > 32) & (y > 32)] = 0
    elif barrier == "valley":
        arrays["elevation_m"][(x > 32) & (y > 32)] = 100
    else:
        p = np.array([[32.01, 32.1], [63., 32.1]])
        reaches.append({
            "id": 3, "xy": p, "base_xy": p.copy(), "width": np.full(2, 8.),
            "start_node": 20, "end_node": 21, "upstream_area_m2": 1e5,
        })
    before = [r["xy"].copy() for r in reaches]
    diagnostics = _round_confluences(reaches, arrays, 0.25, RiverStyle())
    assert diagnostics["constrained_confluences"] == 1
    assert diagnostics["rounded_confluences"] == 0
    assert not _intersects(reaches)
    for r, old in zip(reaches, before, strict=True):
        np.testing.assert_array_equal(r["xy"], old)


def test_confinement_propagates_through_short_reaches_without_junction_steps():
    reaches = [
        {"xy": np.array([[0., 0.], [1., 0.]]), "start_node": 0, "end_node": 1,
         "width": np.array([30., 30.])},
        {"xy": np.array([[1., 0.], [2., 0.]]), "start_node": 1, "end_node": 2,
         "width": np.array([30., 8.])},
        {"xy": np.array([[1., 1.], [1., 0.]]), "start_node": 3, "end_node": 1,
         "width": np.array([30., 30.])},
    ]
    _join_widths(reaches, RiverStyle())
    assert reaches[0]["width"][-1] == pytest.approx(reaches[1]["width"][0])
    assert reaches[0]["width"][-1] == pytest.approx(reaches[2]["width"][-1])
    assert reaches[0]["depth"][-1] == pytest.approx(reaches[1]["depth"][0])
    assert reaches[0]["width"][0] == pytest.approx(8.2)


def test_broad_confinement_uses_continuous_clearance_and_stops_at_inner_barriers():
    y, x = np.indices((129, 129))
    terrain = (0.04 + 0.001 * y) * np.abs(x - 64)
    xy = np.array([[64., 20.], [64., 40.], [64., 60.]])
    widths = _confine_widths(
        xy, np.full(3, 60.), np.full(3, -0.35), terrain, 1,
        RiverStyle(floodplain_widths=3),
    )
    np.testing.assert_allclose(widths, [60, 50, 40], atol=0.001)
    terrain[:] = 0
    terrain[:, 72:75] = 3
    widths = _confine_widths(
        xy, np.full(3, 60.), np.full(3, -0.35), terrain, 1,
        RiverStyle(floodplain_widths=3),
    )
    np.testing.assert_allclose(widths, 2 * (7 + 2 / 3), atol=0.001)


def test_broad_width_transitions_respect_local_clearance_without_steps():
    x = np.array([0., 10., 30., 35., 100.])
    ceilings = np.array([30., 30., 8., 30., 30.])
    reach = {
        "xy": np.column_stack((x, np.zeros(5))), "start_node": 0, "end_node": 1,
        "width": ceilings.copy(),
    }
    _join_widths([reach], RiverStyle(floodplain_widths=3))
    assert np.all(reach["width"] <= ceilings)
    np.testing.assert_allclose(reach["width"], [11, 10, 8, 8.5, 15])
    assert np.all(np.abs(np.diff(reach["width"])) <= 0.1 * np.diff(x) + 1e-10)


@pytest.mark.parametrize("floodplain_widths", [0, 3])
def test_steep_valley_confines_width_instead_of_excavating_wide_hillsides(
    regional, floodplain_widths,
):
    _, arrays, _, _ = _load(regional)
    y, x = np.indices(arrays["elevation_m"].shape)
    arrays["elevation_m"] = 0.01 * y * 8 + 5 * np.abs(x - 32)
    arrays["lake_id"][:] = -1
    arrays["channel_edges"] = np.array([
        [row * 65 + 32, (row - 1) * 65 + 32] for row in range(60, 0, -1)
    ])
    style = RiverStyle(reference_width_m=24, floodplain_widths=floodplain_widths)
    reaches, diagnostics = _paths(arrays, [], 8, style)
    assert diagnostics["valley_confined_samples"] > 0
    assert all(np.all(r["width"] >= 4 * style.spacing_m) for r in reaches)
    assert any(np.min(r["width"]) < style.reference_width_m for r in reaches)


def test_safe_corner_smoothing_survives_rejected_meander_amplitude(monkeypatch):
    shape = (65, 65)
    points = [(row, 32) for row in range(60, 31, -1)]
    points += [(32, col) for col in range(33, 65)]
    nodes = np.array([row * 65 + col for row, col in points])
    status = np.zeros(shape, dtype=int)
    status[:, -1] = 1
    arrays = {
        "elevation_m": np.zeros(shape), "drainage_area_m2": np.full(shape, 150000.),
        "lake_id": np.full(shape, -1), "node_status": status,
        "channel_edges": np.column_stack((nodes[:-1], nodes[1:])),
    }

    def narrow_corridor(xy, base, arrays, dx, style):
        return np.max(np.linalg.norm(xy - base, axis=1)) <= 1

    monkeypatch.setattr("terrain_water.procedural._fits_corridor", narrow_corridor)
    reaches, _ = _paths(
        arrays, [], 8, RiverStyle(meander_widths=2, floodplain_widths=3),
    )
    displacement = np.linalg.norm(reaches[0]["xy"] - reaches[0]["base_xy"], axis=1)
    assert 0.1 < displacement.max() <= 1
    np.testing.assert_array_equal(
        reaches[0]["xy"][[0, -1]], reaches[0]["base_xy"][[0, -1]],
    )


def test_confined_valley_reduces_bends_instead_of_squeezing_the_channel(regional):
    _, arrays, _, _ = _load(regional)
    y, x = np.indices(arrays["elevation_m"].shape)
    arrays["elevation_m"] = 0.05 * ((x - 32) * 8) ** 2
    arrays["lake_id"][:] = -1
    arrays["channel_edges"] = np.array([
        [row * 65 + 32, (row - 1) * 65 + 32] for row in range(60, 0, -1)
    ])
    reaches, _ = _paths(
        arrays, [], 8,
        RiverStyle(reference_width_m=24, meander_widths=2, floodplain_widths=3),
    )
    reach = reaches[0]
    np.testing.assert_allclose(reach["xy"][:, 0], 256, atol=1e-8)
    np.testing.assert_allclose(reach["width"], 10, atol=0.001)


def test_broader_style_increases_valley_scale_bends_without_crossings():
    y, x = np.indices((129, 129))
    bed = 0.002 * y * 8 + 0.00003 * ((x - 64) * 8) ** 2
    status = np.zeros_like(x)
    status[0] = 1
    arrays = {
        "elevation_m": bed, "lake_id": np.full(x.shape, -1), "node_status": status,
        "drainage_area_m2": np.full(x.shape, 1e6),
        "channel_edges": np.array([
            [row * 129 + 64, (row - 1) * 129 + 64] for row in range(120, 0, -1)
        ]),
    }
    original, _ = _paths(arrays, [], 8, RiverStyle())
    broad, _ = _paths(arrays, [], 8, RiverStyle(
        meander_widths=2, wavelength_widths=14, floodplain_widths=3,
    ))
    previous = np.max(np.abs(original[0]["xy"][:, 0] - 512))
    displacement = np.max(np.abs(broad[0]["xy"][:, 0] - 512))
    assert displacement > 1.7 * previous
    sinuosity = (
        np.linalg.norm(np.diff(broad[0]["xy"], axis=0), axis=1).sum()
        / np.linalg.norm(broad[0]["xy"][-1] - broad[0]["xy"][0])
    )
    assert sinuosity > 1.1
    assert not _intersects(broad)
    np.testing.assert_array_equal(broad[0]["xy"][[0, -1]], original[0]["xy"][[0, -1]])
    np.testing.assert_array_equal(broad[0]["water"], original[0]["water"])


def test_short_tributary_does_not_grow_a_channel_scale_hook():
    shape = (65, 65)
    status = np.zeros(shape, dtype=int)
    status[0] = 1
    arrays = {
        "elevation_m": np.zeros(shape), "lake_id": np.full(shape, -1), "node_status": status,
        "drainage_area_m2": np.full(shape, 1e5),
        "channel_edges": np.array([
            *[(row * 65 + 32, (row - 1) * 65 + 32) for row in range(60, 0, -1)],
            (48 * 65 + 31, 48 * 65 + 32),
        ]),
    }
    style = RiverStyle(meander_widths=2, wavelength_widths=14, floodplain_widths=3)
    reaches, _ = _paths(arrays, [], 8, style)
    tributary = next(r for r in reaches if r["start_node"] == 48 * 65 + 31)
    length = np.linalg.norm(np.diff(tributary["xy"], axis=0), axis=1).sum()
    assert length < 10
    assert np.max(np.linalg.norm(tributary["xy"] - tributary["base_xy"], axis=1)) < 1.5
    np.testing.assert_array_equal(tributary["xy"][[0, -1]], [[248, 384], [256, 384]])
    assert not _intersects(reaches)


def test_local_crossing_constraint_does_not_shrink_unrelated_bends():
    x = np.linspace(10, 70, 61)
    bases = [
        np.column_stack((x, np.full_like(x, 20))),
        np.array([[40., 24.], [40., 30.]]),
        np.column_stack((x, np.full_like(x, 60))),
    ]
    reaches = []
    for i, base in enumerate(bases):
        candidate = base.copy()
        raw = base.copy()
        if i != 1:
            candidate[:, 1] += (8 if i == 0 else 5) * np.sin(np.linspace(0, np.pi, len(x)))**2
        if i == 0:
            raw[:, 1] += 0.5 * np.sin(2 * np.pi * x / 8)
        reaches.append({
            "id": i, "base_xy": raw, "smooth_xy": base, "xy": candidate, "start_node": 2 * i,
            "end_node": 2 * i + 1, "meander_scale": 1.,
            "upstream_area_m2": (1e6, 1e5, 5e5)[i],
        })
    arrays = {"elevation_m": np.zeros((81, 81)), "lake_id": np.full((81, 81), -1)}
    constrained = _place_meanders(reaches, arrays, 1, RiverStyle(floodplain_widths=3))
    assert constrained == 1
    assert reaches[0]["meander_scale"] == 0.25
    assert reaches[2]["meander_scale"] == 1
    np.testing.assert_allclose(
        reaches[0]["xy"][:, 1], 20 + 2 * np.sin(np.linspace(0, np.pi, len(x)))**2,
    )
    assert not _intersects(reaches)


def test_grid_scale_ripples_do_not_alternate_point_bar_sides(monkeypatch):
    shape = (65, 65)
    status = np.zeros(shape, dtype=int)
    status[0] = 1
    arrays = {
        "elevation_m": np.zeros(shape), "lake_id": np.full(shape, -1), "node_status": status,
        "drainage_area_m2": np.full(shape, 1e5),
        "channel_edges": np.array([
            (row * 65 + 32, (row - 1) * 65 + 32) for row in range(60, 0, -1)
        ]),
    }

    def constrained_geometry(reaches, *_):
        reach = reaches[0]
        reach["xy"] = reach["base_xy"].copy()
        s = 480 - reach["xy"][:, 1]
        reach["xy"][:, 0] += (
            18 * np.sin(2 * np.pi * s / 180) + 0.5 * np.sin(2 * np.pi * s / 8)
        ) * np.sin(np.pi * s / 480) ** 2
        return 0

    monkeypatch.setattr("terrain_water.procedural._place_meanders", constrained_geometry)
    reaches, _ = _paths(arrays, [], 8, RiverStyle(floodplain_widths=3))
    bend = reaches[0]["bend"]
    significant = np.sign(bend[np.abs(bend) > 0.05])
    assert np.max(np.abs(bend)) > 0.15
    assert np.count_nonzero(np.diff(significant)) < 12


def test_corridor_has_inside_bar_outside_thalweg_and_bounded_dry_floodplain():
    arrays = {"elevation_m": np.zeros((65, 65)), "lake_id": np.full((65, 65), -1)}
    reach = {
        "xy": np.array([[128., 224.], [128., 32.]]),
        "width": np.full(2, 24.), "depth": np.full(2, 2.),
        "water": np.full(2, -0.35), "bend": np.full(2, 0.7),
    }
    result = _shape(arrays, [reach], 4, RiverStyle(spacing_m=1, floodplain_widths=3))
    assert result["elevation_m"][128, 136] > -0.35
    assert result["elevation_m"][128, 120] < -0.75
    assert result["point_bar_height_m"][128, 136] > 0.4
    assert result["water_depth_m"][128, 136] == 0
    assert result["water_depth_m"][128, 128] > 1
    assert result["floodplain_blend_weight"][128, 148] > 0
    assert result["water_depth_m"][128, 148] == 0
    assert result["floodplain_blend_weight"][128, 208] == 0
    assert result["elevation_m"][128, 208] == 0
    wet = result["water_depth_m"][128] > 0
    assert np.count_nonzero(np.diff(np.r_[False, wet, False].astype(int)) == 1) == 1


def test_sloping_channel_bank_joins_the_bed_without_a_grading_cliff():
    y, x = np.indices((129, 129))
    arrays = {
        "elevation_m": 0.02 * y + 0.2 * np.abs(x - 64),
        "lake_id": np.full(x.shape, -1),
    }
    reach = {
        "xy": np.array([[64., 112.], [64., 16.]]),
        "width": np.full(2, 20.), "depth": np.full(2, 1.5),
        "water": np.array([1.89, -0.03]), "bend": np.zeros(2),
    }
    shaped = _shape(arrays, [reach], 1, RiverStyle(spacing_m=1, floodplain_widths=3))
    cross_section = shaped["elevation_m"][64]
    assert abs(cross_section[75] - cross_section[74]) < 0.25
    assert abs(cross_section[54] - cross_section[53]) < 0.25
    assert shaped["water_depth_m"][64, 64] > 1
    assert shaped["water_depth_m"][64, 75] == 0
    assert np.all(shaped["source_elevation_m"] - shaped["elevation_m"] < 4)


def test_overlapping_bank_grading_is_order_independent_without_a_shelf_step():
    arrays = {"elevation_m": np.full((65, 65), 10.), "lake_id": np.full((65, 65), -1)}
    reaches = [
        {
            "xy": np.array([[x, 224.], [x, 32.]]),
            "width": np.full(2, 16.), "depth": np.full(2, 1.2),
            "water": np.full(2, water), "bend": np.zeros(2),
        }
        for x, water in ((96., 7.65), (128., 8.65))
    ]
    style = RiverStyle(floodplain_widths=3, valley_rise_m=3)
    shaped = _shape(arrays, reaches, 4, style)
    reversed_order = _shape(arrays, reaches[::-1], 4, style)
    for field in shaped:
        np.testing.assert_array_equal(shaped[field], reversed_order[field])
    assert np.max(np.abs(np.diff(shaped["elevation_m"][64, 52:61]))) < 0.4
    assert np.all(shaped["water_depth_m"][64, 54:59] == 0)


def test_junction_blending_does_not_invent_floodplain_water_levels():
    arrays = {"elevation_m": np.full((65, 65), 2.0), "lake_id": np.full((65, 65), -1)}
    reaches = [
        {
            "xy": np.array(points, dtype=float), "width": np.full(2, 24.0),
            "depth": np.full(2, 2.0), "water": np.zeros(2), "bend": np.zeros(2),
            "confluence_strength": strength,
        }
        for points, strength in (
            ([[128, 128], [128, 224]], 1),
            ([[32, 32], [128, 128]], 0),
            ([[224, 32], [128, 128]], 0),
        )
    ]
    shaped = _shape(arrays, reaches, 4, RiverStyle(floodplain_widths=3))
    wet = shaped["water_depth_m"] > 0
    assert np.count_nonzero(wet) > 100
    assert np.all(shaped["water_elevation_m"][wet] == 0)
    assert np.count_nonzero(
        (shaped["floodplain_blend_weight"] > 0) & (shaped["elevation_m"] < 2),
    ) > 100


def test_broader_corridor_preserves_lakes_and_repeats(regional, tmp_path):
    _, arrays, lakes, _ = _load(regional)
    style = RiverStyle(meander_widths=2, wavelength_widths=14, floodplain_widths=3)
    reaches, _ = _paths(arrays, lakes, 8, style)
    shaped = _shape(arrays, reaches, 8, style)
    again = _shape(arrays, reaches, 8, style)
    for name in shaped:
        np.testing.assert_array_equal(shaped[name], again[name])
    lake = shaped["lake_id"] >= 0
    np.testing.assert_array_equal(
        shaped["elevation_m"][lake], shaped["source_elevation_m"][lake],
    )
    assert np.all(shaped["floodplain_blend_weight"][lake] == 0)
    assert np.count_nonzero(shaped["floodplain_blend_weight"]) > 100
    report = generate_rivers(regional, style, tmp_path / "broader map")
    assert report["diagnostics"]["wet_network_components"] == 1


@pytest.mark.parametrize("values", [
    {"seed": True}, {"spacing_m": 0}, {"reference_depth_m": float("nan")},
    {"reference_width_m": 4}, {"maximum_depth_m": 0.5},
    {"wavelength_widths": 2}, {"meander_widths": 4},
    {"floodplain_widths": -1}, {"floodplain_widths": 0.5}, {"floodplain_widths": float("inf")},
])
def test_invalid_styles_fail(values):
    with pytest.raises(ValueError):
        RiverStyle(**values)


def test_invalid_output_spacing_and_unknown_style_fields(regional, tmp_path):
    output = tmp_path / "invalid"
    with pytest.raises(ValueError, match="divide"):
        generate_rivers(regional, RiverStyle(spacing_m=1.5), output)
    assert not output.exists()
    with pytest.raises(ValueError, match="million-node"):
        generate_rivers(regional, RiverStyle(spacing_m=0.01), output)
    assert not output.exists()
    config = tmp_path / "style.json"
    config.write_text('{"unknown": 10}', encoding="utf-8")
    with pytest.raises(ValueError, match="Unknown"):
        RiverStyle.load(config)
