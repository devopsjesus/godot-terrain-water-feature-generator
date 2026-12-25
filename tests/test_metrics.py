import numpy as np
import pytest

from terrain_water import metrics


def test_shoreline_development_is_near_one_for_a_circle_and_grows_with_elongation():
    y, x = np.indices((101, 101))
    circle = metrics.lake_metrics((x - 50) ** 2 + (y - 50) ** 2 <= 30**2)
    narrow = metrics.lake_metrics(((x - 50) / 45) ** 2 + ((y - 50) / 6) ** 2 <= 1)
    assert circle["shoreline_development"] == pytest.approx(1, abs=0.08)
    assert narrow["shoreline_development"] > 1.6
    assert circle["lake_area_km2"] == pytest.approx(np.pi * 240**2 / 1e6, rel=0.02)
    assert metrics.lake_metrics(np.zeros((9, 9), bool))["lake_area_km2"] is None


def test_sinuosity_and_wavelength_of_known_bends():
    x = np.linspace(0, 4000, 801)
    straight = np.column_stack((x, np.full_like(x, 100)))
    bends = np.column_stack((x, 100 * np.sin(2 * np.pi * x / 500)))
    assert metrics.sinuosity([straight]) == pytest.approx(1, abs=0.001)
    assert 1.2 < metrics.sinuosity([bends]) < 1.6
    assert metrics.meander_wavelength(bends, 40) == pytest.approx(500, rel=0.05)
    assert metrics.meander_wavelength(straight, 40) is None


def test_terrain_metrics_see_an_incised_branching_valley():
    y, x = np.indices((201, 201)) * 8.0
    distance = np.abs(x - 800)
    for i, mouth in enumerate(range(200, 1400, 200)):
        side = 1 if i % 2 else -1
        upstream = (y >= mouth) & (side * (x - 800) >= 0)
        branch = np.abs(side * (x - 800) - (y - mouth)) / np.sqrt(2)
        distance = np.where(upstream, np.minimum(distance, branch), distance)
    result = metrics.terrain_metrics(0.2 * distance + 0.004 * y, np.zeros(y.shape, bool))
    assert result["valley_depth_m"] > 1
    assert result["relief_m"] > 30
    assert result["junction_angle_deg"] == pytest.approx(45, abs=10)
    flat = metrics.terrain_metrics(0.02 * y, np.zeros(y.shape, bool))
    assert flat["relief_m"] > 0
    assert flat["valley_depth_m"] is None and flat["junction_angle_deg"] is None


def test_closed_hollows_are_counted_but_lakes_are_not():
    y, _ = np.indices((101, 101)) * 8.0
    z = 100 + 0.05 * y
    pit = (slice(40, 61), slice(40, 61))
    z[pit] -= 10
    lake = np.zeros(z.shape, bool)
    assert metrics.terrain_metrics(z, lake)["undrained_share"] == pytest.approx(
        441 / z.size, rel=0.1,
    )
    lake[pit] = True
    assert metrics.terrain_metrics(z, lake)["undrained_share"] == 0


def test_catchments_touching_the_map_edge_are_not_complete():
    y, x = np.indices((41, 41)) * 8.0
    bowl = np.hypot(x - 160, y - 160) * 0.1
    bowl[:, 20] -= np.linspace(3, 0, 41)  # drain the bowl through the y=max edge
    _, receiver, area, complete = metrics.drainage(bowl)
    assert area.reshape(41, 41)[20, 20] > 0
    assert complete.reshape(41, 41)[20, 10] or complete.reshape(41, 41)[10, 20]
    assert not complete.reshape(41, 41)[0, 0]
    assert receiver[0] == 0
