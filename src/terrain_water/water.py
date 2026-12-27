"""Rivers and a landslide-dammed lake derived from the eroded terrain.

Channel size follows flow (downstream hydraulic geometry, Leopold and Maddock,
1953). The dam goes where the valley sides stand highest, the place a slide is
most likely; the lake is whatever ground then lies below its spillway.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from heapq import heappop, heappush

import numpy as np
from scipy.ndimage import (
    distance_transform_edt,
    gaussian_filter,
    gaussian_filter1d,
    label,
    map_coordinates,
)
from scipy.spatial import cKDTree

from terrain_water.bends import migrate
from terrain_water.tributaries import _intersects

MINIMUM_WIDTH_M = 4.0
MINIMUM_BANK_GAP_M = 2.0  # land kept between separate channels
POINT_SPACING_M = 4.0
BANK_SLOPE = 0.6
DAM_FACE_SLOPE = 0.2
DAM_HALF_CREST_M = 15.0
DAM_REACH_M = 600.0  # widest half-valley a slide can block
DAM_LOBES_M = ((18.0, 190.0), (8.0, 75.0))  # how far the margin wanders, and how often
DAM_APRON_M = 14.0  # height over which debris banks up against what it rests on
DAM_HUMMOCKS_M = ((8.0, 2.0), (20.0, 5.0))  # (size, height) of the mounds on the debris
SPILL_NOTCH_M = 1.0
SPILL_FLARE = 1.5  # extra width at the lip of the notch, as a multiple of the channel
SPILL_FLARE_WIDTHS = 2.5  # channel widths over which that dies away
MINIMUM_LAKE_M2 = 30_000.0  # the real reference lakes are 0.03 to 0.8 km2
MAXIMUM_LAKE_M2 = 800_000.0  # larger floods the map this is meant to be part of
MINIMUM_DAMMED_AREA_M2 = 3_000_000.0  # smaller streams cannot keep a lake of note filled


@dataclass
class Reach:
    xy: np.ndarray
    area: np.ndarray
    start: int
    end: int
    downstream: int = -1
    start_lake: int = -1
    end_lake: int = -1
    stage: np.ndarray | None = None


def channel_size(area: np.ndarray, runoff: float) -> tuple[np.ndarray, np.ndarray]:
    """Bankfull width and depth in metres; `runoff` is flood flow in m3/s per km2."""
    flow = runoff * np.asarray(area) / 1e6
    return np.maximum(MINIMUM_WIDTH_M, 4.0 * flow**0.5), np.maximum(0.3, 0.3 * flow**0.4)


def channel_widths(reach: Reach, runoff: float) -> tuple[np.ndarray, np.ndarray]:
    """Width and depth along a reach.

    Where a river overflows a lake its notch flares, so the shore turns into the
    channel instead of meeting it square.
    """
    width, depth = channel_size(reach.area, runoff)
    if reach.start_lake >= 0:
        arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(reach.xy, axis=0), axis=1))]
        width = width * (1 + SPILL_FLARE * np.exp(-arc / (SPILL_FLARE_WIDTHS * width[0])))
    return width, depth


def chains(receiver: np.ndarray, area: np.ndarray, threshold: float) -> list[list[int]]:
    """Split the channel network into node paths between heads, junctions and outlets."""
    channel = (area >= threshold) & (receiver != np.arange(receiver.size))
    donors = np.bincount(receiver[channel], minlength=receiver.size)
    paths = []
    for start in np.flatnonzero(channel & (donors != 1)).tolist():
        path = [start]
        while True:
            node = int(receiver[path[-1]])
            path.append(node)
            if not channel[node] or donors[node] != 1:
                break
        paths.append(path)
    return paths


def map_reaches(
    paths: list[list[int]], points: np.ndarray, area: np.ndarray, origin: float, size: float,
) -> list[Reach]:
    """Smooth mesh zigzags and keep the parts of each path inside the square map."""
    reaches, chain_of, first_piece = [], [], {}
    spare = len(points)
    for index, path in enumerate(paths):
        xy = points[path] - origin
        if len(xy) > 4:
            xy[1:-1] = gaussian_filter1d(xy, 1.5, axis=0, mode="nearest")[1:-1]
        arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
        target = np.linspace(0, arc[-1], max(2, int(np.ceil(arc[-1] / POINT_SPACING_M)) + 1))
        dense = np.column_stack([np.interp(target, arc, xy[:, i]) for i in (0, 1)])
        flow_area = np.interp(target, arc, area[path])
        # The junction node carries the combined area of the branches below it.
        flow_area = np.minimum(flow_area, area[path[-2]])
        inside = np.all((dense >= 0) & (dense <= size), axis=1)
        breaks = np.flatnonzero(np.diff(inside)) + 1
        for run in np.split(np.arange(len(dense)), breaks):
            if not inside[run[0]] or len(run) < 3:
                continue
            start, end = path[0], path[-1]
            if run[0] != 0:
                start, spare = spare, spare + 1
            if run[-1] != len(dense) - 1:
                end, spare = spare, spare + 1
            if run[0] == 0:
                first_piece[path[0]] = len(reaches)
            reaches.append(Reach(dense[run], flow_area[run], start, end))
            chain_of.append(index)
    for reach, index in zip(reaches, chain_of, strict=True):
        if reach.end == paths[index][-1]:
            reach.downstream = first_piece.get(reach.end, -1)
    return reaches


def _sample(ground: np.ndarray, xy: np.ndarray, spacing: float) -> np.ndarray:
    return map_coordinates(ground, xy[:, ::-1].T / spacing, order=1, mode="nearest")


def set_stages(
    reaches: list[Reach], ground: np.ndarray, spacing: float, runoff: float,
    floor: dict[int, float] | None = None,
) -> None:
    """Water levels just below the banks that never rise downstream.

    `floor` gives reaches a level they cannot drop under (the lake they feed).
    """
    incoming: dict[int, list[int]] = {}
    for index, reach in enumerate(reaches):
        if reach.downstream >= 0:
            incoming.setdefault(reach.downstream, []).append(index)
    # Area only grows downstream, so this visits every branch before its trunk.
    for index in sorted(range(len(reaches)), key=lambda i: reaches[i].area[0]):
        reach = reaches[index]
        _, depth = channel_size(reach.area, runoff)
        level = _sample(ground, reach.xy, spacing) - (0.1 + 0.2 * depth)
        above = [reaches[i].stage[-1] for i in incoming.get(index, [])
                 if reaches[i].stage is not None]
        if reach.stage is not None:
            above.append(reach.stage[0])
        if above:
            level[0] = min(level[0], *above)
        level = np.minimum.accumulate(level)
        reach.stage = np.maximum(level, (floor or {}).get(index, -np.inf))


def stems(reaches: list[Reach]) -> list[list[int]]:
    """Each river leaving the map as reach indices from headwater to outlet, largest first."""
    outlets = sorted(
        (i for i, r in enumerate(reaches) if r.downstream < 0),
        key=lambda i: -reaches[i].area[-1],
    )
    result = []
    for outlet in outlets:
        stem = [outlet]
        while True:
            above = [i for i, r in enumerate(reaches) if r.downstream == stem[0]]
            if not above:
                break
            stem.insert(0, max(above, key=lambda i: reaches[i].area[-1]))
        result.append(stem)
    return result


@dataclass
class Dam:
    ground: np.ndarray
    lake: np.ndarray
    level: float
    reach: int  # main-stem reach carrying the spillway
    exit: int  # index of its first point below the lake
    center: np.ndarray
    height: float
    course: np.ndarray | None = None  # the spillway's way over the debris
    rejoin: int = 0  # index of the reach point the course leads back to


def _heap(ground: np.ndarray, top: np.ndarray, body: np.ndarray, spacing: float) -> np.ndarray:
    """Lay slide debris on the ground, banked into the creases where the two meet.

    Debris piles against a slope instead of ending in a sharp edge on it, so the
    shoreline turns smoothly from the dam onto the valley side.
    """
    reach = DAM_APRON_M / DAM_FACE_SLOPE
    # The banking fades with distance from the slide, so that it leaves no edge of its own.
    weight = np.clip(2 - 2 * distance_transform_edt(~body) * spacing / reach, 0, 1)
    fill = np.maximum(DAM_APRON_M - np.abs(ground - top), 0) ** 2 / (4 * DAM_APRON_M)
    return ground + weight * (np.maximum(ground, top) + fill - ground)


def _overflow_route(
    surface: np.ndarray, lake: np.ndarray, target: tuple[int, int], limit: int,
) -> np.ndarray | None:
    """Grid cells (row, column) from the lake to `target` along the way spilled water goes.

    Floods uphill from the target until the lake is reached, so the path crosses
    the debris at its lowest saddle and then runs down between its mounds.
    """
    rows, cols = surface.shape
    parent = {target: None}
    queue = [(float(surface[target]), target)]
    while queue:
        level, cell = heappop(queue)
        if lake[cell]:
            path = []
            while cell is not None:
                path.append(cell)
                cell = parent[cell]
            return np.array(path)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                other = (cell[0] + dy, cell[1] + dx)
                if (other in parent or not (0 <= other[0] < rows and 0 <= other[1] < cols)
                        or max(abs(other[0] - target[0]), abs(other[1] - target[1])) > limit):
                    continue
                parent[other] = cell
                heappush(queue, (max(float(surface[other]), level + 1e-9), other))
    return None


def _spillway(
    dam_ground: np.ndarray, ground: np.ndarray, lake: np.ndarray, spacing: float,
    xy: np.ndarray, owner: np.ndarray, local: np.ndarray, reach: int, start: int,
) -> tuple[np.ndarray, int] | None:
    """The outlet's course over the debris, and the reach point where it rejoins the old river."""
    for index in range(start, len(xy)):
        cell = tuple(np.round(xy[index][::-1] / spacing).astype(int))
        if owner[index] != reach:
            return None
        if dam_ground[cell] - ground[cell] < 0.1:
            break
    else:
        return None
    route = _overflow_route(dam_ground, lake, cell, round(DAM_REACH_M / spacing))
    if route is None or len(route) < 3:
        return None
    points = route[:, ::-1] * spacing
    # Water does not turn the sharp corners a grid path has.
    points[1:-1] = gaussian_filter1d(points, 8 / spacing, axis=0, mode="nearest")[1:-1]
    arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
    target = np.linspace(0, arc[-1], int(np.ceil(arc[-1] / POINT_SPACING_M)) + 1)
    course = np.column_stack([np.interp(target, arc, points[:, i]) for i in (0, 1)])
    return course, int(local[index])


