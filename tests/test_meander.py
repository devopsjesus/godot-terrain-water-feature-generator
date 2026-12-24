import importlib
import json

import numpy as np
import pytest

from terrain_water import meander
from terrain_water.godot_export import export_godot


def test_clipping_preserves_separate_visits_and_interpolates_elevation():
    xyz = np.array([
        [-10, 10, 10], [10, 10, 8], [110, 10, 6],
        [110, 90, 4], [10, 90, 2], [-10, 90, 0],
    ], dtype=float)
    pieces = meander._clip_line(xyz, np.zeros(2), 100)
    assert len(pieces) == 2
    assert np.allclose(pieces[0][0], [0, 10, 9])
    assert np.allclose(pieces[1][-1], [0, 90, 1])
    assert np.all(pieces[0][:, 1] == 10)
    assert np.all(pieces[1][:, 1] == 90)
    distance = meander._distance(xyz, np.zeros(2), 1, 101)
    assert distance[10, 50] == distance[90, 50] == 0
    assert distance[50, 100] >= 39


def test_crop_rejects_repeated_boundary_crossings_instead_of_joining_them():
    xyz = np.array([
        [0, 2000, 0], [5000, 2000, 0], [5700, 2300, 0],
        [5300, 2600, 0], [5900, 2800, 0], [7100, 2800, 0],
    ], dtype=float)
    origin, river = meander._select_crop(xyz, 2)
    assert origin[0] < 1550
    assert np.allclose(river[[0, -1], 0], [0, 4000])
    assert len(meander._clip_line(xyz, origin, 4000)) == 1


def test_reconstruction_retains_history_but_does_not_invent_off_channel_water(monkeypatch):
    model = pytest.importorskip("meanderpy")
    monkeypatch.setattr(meander, "SIZE_M", 100.0)
    old = np.array([[0, 20, 0], [100, 20, 0]], dtype=float)
    final = np.array([[0, 80, 0], [100, 80, 0]], dtype=float)
    bed, distance = meander._reconstruct(model, [old, final], [0, 10], np.zeros(2), 2)
    final_only, _ = meander._reconstruct(model, [final], [0], np.zeros(2), 2)
    assert bed[10, 25] < -0.5
    assert final_only[10, 25] == 0
    fields = meander._water_fields(bed, distance, 2, final)
    assert fields["water_depth_m"][10, 25] == 0
    assert fields["water_depth_m"][40, 25] > 0
    assert np.all(fields["lake_id"] == -1)


@pytest.mark.parametrize("kwargs", [
    {"seed": -1}, {"seed": True}, {"spacing": 3},
    {"migration_years": 112.6}, {"migration_years": float("nan")},
])
def test_invalid_inputs_fail_before_model_import_or_publication(tmp_path, monkeypatch, kwargs):
    monkeypatch.setattr(meander, "_model", lambda: pytest.fail("Model should not be imported"))
    output = tmp_path / "invalid"
    with pytest.raises(ValueError):
        meander.generate_meander(output, **kwargs)
    assert not output.exists()


def test_missing_transitive_model_dependency_has_install_guidance(monkeypatch):
    def missing(name):
        raise ModuleNotFoundError("No module named h5py", name="h5py")

    monkeypatch.setattr(importlib, "import_module", missing)
    with pytest.raises(RuntimeError, match=r"h5py.*\.\[meander\]"):
        meander._model()


@pytest.fixture
def small_model(monkeypatch):
    model = pytest.importorskip("meanderpy")
    monkeypatch.setattr(meander, "_model", lambda: model)
    monkeypatch.setattr(meander, "SIZE_M", 64.0)
    history = [
        np.array([[0, y, 0], [7100, y, 0]], dtype=float) for y in (24, 32)
    ]
    monkeypatch.setattr(
        meander, "_evolve", lambda model, seed, years: (history, np.array([0, 10]), []),
    )


def test_model_bundle_and_godot_export_preserve_experimental_status(small_model, tmp_path):
    source = tmp_path / "model"
    report = meander.generate_meander(source)
    assert report["bundle_type"] == "model_channel_belt"
    assert report["diagnostics"]["lake_count"] == 0
    assert json.loads((source / "lakes.json").read_text()) == []
    river = json.loads((source / "rivers.json").read_text())[0]
    assert river["source_start_node"] != river["source_end_node"]
    exported = tmp_path / "godot"
    godot = export_godot(source, exported)
    assert godot["validation_status"] == "experimental_model_not_calibrated"
    assert godot["diagnostics"]["lake_vertex_count"] == 0
    with np.load(source / "fields.npz") as fields:
        terrain = np.fromfile(exported / "terrain.f32", "<f4").reshape(
            godot["coordinates"]["shape_yx"],
        )
        assert np.allclose(terrain[:33, :33], fields["elevation_m"], atol=1e-6)
    with pytest.raises(FileExistsError):
        meander.generate_meander(source)
    report["validation_status"] = "physically_validated"
    (source / "manifest.json").write_text(json.dumps(report))
    with pytest.raises(ValueError, match="experimental validation status"):
        export_godot(source, tmp_path / "mislabelled")
    assert not (tmp_path / "mislabelled").exists()


def test_dry_result_is_not_published(small_model, monkeypatch, tmp_path):
    monkeypatch.setattr(
        meander, "_reconstruct",
        lambda *args: (np.zeros((33, 33)), np.zeros((33, 33))),
    )
    output = tmp_path / "dry"
    with pytest.raises(RuntimeError, match="connected experimental river"):
        meander.generate_meander(output)
    assert not output.exists()
