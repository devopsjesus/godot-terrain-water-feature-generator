"""River bends grown by curvature-driven bank erosion (Howard and Knutson, 1984).

Uses meanderpy's migration, cutoff and resampling functions. Its own driver
assumes uniform banks, so the loop here slows each bend by how high the bank it
is eating into stands above the water: valley walls confine the river.
"""

from collections.abc import Callable

import numpy as np
from scipy.ndimage import gaussian_filter1d, map_coordinates
from scipy.spatial import cKDTree

GRAVITY = 9.81
STEP = 0.15  # largest bank retreat per step, in point spacings
# Natural bends rarely turn tighter than this: erosion moves past the apex and
# widens them (Hickin and Nanson, 1975). The migration law alone does not, and
# folds a channel into a corner where a growing bend meets a fixed end.
MINIMUM_RADIUS_WIDTHS = 1.5


def _ease_tight_bends(x: np.ndarray, y: np.ndarray, radius: float) -> tuple[np.ndarray, np.ndarray]:
    """Relax points that turn tighter than `radius`, keeping both ends where they are."""
    path = np.column_stack((x, y))
    for _ in range(500):
        step = np.diff(path, axis=0)
        length = np.maximum(np.linalg.norm(step, axis=1), 1e-9)
        turn = np.arccos(np.clip(
            np.sum(step[1:] * step[:-1], axis=1) / (length[1:] * length[:-1]), -1, 1,
        ))
        tight = turn * radius > (length[1:] + length[:-1]) / 2
        if not tight.any():
            break
        # Neighbours move too, so that a corner spreads out instead of shifting along.
        tight = np.convolve(tight, np.ones(3), mode="same") > 0
        middle = (path[:-2] + path[2:]) / 2
        path[1:-1][tight] += 0.5 * (middle - path[1:-1])[tight]
    return path[:, 0], path[:, 1]


def migrate(
    xy: np.ndarray, width: float, depth: float, level: np.ndarray, ground: np.ndarray,
    blocked: np.ndarray, spacing: float, retreat_widths: float, roughness: float,
    flow: float, rng: np.random.Generator, valid: Callable[[np.ndarray], bool],
) -> tuple[np.ndarray, int]:
    """Let a channel with fixed ends migrate; return its new path and the cutoff count.

    `retreat_widths` is how far the most active bend travels if nothing confines it.
    `roughness` is Manning's n; with depth it sets friction, and so bend length.
    Stretches steeper than the meandering limit for `flow` (m3/s) stay put.
    Migration stops at the last path that `valid` accepts.
    """
    from meanderpy.meanderpy import (
        compute_curvature,
        compute_derivatives,
        compute_migration_rate,
        cut_off_cutoffs,
        resample_centerline,
    )

    step_m = max(width / 2, 4.0)
    arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
    if arc[-1] < 12 * width:
        return xy, 0  # too short for a bend between its fixed ends
    original = cKDTree(xy)
    # Leopold and Wolman (1957): channels meander below a slope of 0.012 Q^-0.44.
    slope = gaussian_filter1d(
        -np.gradient(level) / np.maximum(np.gradient(arc), 1e-9),
        max(5 * width / max(arc[-1] / (len(arc) - 1), 1e-9), 1), mode="nearest",
    )
    gentle = np.clip(2 - slope / (0.012 * flow**-0.44), 0, 1)
    if not np.any(gentle):
        return xy, 0
    target = np.linspace(0, arc[-1], int(np.ceil(arc[-1] / step_m)) + 1)
    x, y = (np.interp(target, arc, xy[:, i]) for i in (0, 1))
    limit = (np.array(ground.shape[::-1]) - 1) * spacing

    def taper(x, y):
        along = np.r_[0, np.cumsum(np.hypot(np.diff(x), np.diff(y)))]
        return np.clip(np.minimum(along, along[-1] - along) / (3 * width), 0, 1)

    # Small random irregularities for the bends to grow from.
    noise = gaussian_filter1d(rng.standard_normal(len(x)), 1.5 * width / step_m)
    noise *= 0.2 * width / max(noise.std(), 1e-12) * taper(x, y)
    noise *= gentle[original.query(np.column_stack((x, y)))[1]]
    tangent = np.column_stack((np.gradient(x), np.gradient(y)))
    tangent /= np.linalg.norm(tangent, axis=1)[:, None]
    x, y = x - tangent[:, 1] * noise, y + tangent[:, 0] * noise

    z = np.zeros_like(x)
    cutoffs = 0
    accepted = xy, 0
    reference = depth + 0.5
    friction = GRAVITY * roughness**2 / depth ** (1 / 3)
    steps = int(np.ceil(retreat_widths * width / (STEP * step_m)))
    for step in range(1, steps + 1):
        dx, dy, _, ds, s = compute_derivatives(x, y, z)
        curvature = width * compute_curvature(x, y)
        rate = compute_migration_rate(0, len(x), ds, 2 * friction / depth, curvature)
        sinuosity = s[-1] / max(np.hypot(x[-1] - x[0], y[-1] - y[0]), step_m)
        rate = rate * sinuosity ** (-2 / 3)
        # The fastest point, were its bank free, sets how much time this step covers.
        rate /= max(np.abs(rate).max(), 1e-12)
        move = np.column_stack((rate * dy / ds, -rate * dx / ds)) * STEP * step_m
        outward = move / np.maximum(np.linalg.norm(move, axis=1), 1e-12)[:, None]
        bank = np.column_stack((x, y)) + outward * width / 2
        cells = bank[:, ::-1].T / spacing
        height = map_coordinates(ground, cells, order=1, mode="nearest")
        nearest = original.query(np.column_stack((x, y)))[1]
        height -= level[nearest]
        free = gentle[nearest] * (reference / np.maximum(height, reference)) ** 2
        outside = np.any((bank < width) | (bank > limit - width), axis=1)
        wet = map_coordinates(blocked.astype(float), cells, order=0, mode="nearest") > 0
        move *= (free * taper(x, y) * ~(outside | wet))[:, None]
        x, y = x + move[:, 0], y + move[:, 1]
        if len(x) > 25 + 4 * width / step_m:
            x, y, z, removed, _, _ = cut_off_cutoffs(x, y, z, s, 2 * width, step_m)
            cutoffs += len(removed)
        x, y, z, *_ = resample_centerline(x, y, z, step_m)
        x, y, z = np.asarray(x), np.asarray(y), np.asarray(z)
        if step % 5 == 0 or step == steps:
            x, y = _ease_tight_bends(x, y, MINIMUM_RADIUS_WIDTHS * width)
            path = np.column_stack((x, y))
            if not valid(path):
                break
            accepted = path, cutoffs
    return accepted