def build_dam(
    reaches: list[Reach], ground: np.ndarray, spacing: float, height: float,
    rng: np.random.Generator, margin: float = 500.0, rejected: Counter | None = None,
    accept: Callable[[Dam], bool] | None = None, site: tuple | None = None,
) -> "Dam | None":
    """Block a river at the most confined place that holds a lake, largest river first.

    Slides of the full `height` are tried first, then smaller ones. A `site`
    (position and slide height) found earlier is tried before searching.
    """
    rejected = Counter() if rejected is None else rejected
    # Slide debris lies in mounds: small lumps, and hummocks tens of metres across.
    hummocks = np.zeros(ground.shape)
    for patch_m, relief_m in DAM_HUMMOCKS_M:
        mounds = gaussian_filter(rng.standard_normal(ground.shape), patch_m / spacing)
        hummocks += relief_m * (mounds - mounds.min()) / max(np.ptp(mounds), 1e-12)
    attempts = [(site[1], site[0])] if site else []
    attempts += [(slide, None) for slide in (height, height * 2 / 3, height / 2)]
    for slide, at in attempts:
        for stem in stems(reaches):
            if reaches[stem[-1]].area[-1] < MINIMUM_DAMMED_AREA_M2:
                break
            dam = _dam_river(
                reaches, stem, ground, spacing, slide, hummocks, margin, rejected, accept, at,
            )
            if dam:
                return dam
    return None


