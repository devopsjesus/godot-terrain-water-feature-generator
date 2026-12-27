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


def test_bends_do_not_grow_into_a_neighbouring_channel():
    x = np.arange(801) * 2.0
    ground = np.broadcast_to(0.001 * (1400 - x), (501, 801))
    along = np.linspace(200, 1400, 301)
    reaches = [
        water.Reach(
            np.column_stack((along, np.full(301, y))), np.full(301, 4e6), start, start + 1,
            stage=0.001 * (1400 - along),
        )
        for y, start in ((500.0, 0), (530.0, 2))
    ]

    water.add_bends(
        reaches, ground, ground < -1, 2.0, RUNOFF, 10, 0.035, np.random.default_rng(3),
    )

    width = float(water.channel_size(4e6, RUNOFF)[0])
    assert np.ptp(reaches[0].xy[:, 1]) > width  # it still bends
    assert water.bank_gap(reaches[0].xy, width, [(reaches[1].xy, width)]) >= 0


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
    notch = water.channel_widths(outlet, RUNOFF)[0]
    assert notch[0] > 2 * notch[-1]  # flared where it leaves the lake


def test_spillway_finds_its_own_way_over_the_debris():
    # A ridge between lake and target with one low gap, well off the straight line.
    surface = np.full((41, 61), 5.0)
    surface[:, 30] = 9.0
    surface[32, 30] = 6.0
    surface += 0.01 * np.arange(61)[::-1]
    lake = np.zeros(surface.shape, dtype=bool)
    lake[:, :10] = True

    route = water._overflow_route(surface, lake, (10, 55), 100)

    assert lake[tuple(route[0])] and tuple(route[-1]) == (10, 55)
    assert [32, 30] in route.tolist()


def test_slide_margin_is_lobed_rather_than_a_straight_wall():
    y, x = np.indices((801, 801)) * 2.0
    ground = 20 + 0.01 * (1600 - x) + 0.15 * np.abs(y - 800)
    xy = np.column_stack((np.arange(0, 1600.1, 4), np.full(401, 800.0)))
    reaches = [water.Reach(xy, np.linspace(4e6, 5e6, len(xy)), 0, 1)]
    water.set_stages(reaches, ground, 2.0, RUNOFF)

    dam = water.build_dam(reaches, ground, 2.0, 10.0, np.random.default_rng(1), margin=300)

    rows = np.flatnonzero(dam.lake.sum(axis=1) > 0)[4:-4]
    shore = np.array([np.flatnonzero(dam.lake[row]).max() * 2.0 for row in rows])
    straight = np.polyval(np.polyfit(rows, shore, 1), rows)
    assert np.abs(shore - straight).max() > 5


def test_only_rivers_feeding_the_lake_are_raised_to_it():
    def reach(x, y, downstream, length=40):
        xy = np.column_stack((np.linspace(x, x + length, 111), np.full(111, y)))
        return water.Reach(xy, np.full(111, 4e6), 0, 1, downstream)

    lake = np.zeros((201, 201), bool)
    lake[:, 5:50] = True  # under water from x = 40 to 400 m
    reaches = [
        reach(100, 100, 2), reach(100, 200, 2),  # drowned branches, which get dropped
        reach(0, 800, 3, length=440),  # the dammed river
        reach(440, 800, -1),  # below the dam
        reach(600, 900, 3), reach(700, 1000, 4),  # join below the dam
    ]
    dam = water.Dam(None, lake, 50.0, 2, 101, np.zeros(2), 10.0)
    pieces, floor = water.cut_at_lake(reaches, dam, SPACING)
    assert [p.downstream for p in pieces] == [1, 2, -1, 2, 3]
    assert floor == {0: 50.0}


def test_no_dam_is_invented_where_no_lake_can_form():
    ground, reaches = valley()
    reaches[0].area[:] = 2e6  # too small a catchment to dam
    assert water.build_dam(reaches, ground, SPACING, 10.0, np.random.default_rng(1)) is None
