"""Depression filling shared by the landscape model and the measurements."""

from functools import lru_cache
from heapq import heappop, heappush

import numpy as np
from numba import njit


@njit(cache=True)
def flood(filled, neighbors, outlet):
    """Priority-flood from the outlets, filling `filled` in place.

    `neighbors` is (node, slot) padded with -1. Returns nodes from lowest to
    highest filled level, so every node follows the one it drains to.
    """
    seen = outlet.copy()
    queue = [(np.inf, 0)]
    queue.pop()
    for node in range(filled.size):
        if outlet[node]:
            heappush(queue, (filled[node], node))
    order = np.empty(filled.size, dtype=np.int64)
    count = 0
    while queue:
        level, node = heappop(queue)
        order[count] = node
        count += 1
        for slot in range(neighbors.shape[1]):
            other = neighbors[node, slot]
            if other >= 0 and not seen[other]:
                seen[other] = True
                # A nanometre keeps every computed slope above zero, even at elevation 0.
                filled[other] = max(filled[other], level + 1e-9)
                heappush(queue, (filled[other], other))
    return order[:count]


@lru_cache(maxsize=4)
def _grid_neighbors(rows: int, cols: int) -> np.ndarray:
    index = np.full((rows + 2, cols + 2), -1)
    index[1:-1, 1:-1] = np.arange(rows * cols).reshape(rows, cols)
    return np.stack([
        index[1 + dy:rows + 1 + dy, 1 + dx:cols + 1 + dx].ravel()
        for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx
    ], axis=1)


def fill_depressions(z: np.ndarray, outlet: np.ndarray) -> np.ndarray:
    """Fill a square grid's hollows, leaving a minimal gradient toward the outlets."""
    filled = np.array(z, dtype=np.float64).ravel()
    flood(filled, _grid_neighbors(*z.shape), np.asarray(outlet, dtype=np.bool_).ravel())
    return filled.reshape(z.shape)