def _dam_river(
    reaches: list[Reach], stem: list[int], ground: np.ndarray, spacing: float, height: float,
    hummocks: np.ndarray, margin: float, rejected: Counter,
    accept: Callable[[Dam], bool] | None, at: np.ndarray | None,
) -> "Dam | None":
    size = (ground.shape[0] - 1) * spacing
    xy = np.concatenate([reaches[i].xy for i in stem])
    stage = np.concatenate([reaches[i].stage for i in stem])
    owner = np.concatenate([np.full(len(reaches[i].xy), i) for i in stem])
    local = np.concatenate([np.arange(len(reaches[i].xy)) for i in stem])
    span = round(100 / POINT_SPACING_M)
    radius = round(150 / spacing)
    candidates = []
    for index in range(4 * span, len(xy) - 2 * span, span):
        if at is None and np.all((xy[index] >= margin) & (xy[index] <= size - margin)):
            col, row = np.round(xy[index] / spacing).astype(int)
            around = ground[max(row - radius, 0):row + radius, max(col - radius, 0):col + radius]
            candidates.append((float(np.percentile(around, 90)) - stage[index], index))
    if at is not None and len(xy) > 6 * span:
        distance = np.linalg.norm(xy[4 * span:-2 * span] - at, axis=1)
        if distance.min() < 3 * spacing + POINT_SPACING_M:
            candidates = [(0.0, 4 * span + int(distance.argmin()))]
    for _, index in sorted(candidates, reverse=True):
        center = xy[index]
        along = xy[index + span // 2] - xy[index - span // 2]
        along /= np.linalg.norm(along)
        low = np.maximum(np.floor((center - DAM_REACH_M) / spacing).astype(int), 0)
        high = np.minimum(np.ceil((center + DAM_REACH_M) / spacing).astype(int) + 1,
                          ground.shape[0])
        window = (slice(low[1], high[1]), slice(low[0], high[0]))
        rows, cols = np.mgrid[window]
        dx, dy = cols * spacing - center[0], rows * spacing - center[1]
        across = dy * along[0] - dx * along[1]
        # A slide tongue bows downstream rather than forming a straight wall.
        downstream = dx * along[0] + dy * along[1] - across**2 / (2 * DAM_REACH_M)
        # Its margin is lobed. The phase follows the river, so a site gets the same
        # shape when it is found again on the finer map.
        phase = 5 * np.arctan2(along[1], along[0])
        for amplitude, wavelength in DAM_LOBES_M:
            downstream -= amplitude * np.sin(2 * np.pi * across / wavelength + phase)
        crest = stage[index] + height
        top = crest - np.maximum(np.abs(downstream) - DAM_HALF_CREST_M, 0) * DAM_FACE_SLOPE
        top += hummocks[window]
        body, _ = label((ground[window] < top) & (np.abs(across) < DAM_REACH_M), np.ones((3, 3)))
        at_dam = tuple(np.round(center[::-1] / spacing).astype(int) - low[::-1])
        if not body[at_dam]:
            rejected["no_room_for_slide"] += 1
            continue
        body = body == body[at_dam]
        if np.any(np.abs(across[body]) > DAM_REACH_M - 3 * spacing):
            rejected["valley_too_wide"] += 1
            continue
        dammed = ground.copy()
        dammed[window] = _heap(ground[window], top, body, spacing)
        level = crest - SPILL_NOTCH_M
        offset = round((height / DAM_FACE_SLOPE + 2 * DAM_HALF_CREST_M) / POINT_SPACING_M)
        if index < offset or index + offset >= len(xy):
            rejected["too_close_to_river_end"] += 1
            continue
        basins, _ = label(dammed < level, np.ones((3, 3)))
        seed, beyond = (tuple(np.round(xy[i][::-1] / spacing).astype(int))
                        for i in (index - offset, index + offset))
        lake = basins == basins[seed]
        wet = lake[tuple(np.round(xy[:index + 1, ::-1] / spacing).astype(int).T)]
        if not basins[seed] or not wet.any():
            rejected["no_water_behind_dam"] += 1
        elif lake[beyond]:
            rejected["water_leaks_around_dam"] += 1
        elif lake[0].any() or lake[-1].any() or lake[:, 0].any() or lake[:, -1].any():
            rejected["lake_leaves_map"] += 1
        elif lake.sum() * spacing**2 < MINIMUM_LAKE_M2:
            rejected["only_a_pond"] += 1
        elif lake.sum() * spacing**2 > MAXIMUM_LAKE_M2:
            rejected["lake_too_big"] += 1
        elif np.argmax(wet) < 2:
            rejected["no_river_enters"] += 1
        else:
            exit_point = int(np.flatnonzero(wet)[-1]) + 1
            dam = Dam(dammed, lake, float(level), int(owner[exit_point]),
                      int(local[exit_point]), center, float(height))
            if accept is None or accept(dam):
                spillway = _spillway(
                    dammed, ground, lake, spacing, xy, owner, local, dam.reach, index + offset,
                )
                if spillway:
                    dam.course, dam.rejoin = spillway
                return dam
            rejected["unsuitable_surroundings"] += 1
    return None


def cut_at_lake(
    reaches: list[Reach], dam: Dam, spacing: float,
) -> tuple[list[Reach], dict[int, float]]:
    """End rivers where they enter the lake and restart the main river at its spillway.

    Also returns the lake level as a floor for every reach that drains into it.
    """

    def upstream(index: int) -> bool:
        while index >= 0:
            if index == dam.reach:
                return True
            index = reaches[index].downstream
        return False

    pieces: list[tuple[int, Reach]] = []
    outlet = None
    for index, reach in enumerate(reaches):
        if not upstream(index):
            pieces.append((index, reach))
            continue
        stop = dam.exit if index == dam.reach else len(reach.xy)
        cells = tuple(np.round(reach.xy[:stop, ::-1] / spacing).astype(int).T)
        wet = np.flatnonzero(dam.lake[cells])
        if not wet.size:
            if index != dam.reach:
                pieces.append((index, reach))
        elif wet[0] >= 2:
            keep = slice(0, wet[0] + 1)
            pieces.append((index, Reach(reach.xy[keep], reach.area[keep], reach.start,
                                        -2 - index, reach.downstream, end_lake=0)))
        if index == dam.reach:
            outlet = len(pieces)
            xy, area = reach.xy[dam.exit:], reach.area[dam.exit:]
            if dam.course is not None:
                xy = np.concatenate((dam.course, reach.xy[dam.rejoin + 1:]))
                area = np.r_[np.full(len(dam.course), reach.area[dam.exit]),
                             reach.area[dam.rejoin + 1:]]
            pieces.append((index, Reach(
                xy, area, -1_000_000, reach.end,
                reach.downstream, start_lake=0, stage=np.array([dam.level]),
            )))
    position = {}
    for new, (old, _) in enumerate(pieces):
        position.setdefault(old, new)
    # Decide this before relinking, which edits the reaches that `upstream` walks.
    feeds_lake = [upstream(old) for old, _ in pieces]
    result, floor = [], {}
    for new, (_, piece) in enumerate(pieces):
        if feeds_lake[new] and new != outlet:
            floor[new] = dam.level
        if piece.end_lake >= 0:
            piece.downstream = outlet
        elif piece.downstream >= 0:
            piece.downstream = position.get(piece.downstream, -1)
        if piece.start_lake < 0:
            piece.stage = None
        result.append(piece)
    return result, floor


def bank_gap(
    xy: np.ndarray, width: float, others: list[tuple[np.ndarray, float]],
) -> float:
    """The least dry ground between this channel and others, away from where they join."""
    least = np.inf
    for other, other_width in others:
        reach_m = (width + other_width) / 2
        apart = np.ones(len(xy), dtype=bool)
        for end in (xy[0], xy[-1]):
            if min(np.linalg.norm(end - other[0]), np.linalg.norm(end - other[-1])) < 8:
                apart &= np.linalg.norm(xy - end, axis=1) > 3 * reach_m
        if apart.any():
            least = min(least, float(cKDTree(other).query(xy[apart])[0].min()) - reach_m)
    return least


def add_bends(
    reaches: list[Reach], ground: np.ndarray, lake: np.ndarray, spacing: float, runoff: float,
    retreat_widths: float, roughness: float, rng: np.random.Generator,
) -> int:
    """Let each reach meander between its fixed ends; return the number of cutoffs.

    A reach stops migrating before its bends would tangle with itself or another
    reach, or bring its banks within a few metres of another channel.
    """
    total = 0
    for index, reach in enumerate(reaches):
        width, depth = channel_size(np.median(reach.area), runoff)
        others = [
            {"xy": o.xy, "start_node": o.start, "end_node": o.end}
            for i, o in enumerate(reaches) if i != index
        ]
        channels = [
            (o.xy, float(channel_size(np.median(o.area), runoff)[0]))
            for i, o in enumerate(reaches) if i != index
        ]
        # Channels that already run close together may stay so, but not close in further.
        allowed = min(MINIMUM_BANK_GAP_M, bank_gap(reach.xy, float(width), channels))

        def valid(path, reach=reach, others=others, channels=channels, width=float(width),
                  allowed=allowed):
            candidate = {"xy": path, "start_node": reach.start, "end_node": reach.end}
            low, high = path.min(axis=0), path.max(axis=0)
            return bank_gap(path, width, channels) >= allowed and not _intersects(
                [candidate],
            ) and not any(
                _intersects([candidate, o]) for o in others
                if np.all(o["xy"].min(axis=0) <= high) and np.all(o["xy"].max(axis=0) >= low)
            )

        xy, cutoffs = migrate(
            reach.xy, float(width), float(depth), reach.stage, ground, lake, spacing,
            retreat_widths, roughness, runoff * float(np.median(reach.area)) / 1e6, rng, valid,
        )
        if xy is reach.xy:
            continue
        along = [np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
                 for p in (reach.xy, xy)]
        # Restore even point spacing, so channels carve cleanly and export smoothly.
        target = np.linspace(0, along[1][-1], int(np.ceil(along[1][-1] / POINT_SPACING_M)) + 1)
        reach.area = np.interp(target / along[1][-1], along[0] / along[0][-1], reach.area)
        reach.xy = np.column_stack([np.interp(target, along[1], xy[:, i]) for i in (0, 1)])
        total += cutoffs
    return total


@dataclass
class Water:
    ground: np.ndarray
    level: np.ndarray  # water surface; equals ground where dry
    lake_id: np.ndarray
    rivers: list[dict]
    lakes: list[dict]
    rejected_dam_sites: dict[str, int]
    cutoffs: int


def add_water(
    paths: list[list[int]], points: np.ndarray, area: np.ndarray, surface: np.ndarray,
    spacing: float, origin: np.ndarray, runoff: float, dam_height: float, bends: float,
    roughness: float, rng: np.random.Generator, site: tuple | None = None,
) -> Water:
    """Put rivers, and if asked a dammed lake, on a square map of the eroded terrain."""
    size = (surface.shape[0] - 1) * spacing
    reaches = map_reaches(paths, points, area, origin, size)
    if not reaches:
        raise RuntimeError("No river drains enough land to show on this map")
    set_stages(reaches, surface, spacing, runoff)
    ground, dam, rejected, floor = surface, None, Counter(), {}
    lake = np.zeros(surface.shape, dtype=bool)
    if dam_height:
        dam = build_dam(
            reaches, surface, spacing, dam_height, rng, rejected=rejected, site=site,
        )
    if dam:
        ground, lake = dam.ground, dam.lake
        reaches, floor = cut_at_lake(reaches, dam, spacing)
        set_stages(reaches, ground, spacing, runoff, floor)
    cutoffs = 0
    if bends:
        cutoffs = add_bends(reaches, ground, lake, spacing, runoff, bends, roughness, rng)
        for reach in reaches:
            reach.stage = np.array([dam.level]) if reach.start_lake >= 0 else None
        set_stages(reaches, ground, spacing, runoff, floor)
    ground, river_level = carve(reaches, ground, spacing, runoff)
    level = np.where(river_level > ground, river_level, ground)
    lake_id = np.full(surface.shape, -1, dtype=np.int32)
    lakes = []
    if dam:
        wet = dam.lake & (ground < dam.level)
        level[wet], lake_id[wet] = dam.level, 0
        depth = dam.level - ground[wet]
        lakes.append({
            "id": 0, "stage_m": dam.level, "area_m2": float(wet.sum() * spacing**2),
            "maximum_depth_m": float(depth.max()), "volume_m3": float(depth.sum() * spacing**2),
            "dam_xy_m": dam.center.tolist(), "dam_height_m": dam.height,
        })
    rivers = []
    for index, reach in enumerate(reaches):
        # Every other point is enough for wide rivers; small ones need all to stay smooth.
        stride = 1 if channel_size(np.median(reach.area), runoff)[0] < 10 else 2
        keep = np.unique(np.r_[np.arange(0, len(reach.xy), stride), len(reach.xy) - 1])
        width, depth = channel_widths(reach, runoff)
        rivers.append({
            "id": index, "downstream_reach": reach.downstream,
            "source_start_node": reach.start, "source_end_node": reach.end,
            "start_lake_id": reach.start_lake, "end_lake_id": reach.end_lake,
            "points_xy_m": reach.xy[keep].tolist(),
            "water_elevation_m": reach.stage[keep].tolist(),
            "width_m": width[keep].tolist(), "nominal_depth_m": depth[keep].tolist(),
        })
    return Water(ground, level, lake_id, rivers, lakes, dict(rejected), cutoffs)


def carve(
    reaches: list[Reach], ground: np.ndarray, spacing: float, runoff: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Cut each channel into the ground; return the new ground and river water levels."""
    xy = np.concatenate([r.xy for r in reaches])
    stage = np.concatenate([r.stage for r in reaches])
    width, depth = (
        np.concatenate(parts)
        for parts in zip(*(channel_widths(r, runoff) for r in reaches), strict=True)
    )
    return cut_channels(xy, stage, width, depth, ground, spacing)


def cut_channels(
    xy: np.ndarray, stage: np.ndarray, width: np.ndarray, depth: np.ndarray,
    ground: np.ndarray, spacing: float, bank_reach_m: float = 15.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Cut channels given as points; `ground` is a grid whose first node is at (0, 0).

    Banks rise from each channel for `bank_reach_m` before the ground is left alone.
    """
    tree = cKDTree(xy)
    reach_m = float(width.max()) / 2 + bank_reach_m
    carved = ground.copy()
    water = np.full(ground.shape, -np.inf)
    cols = np.arange(ground.shape[1]) * spacing
    for first in range(0, ground.shape[0], 128):
        rows = np.arange(first, min(first + 128, ground.shape[0])) * spacing
        x, y = np.meshgrid(cols, rows)
        distance, nearest = tree.query(
            np.column_stack((x.ravel(), y.ravel())), distance_upper_bound=reach_m,
        )
        found = np.isfinite(distance)
        nearest = np.where(found, nearest, 0)
        half, level, deep = width[nearest] / 2, stage[nearest], depth[nearest]
        profile = np.where(
            distance < half,
            level - deep * (1 - (np.minimum(distance, half) / half) ** 2),
            level + (distance - half) * BANK_SLOPE,
        )
        block = slice(first, first + len(rows))
        carved[block] = np.where(
            found, np.minimum(ground[block].ravel(), profile), ground[block].ravel(),
        ).reshape(x.shape)
        water[block] = np.where(found & (distance < half), level, -np.inf).reshape(x.shape)
    return carved, water
