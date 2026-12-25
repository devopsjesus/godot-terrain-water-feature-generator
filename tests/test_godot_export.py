import hashlib
import json

import numpy as np
import pytest

from terrain_water.godot_export import export_godot


def _sign(source, manifest):
    manifest["sha256"] = {
        name: hashlib.sha256((source / name).read_bytes()).hexdigest()
        for name in ("fields.npz", "rivers.json")
    }
    (source / "manifest.json").write_text(json.dumps(manifest))


@pytest.fixture
def river_bundle(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    y, x = np.indices((65, 65))
    bed = 10.123456 + 0.04 * y + 0.001 * (x - 32) ** 2
    lake = (x - 32) ** 2 + (y - 32) ** 2 <= 100
    bed[lake] -= 3
    water = np.where(lake, 9.5, bed)
    np.savez_compressed(
        source / "fields.npz", elevation_m=bed, water_elevation_m=water,
        water_depth_m=water - bed, lake_id=np.where(lake, 0, -1),
    )
    (source / "rivers.json").write_text(json.dumps([{
        "id": 0, "downstream_reach": -1, "source_start_node": 1, "source_end_node": 2,
        "start_lake_id": -1, "end_lake_id": 0,
        "points_xy_m": [[64.0, 120.0], [65.5, 80.25]],
        "water_elevation_m": [11.0, 9.5], "width_m": [8.0, 12.0],
    }]))
    _sign(source, {
        "schema_version": 1, "bundle_type": "procedural_rivers",
        "coordinates": {
            "units": "m", "origin": [0.0, 0.0], "sample_location": "nodes",
            "spacing_m": 2.0, "shape_yx": [65, 65],
        },
    })
    return source


def test_export_preserves_heights_river_coordinates_and_lake_levels(river_bundle, tmp_path):
    original_manifest = (river_bundle / "manifest.json").read_bytes()
    output = tmp_path / "godot"
    report = export_godot(river_bundle, output)
    with np.load(river_bundle / "fields.npz") as arrays:
        bed = arrays["elevation_m"]
        lake_id = arrays["lake_id"]
    shape = report["coordinates"]["shape_yx"]
    heights = np.fromfile(output / "terrain.f32", dtype="<f4").reshape(shape)
    np.testing.assert_allclose(heights[:65, :65], bed, atol=1e-6, rtol=0)
    np.testing.assert_array_equal(heights[-1, :65], heights[64, :65])
    assert report["diagnostics"]["maximum_float32_height_error_m"] < 0.001
    before = json.loads((river_bundle / "rivers.json").read_text())[0]
    after = json.loads((output / "rivers.json").read_text())[0]
    points = np.array(after["points_xyz_m"])
    np.testing.assert_array_equal(points[:, [0, 2]], before["points_xy_m"])
    np.testing.assert_array_equal(points[:, 1], before["water_elevation_m"])
    assert after["full_width_m"] == before["width_m"]
    assert after["downstream_reach"] == before["downstream_reach"]
    vertices = np.fromfile(output / "lake_vertices.f32", dtype="<f4").reshape(-1, 3)
    indices = np.fromfile(output / "lake_indices.u32", dtype="<u4").reshape(-1, 3)
    assert len(indices) > 100
    assert indices.max() < len(vertices)
    x, y = np.rint(vertices[:, [0, 2]].T / 2).astype(int)
    # Wet nodes, plus one ring tucked under the banks at the same level.
    wet = lake_id >= 0
    assert np.all(wet[y, x] | (bed[y, x] >= 9.5))
    assert wet[y, x].sum() == wet.sum() and len(vertices) > wet.sum()
    np.testing.assert_allclose(vertices[:, 1], 9.5, atol=1e-6, rtol=0)
    for name, digest in report["sha256"].items():
        assert hashlib.sha256((output / name).read_bytes()).hexdigest() == digest
    assert (river_bundle / "manifest.json").read_bytes() == original_manifest
    with pytest.raises(FileExistsError, match="already exists"):
        export_godot(river_bundle, output)
    assert export_godot(river_bundle, tmp_path / "repeated") == report


@pytest.mark.parametrize("corruption", ["checksum", "nonfinite"])
def test_export_rejects_bad_source_without_publishing(river_bundle, tmp_path, corruption):
    if corruption == "checksum":
        with (river_bundle / "fields.npz").open("ab") as stream:
            stream.write(b"broken")
    else:
        with np.load(river_bundle / "fields.npz") as archive:
            arrays = {name: archive[name] for name in archive.files}
        arrays["elevation_m"][0, 0] = np.nan
        np.savez_compressed(river_bundle / "fields.npz", **arrays)
        _sign(river_bundle, json.loads((river_bundle / "manifest.json").read_text()))
    with pytest.raises(ValueError, match="checksum|Invalid terrain"):
        export_godot(river_bundle, tmp_path / "bad export")
    assert not (tmp_path / "bad export").exists()
