"""SI lengths and explicit geological-year/hydraulic-second time scales."""

import json
import math
from dataclasses import asdict, dataclass, fields
from pathlib import Path

SECONDS_PER_YEAR = 365.25 * 86400.0


@dataclass(frozen=True)
class Scenario:
    seed: int = 42
    size_m: float = 4000.0
    spacing_m: float = 8.0
    evolution_steps: int = 200
    evolution_step_years: float = 5.0
    precipitation_m_per_year: float = 1.0
    initial_alluvium_m: float = 1.0
    regional_slope: float = 0.03
    ridge_height_m: float = 180.0
    inherited_basin_depth_m: float = 35.0
    roughness_m: float = 4.0
    bedrock_erodibility: float = 0.00002
    sediment_erodibility: float = 0.0001
    settling_velocity_m_per_year: float = 1.0
    sediment_porosity: float = 0.3
    soil_transport_velocity_m_per_year: float = 0.01
    soil_transport_decay_depth_m: float = 1.0
    max_step_bed_change_m: float = 1.0
    snapshot_days: float = 30.0
    hydraulic_step_seconds: float = 3600.0
    initial_lake_capacity_fraction: float = 1.0
    outlet_width_m: float = 8.0
    weir_coefficient_m_half_per_second: float = 1.7
    channel_threshold_area_m2: float = 100000.0
    terrain_template: str = "valley_lake"

    def __post_init__(self) -> None:
        if self.terrain_template not in ("valley_lake", "floodplain_oxbow"):
            raise ValueError("terrain_template must be valley_lake or floodplain_oxbow")
        for name in ("seed", "evolution_steps"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        for field in fields(self):
            if field.name in ("seed", "evolution_steps", "terrain_template"):
                continue
            value = getattr(self, field.name)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{field.name} must be a finite number")
            if value < 0:
                raise ValueError(f"{field.name} must be nonnegative")
        for name in (
            "size_m", "spacing_m", "evolution_step_years",
            "soil_transport_decay_depth_m", "max_step_bed_change_m",
            "hydraulic_step_seconds", "outlet_width_m",
            "weir_coefficient_m_half_per_second",
        ):
            if getattr(self, name) == 0:
                raise ValueError(f"{name} must be positive")
        if not 0 <= self.sediment_porosity < 1:
            raise ValueError("sediment_porosity must be in [0, 1)")
        if not 0 <= self.initial_lake_capacity_fraction <= 1:
            raise ValueError("initial_lake_capacity_fraction must be in [0, 1]")
        intervals = self.size_m / self.spacing_m
        if intervals < 8 or not math.isclose(
            intervals, round(intervals), rel_tol=0, abs_tol=1e-9
        ):
            raise ValueError("size_m must be an integer multiple of spacing_m, at least 8 cells")
        diffusivity = self.soil_transport_velocity_m_per_year * self.soil_transport_decay_depth_m
        if diffusivity and self.evolution_step_years > self.spacing_m**2 / (4 * diffusivity):
            raise ValueError("evolution_step_years exceeds the explicit diffusion stability limit")

    @classmethod
    def load(cls, path: Path) -> "Scenario":
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Scenario must be a JSON object")
        unknown = set(data) - {field.name for field in fields(cls)}
        if unknown:
            raise ValueError(f"Unknown scenario fields: {', '.join(sorted(unknown))}")
        return cls(**data)

    def to_dict(self) -> dict:
        return asdict(self)
