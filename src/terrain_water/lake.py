"""Conservative level-pool routing with an implicit broad-crested weir outlet."""

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import brentq


@dataclass(frozen=True)
class LakeStep:
    storage_m3: float
    stage_m: float
    outflow_m3: float
    residual_m3: float


class Lake:
    """Fixed spill-footprint hypsometry, extrapolated vertically above the crest.

    This reservoir closure does not resolve floodplain expansion or lake currents.
    """

    def __init__(
        self,
        bed_m: NDArray[np.float64],
        cell_area_m2: float,
        spill_m: float,
        outlet_width_m: float,
        weir_coefficient: float,
    ) -> None:
        bed = np.asarray(bed_m, dtype=np.float64)
        if bed.ndim != 1 or not bed.size or not np.isfinite(bed).all():
            raise ValueError("Lake bed must be a nonempty finite 1D array")
        if any(
            not np.isfinite(v) or v <= 0
            for v in (cell_area_m2, outlet_width_m, weir_coefficient)
        ):
            raise ValueError("Lake area, outlet width, and weir coefficient must be positive")
        if not np.isfinite(spill_m) or spill_m < bed.max():
            raise ValueError("Spill stage must be at least the highest basin bed sample")
        self.bed = np.sort(bed)
        self.area = cell_area_m2
        self.spill = spill_m
        self.rating = outlet_width_m * weir_coefficient
        self._sum = np.concatenate(([0.0], np.cumsum(self.bed)))
        self._volumes = self.area * (
            self.bed * np.arange(len(self.bed)) - self._sum[:-1]
        )

    def volume(self, stage_m: float) -> float:
        if not np.isfinite(stage_m):
            raise ValueError("Stage must be finite")
        count = np.searchsorted(self.bed, stage_m, side="left")
        return float(self.area * (count * stage_m - self._sum[count]))

    def stage(self, storage_m3: float) -> float:
        if not np.isfinite(storage_m3) or storage_m3 < 0:
            raise ValueError("Storage must be finite and nonnegative")
        count = min(int(np.searchsorted(self._volumes, storage_m3, side="right")), len(self.bed))
        count = max(count, 1)
        return float((storage_m3 / self.area + self._sum[count]) / count)

    def discharge(self, storage_m3: float) -> float:
        return self.rating * max(self.stage(storage_m3) - self.spill, 0.0) ** 1.5

    def advance(self, storage_m3: float, inflow_m3: float, dt_seconds: float) -> LakeStep:
        if any(not np.isfinite(v) or v < 0 for v in (storage_m3, inflow_m3)):
            raise ValueError("Storage and inflow must be finite and nonnegative")
        if not np.isfinite(dt_seconds) or dt_seconds <= 0:
            raise ValueError("Hydraulic timestep must be positive and finite")
        available = storage_m3 + inflow_m3
        if not np.isfinite(available):
            raise ValueError("Available lake volume overflowed")
        if available == 0:
            return LakeStep(0.0, self.stage(0.0), 0.0, 0.0)
        storage = brentq(
            lambda v: v + dt_seconds * self.discharge(v) - available,
            0.0,
            available,
            xtol=1e-12,
            rtol=4 * np.finfo(float).eps,
        )
        outflow = dt_seconds * self.discharge(storage)
        residual = storage - storage_m3 + outflow - inflow_m3
        if abs(residual) > 1e-6 + available * 1e-10:
            raise RuntimeError(f"Lake water budget did not close: {residual} m3")
        return LakeStep(storage, self.stage(storage), outflow, residual)
