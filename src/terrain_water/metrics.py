"""Landform measurements applied identically to real terrain and generated maps.

Terrain arrays are square node grids at SPACING_M, row 0 at y=0, with lake cells
set to the water surface.
"""

from heapq import heapify, heappop, heappush
from math import inf, nextafter

import numpy as np
from scipy.ndimage import gaussian_filter1d, label, uniform_filter

SPACING_M = 8.0
CHANNEL_AREA_M2 = 50_000.0
ARM_STEPS = 10  # about 80-110 m along a D8 path
NEIGHBORS = [(dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx]


def _fill(z: np.ndarray) -> np.ndarray:
    """Priority-flood depression filling, leaving a minimal downhill gradient."""
    rows, cols = z.shape
    filled = z.astype(float).ravel().tolist()
    seen = bytearray(z.size)
    queue = []
    for node in range(z.size):
        row, col = divmod(node, cols)
        if row in (0, rows - 1) or col in (0, cols - 1):
            seen[node] = 1
            queue.append((filled[node], node))
    heapify(queue)
    while queue:
        level, node = heappop(queue)
        row, col = divmod(node, cols)
        for dy, dx in NEIGHBORS:
            if 0 <= row + dy < rows and 0 <= col + dx < cols:
                other = node + dy * cols + dx
                if not seen[other]:
                    seen[other] = 1
                    filled[other] = max(filled[other], nextafter(level, inf))
                    heappush(queue, (filled[other], other))
    return np.array(filled).reshape(z.shape)


def drainage(z: np.ndarray, spacing: float = SPACING_M):
    """D8 receivers, contributing area and whether each catchment lies inside the map."""
    filled = _fill(z)
    rows, cols = z.shape
    index = np.arange(z.size).reshape(z.shape)
    receiver = index.copy()
    best = np.zeros(z.shape)
    interior = (slice(1, -1), slice(1, -1))
    for dy, dx in NEIGHBORS:
        window = (slice(1 + dy, rows - 1 + dy), slice(1 + dx, cols - 1 + dx))
        slope = (filled[interior] - filled[window]) / (spacing * np.hypot(dy, dx))
        steeper = slope > best[interior]
        best[interior] = np.where(steeper, slope, best[interior])
        receiver[interior] = np.where(steeper, index[window], receiver[interior])
    edge = np.zeros(z.shape, dtype=bool)
    edge[[0, -1], :] = edge[:, [0, -1]] = True
    order = np.argsort(filled.ravel(), kind="stable")[::-1].tolist()
    down = receiver.ravel().tolist()
    cells = [1] * z.size
    open_ended = edge.ravel().tolist()
    for node in order:
        target = down[node]
        if target != node:
            cells[target] += cells[node]
            open_ended[target] = open_ended[target] or open_ended[node]
    return (
        filled.ravel(), receiver.ravel(), np.array(cells) * spacing**2,
        ~np.array(open_ended),
    )


def terrain_metrics(z: np.ndarray, lake: np.ndarray, spacing: float = SPACING_M) -> dict:
    """Relief, slopes, valley incision, long-profile concavity and branching shape."""
    land = ~lake
    gradient = np.hypot(*np.gradient(z, spacing))
    slope_deg = np.degrees(np.arctan(gradient[land]))
    low, high = np.percentile(z[land], (5, 95))
    filled, receiver, area, complete = drainage(z, spacing)
    channel = (area >= CHANNEL_AREA_M2) & (receiver != np.arange(z.size)) & land.ravel()
    relief_and_slope = {
        "relief_m": float(high - low),
        "median_slope_deg": float(np.median(slope_deg)),
        "steep_slope_deg": float(np.percentile(slope_deg, 90)),
        # Running water integrates drainage; unshaped surfaces keep many closed hollows.
        "undrained_share": float(np.mean(filled.reshape(z.shape)[land] - z[land] > 0.5)),
    }
    if not channel.any():
        return relief_and_slope | dict.fromkeys((
            "valley_depth_m", "profile_concavity", "junction_angle_deg",
            "channel_direction_spread",
        ))
    surroundings = uniform_filter(z, size=2 * round(200 / spacing) + 1, mode="reflect")
    y, x = np.divmod(np.arange(z.size), z.shape[1])
    xy = np.column_stack((x, y)) * spacing

    # Largest channel donor of each node, for walking upstream.
    donors: dict[int, list[int]] = {}
    for node in np.flatnonzero(channel)[np.argsort(area[channel])[::-1]].tolist():
        donors.setdefault(int(receiver[node]), []).append(node)
    angles = []
    for junction, arms in donors.items():
        if len(arms) < 2 or not channel[junction]:
            continue
        vectors = []
        for node in arms[:2]:
            for _ in range(ARM_STEPS - 1):
                if node not in donors:
                    break
                node = donors[node][0]
            vectors.append(xy[node] - xy[junction])
        lengths = np.linalg.norm(vectors, axis=1)
        if lengths.min() >= 5 * spacing:
            cosine = np.dot(*vectors) / lengths.prod()
            angles.append(np.degrees(np.arccos(np.clip(cosine, -1, 1))))

    start = np.flatnonzero(channel)
    end = start.copy()
    path = np.zeros(len(start))
    for _ in range(ARM_STEPS):
        step = receiver[end]
        path += np.linalg.norm(xy[step] - xy[end], axis=1)
        end = step
    moved = path >= (ARM_STEPS - 1) * spacing
    direction = xy[end[moved]] - xy[start[moved]]
    heading = np.arctan2(direction[:, 1], direction[:, 0]) % np.pi
    share = np.histogram(heading, bins=18, range=(0, np.pi))[0] / moved.sum()

    usable = moved & complete[start]
    drop = (filled[start] - filled[end])[usable] / path[usable]
    catchment = area[start][usable]
    concavity = None
    if usable.sum() >= 100:
        edges = np.geomspace(CHANNEL_AREA_M2, catchment.max() * 1.001, 9)
        points = [
            (np.log(np.median(catchment[inside])), np.log(np.median(drop[inside])))
            for low_a, high_a in zip(edges[:-1], edges[1:], strict=True)
            if (inside := (catchment >= low_a) & (catchment < high_a)).sum() >= 20
            and np.median(drop[inside]) > 1e-5
        ]
        if len(points) >= 4:
            concavity = float(-np.polyfit(*np.transpose(points), 1)[0])

    return relief_and_slope | {
        "valley_depth_m": float(np.median((surroundings - z).ravel()[channel])),
        "profile_concavity": concavity,
        "junction_angle_deg": float(np.median(angles)) if len(angles) >= 5 else None,
        "channel_direction_spread": float(
            -np.sum(share[share > 0] * np.log(share[share > 0])) / np.log(18),
        ),
    }


def lake_metrics(lake: np.ndarray, spacing: float = SPACING_M) -> dict:
    """Size and shoreline irregularity of the largest lake (a circle scores about 1)."""
    from skimage.measure import find_contours

    labels, count = label(lake, np.ones((3, 3)))
    if not count:
        return {"lake_area_km2": None, "shoreline_development": None}
    largest = labels == np.bincount(labels.ravel())[1:].argmax() + 1
    area = largest.sum() * spacing**2
    contours = find_contours(np.pad(largest.astype(float), 1), 0.5)
    perimeter = max(
        np.linalg.norm(np.diff(c, axis=0), axis=1).sum() for c in contours
    ) * spacing
    return {
        "lake_area_km2": float(area / 1e6),
        "shoreline_development": float(perimeter / (2 * np.sqrt(np.pi * area))),
    }


def _resample(xy: np.ndarray, step: float, smooth: float) -> np.ndarray:
    arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
    target = np.arange(0, arc[-1], step)
    points = np.column_stack([np.interp(target, arc, xy[:, i]) for i in (0, 1)])
    if len(points) < 3:
        return points
    return gaussian_filter1d(points, smooth / step, axis=0, mode="nearest")


def sinuosity(lines: list[np.ndarray], window: float = 1000.0) -> float | None:
    """Median path length over straight distance, in windows along the main river."""
    ratios = []
    for line in lines:
        points = _resample(np.asarray(line, dtype=float), 10.0, 20.0)
        span = round(window / 10)
        for first in range(0, len(points) - span, 10):
            chord = np.linalg.norm(points[first + span] - points[first])
            ratios.append(window / max(chord, 1.0))
    return float(max(1.0, np.median(ratios))) if ratios else None


def meander_wavelength(line: np.ndarray, width: float) -> float | None:
    """Median straight distance spanning one full bend pair, between inflections."""
    points = _resample(np.asarray(line, dtype=float), width / 4, width)
    if len(points) < 8:
        return None
    first = np.gradient(points, axis=0)
    second = np.gradient(first, axis=0)
    curvature = first[:, 0] * second[:, 1] - first[:, 1] * second[:, 0]
    inflections = np.flatnonzero(np.diff(np.signbit(curvature)))
    if len(inflections) < 3:
        return None
    return float(np.median(np.linalg.norm(
        points[inflections[2:]] - points[inflections[:-2]], axis=1,
    )))
