import numpy as np
import pytest

from terrain_water import bends, metrics

SPACING = 2.0
WIDTH, DEPTH = 9.0, 0.6


def grow(ground, slope=0.001, retreat=10, valid=lambda path: True):
    """A straight 1200 m channel along y=500 on a 1600 x 1000 m map."""
    xy = np.column_stack((np.linspace(200, 1400, 301), np.full(301, 500.0)))
    path, _ = bends.migrate(
        xy, WIDTH, DEPTH, slope * (1400 - xy[:, 0]), ground, ground < -1, SPACING, retreat,
        0.035, 4.0, np.random.default_rng(3), valid,
    )
    return xy, path


def open_floor():
    x = np.arange(801) * SPACING
    return np.broadcast_to(0.001 * (1400 - x), (501, 801))


def test_bends_grow_between_fixed_ends_with_a_natural_length():
    straight, path = grow(open_floor())
    np.testing.assert_allclose(path[[0, -1]], straight[[0, -1]], atol=1e-6)
    assert metrics.sinuosity([path], 500) > 1.05
    assert 7 < metrics.meander_wavelength(path, WIDTH) / WIDTH < 15


def test_valley_walls_confine_the_bends():
    y = np.arange(501) * SPACING
    walls = np.where(np.abs(y - 500) > 20, 30.0, 0.0)
    ground = open_floor() + walls[:, None]
    _, path = grow(ground)
    _, free = grow(open_floor())
    assert np.abs(path[:, 1] - 500).max() < 25 < np.abs(free[:, 1] - 500).max()


def test_steep_streams_keep_their_line():
    # The meandering limit at 4 m3/s is about 0.0065.
    straight, path = grow(open_floor(), slope=0.03)
    assert path is straight


def tightest_radius(path):
    step = np.diff(path, axis=0)
    length = np.linalg.norm(step, axis=1)
    heading = np.unwrap(np.arctan2(step[:, 1], step[:, 0]))
    return np.min((length[1:] + length[:-1]) / 2 / np.maximum(np.abs(np.diff(heading)), 1e-9))


def test_growing_bends_do_not_fold_into_corners_at_fixed_ends():
    _, path = grow(open_floor())
    assert metrics.sinuosity([path], 500) > 1.05
    assert tightest_radius(path) > 0.95 * bends.MINIMUM_RADIUS_WIDTHS * WIDTH


def test_migration_stops_at_the_last_acceptable_path():
    straight, path = grow(open_floor(), valid=lambda p: np.abs(p[:, 1] - 500).max() < 8)
    assert path is not straight
    assert 1 < np.abs(path[:, 1] - 500).max() < 8
    assert pytest.approx(path[[0, -1], 0]) == straight[[0, -1], 0]
