import numpy as np
import pytest

from terrain_water import water

SPACING = 8.0
RUNOFF = 0.5


def valley():
    """A straight V-shaped valley falling 1 m per 100 m toward +x, with one river."""
    y, x = np.indices((201, 201)) * SPACING
    ground = 20 + 0.01 * (1600 - x) + 0.15 * np.abs(y - 800)
    xy = np.column_stack((np.arange(0, 1600.1, 4), np.full(401, 800.0)))
    reach = water.Reach(xy, np.linspace(4e6, 5e6, len(xy)), 0, 1)
    water.set_stages([reach], ground, SPACING, RUNOFF)
    return ground, [reach]


def test_network_splits_at_junctions_and_keeps_separate_visits_apart():
    receiver = np.array([2, 2, 3, 4, 4])
    area = np.array([2.0, 2.0, 5.0, 6.0, 7.0])
    paths = water.chains(receiver, area, 1.0)
    assert sorted(paths) == [[0, 2], [1, 2], [2, 3, 4]]
    # A river that leaves the square and returns becomes two pieces, not a shortcut.
    points = np.array([[10.0, 10], [10, 90], [90, 150], [90, 10]])
    reaches = water.map_reaches([[0, 1, 2, 3]], points, np.full(4, 2e6), 0.0, 100.0)
    assert len(reaches) == 2
    assert reaches[0].end != reaches[1].start and reaches[0].downstream == -1


def test_channels_grow_with_flow():
    width, depth = water.channel_size(np.array([1e6, 16e6, 64e6]), RUNOFF)
    assert width[0] == water.MINIMUM_WIDTH_M
    assert width[2] == pytest.approx(2 * width[1])
    assert np.all(np.diff(depth) >= 0)


def test_dam_makes_a_lake_that_the_river_enters_and_leaves():
    ground, reaches = valley()
    dam = water.build_dam(reaches, ground, SPACING, 10.0, np.random.default_rng(1), margin=300)
    assert dam is not None and np.all(dam.ground >= ground)
    assert not (dam.lake[:, 0].any() or dam.lake[:, -1].any())
    pieces, floor = water.cut_at_lake(reaches, dam, SPACING)
    water.set_stages(pieces, dam.ground, SPACING, RUNOFF, floor)
    inflow, outlet = pieces
    assert (inflow.end_lake, outlet.start_lake, inflow.downstream) == (0, 0, 1)
    assert np.all(np.diff(inflow.stage) <= 0) and np.all(np.diff(outlet.stage) <= 0)
    assert outlet.stage[0] <= inflow.stage[-1] == pytest.approx(dam.level)
    carved, level = water.carve(pieces, dam.ground, SPACING, RUNOFF)
    assert np.all(carved <= dam.ground)
    column = int(inflow.xy[10, 0] / SPACING)
    assert level[100, column] > carved[100, column]


def test_no_dam_is_invented_where_no_lake_can_form():
    ground, reaches = valley()
    reaches[0].area[:] = 2e6  # too small a catchment to dam
    assert water.build_dam(reaches, ground, SPACING, 10.0, np.random.default_rng(1)) is None
