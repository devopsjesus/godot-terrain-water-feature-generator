"""Catchment evolution followed by fixed-terrain reservoir-network routing."""

from dataclasses import dataclass

import numpy as np
from landlab import RasterModelGrid
from landlab.components import (
    DepthDependentDiffuser,
    FlowAccumulator,
    SpaceLargeScaleEroder,
)
from scipy.ndimage import gaussian_filter
from scipy.spatial import cKDTree

from terrain_water.lake import Lake
from terrain_water.scenario import SECONDS_PER_YEAR, Scenario


@dataclass
class Result:
    scenario: Scenario
    grid: RasterModelGrid
    initial_elevation: np.ndarray
    lakes: list[dict]
    diagnostics: dict


def _floodplain_landforms(
    scenario: Scenario, x: np.ndarray, y: np.ndarray, perturbation: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(scenario.seed)
    phase = rng.uniform(-0.7, 0.7)
    amplitude = rng.uniform(0.055, 0.085)
    side = rng.choice((-1, 1))

    def center(t):
        return 0.5 + np.sin(np.pi * t) * (
            amplitude * np.sin(2 * np.pi * 1.4 * t + phase)
            + 0.018 * np.sin(2 * np.pi * 2.8 * t - phase)
        )

    distance = np.abs(x - center(y))
    elevation = (
        scenario.regional_slope * y * scenario.size_m
        + scenario.ridge_height_m * (np.maximum(distance - 0.22, 0) / 0.28)**2
        + 0.7 * distance
        + 0.22 * np.exp(-((distance - 0.025) / 0.009)**2) * np.sin(3 * np.pi * y)**2
        # A flat invert prevents grid-phase ripples from becoming artificial ponds.
        - 1.4 * np.exp(-(np.maximum(distance - 0.003, 0) / 0.005)**4)
        + scenario.roughness_m * perturbation * (1 - np.exp(-(distance / 0.015)**4))
    )
    wetland = np.zeros_like(elevation)
    for location, bank in ((0.24, -side), (0.72, side), (0.85, -side)):
        across = x - center(y) - bank * rng.uniform(0.05, 0.09)
        swale = np.exp(-(across / 0.025)**2 - ((y - location) / 0.12)**2)
        elevation -= 0.22 * swale
        wetland = np.maximum(wetland, swale)

    lake_y = rng.uniform(0.48, 0.57)
    lake_x = center(lake_y) + side * rng.uniform(0.13, 0.16)
    theta = np.linspace(-1.7, 1.7, 257)
    oxbow = np.column_stack((
        lake_x + side * 0.045 * np.cos(theta),
        lake_y + 0.085 * np.sin(theta),
    ))
    points = np.column_stack((x, y))
    lake_distance, _ = cKDTree(oxbow).query(points)
    elevation -= scenario.inherited_basin_depth_m * np.exp(-(lake_distance / 0.018)**2)
    wetland = np.maximum(
        wetland, np.exp(-((lake_distance - 0.028) / 0.012)**2),
    )

    start = oxbow[0]
    end_y = start[1] - 0.07
    end = np.array([center(end_y), end_y])
    vector = end - start
    t = np.clip((points - start) @ vector / (vector @ vector), 0, 1)
    connector_distance = np.linalg.norm(points - start - t[:, None] * vector, axis=1)
    floor = (
        (scenario.regional_slope * start[1] * scenario.size_m - 0.65) * (1 - t)
        + (scenario.regional_slope * end_y * scenario.size_m - 1.4) * t
    )
    notch = floor + 1.2 * (connector_distance / 0.005)**4
    elevation = np.minimum(elevation, notch)
    return elevation, wetland


def initial_grid(scenario: Scenario) -> RasterModelGrid:
    side = round(scenario.size_m / scenario.spacing_m) + 1
    grid = RasterModelGrid((side, side), xy_spacing=scenario.spacing_m)
    x = grid.x_of_node / scenario.size_m
    y = grid.y_of_node / scenario.size_m
    perturbation = gaussian_filter(
        np.random.default_rng(scenario.seed).normal(size=(side, side)),
        sigma=max(side / 32.0, 1.0),
        mode="reflect",
    ).ravel()
    perturbation -= perturbation.mean()
    perturbation /= perturbation.std()
    elevation = (
        scenario.regional_slope * grid.y_of_node
        + scenario.ridge_height_m * np.abs(2 * x - 1) ** 1.5
        - scenario.inherited_basin_depth_m
        * np.exp(-((x - 0.5) / 0.16) ** 2 - ((y - 0.45) / 0.16) ** 2)
        + scenario.roughness_m * perturbation
    )
    if scenario.terrain_template == "floodplain_oxbow":
        elevation, wetland = _floodplain_landforms(scenario, x, y, perturbation)
        grid.add_field("landform__wetland_candidate_weight", wetland, at="node")
    grid.add_field("topographic__elevation", elevation, at="node")
    grid.add_field(
        "bedrock__elevation", elevation - scenario.initial_alluvium_m, at="node"
    )
    grid.add_full("soil__depth", scenario.initial_alluvium_m, at="node")
    grid.add_zeros("soil_production__rate", at="node")
    grid.add_full("water__unit_flux_in", scenario.precipitation_m_per_year, at="node")
    grid.set_closed_boundaries_at_grid_edges(True, True, True, True)
    outlet = side // 2
    grid.status_at_node[outlet] = grid.BC_NODE_IS_FIXED_VALUE
    grid.at_node["topographic__elevation"][outlet] = elevation.min() - 1.0
    grid.at_node["bedrock__elevation"][outlet] = (
        grid.at_node["topographic__elevation"][outlet] - scenario.initial_alluvium_m
    )
    return grid


def _inventory(grid: RasterModelGrid, porosity: float) -> float:
    core = grid.core_nodes
    return float(
        np.sum(
            grid.at_node["bedrock__elevation"][core]
            + (1 - porosity) * grid.at_node["soil__depth"][core]
        ) * grid.dx**2
    )


def _check_state(grid: RasterModelGrid) -> None:
    for name in ("topographic__elevation", "bedrock__elevation", "soil__depth"):
        if not np.isfinite(grid.at_node[name]).all():
            raise RuntimeError(f"Nonfinite simulation field: {name}")
    if np.any(grid.at_node["soil__depth"] < 0):
        raise RuntimeError("Negative alluvium depth; reduce the geological timestep")
    if not np.allclose(
        grid.at_node["topographic__elevation"],
        grid.at_node["bedrock__elevation"] + grid.at_node["soil__depth"],
        rtol=0, atol=1e-8,
    ):
        raise RuntimeError("Elevation does not equal bedrock plus alluvium")


def simulate(scenario: Scenario) -> Result:
    grid = initial_grid(scenario)
    initial = grid.at_node["topographic__elevation"].copy()
    router = FlowAccumulator(
        grid, flow_director="D8", depression_finder="DepressionFinderAndRouter"
    )
    router.run_one_step()
    erosion = SpaceLargeScaleEroder(
        grid,
        K_br=scenario.bedrock_erodibility,
        K_sed=scenario.sediment_erodibility,
        phi=scenario.sediment_porosity,
        F_f=0.0,
        H_star=1.0,
        v_s=scenario.settling_velocity_m_per_year,
        m_sp=0.5,
        n_sp=1.0,
    )
    diffusion = DepthDependentDiffuser(
        grid,
        soil_transport_velocity=scenario.soil_transport_velocity_m_per_year,
        soil_transport_decay_depth=scenario.soil_transport_decay_depth_m,
    )
    initial_inventory = _inventory(grid, scenario.sediment_porosity)
    exported_solid = 0.0
    transported_solid = 0.0
    residual = 0.0
    for step in range(scenario.evolution_steps):
        before = grid.at_node["topographic__elevation"].copy()
        soil_before = grid.at_node["soil__depth"].copy()
        diffusion.run_one_step(scenario.evolution_step_years)
        divergence = grid.calc_flux_div_at_node(grid.at_link["soil__flux"])
        predicted_soil = soil_before - divergence * scenario.evolution_step_years
        if np.any(predicted_soil[grid.core_nodes] < 0):
            raise RuntimeError(
                f"Step {step}: hillslope transport exhausted alluvium; "
                "reduce evolution_step_years"
            )
        hillslope_export = float(
            divergence[grid.core_nodes].sum() * grid.dx**2
            * scenario.evolution_step_years * (1 - scenario.sediment_porosity)
        )
        router.run_one_step()
        wash, bedload = erosion.run_one_step(scenario.evolution_step_years)
        exported_solid += hillslope_export + wash + bedload
        transported_solid += abs(hillslope_export) + abs(wash) + abs(bedload)
        _check_state(grid)
        change = float(np.max(np.abs(grid.at_node["topographic__elevation"] - before)))
        if change > scenario.max_step_bed_change_m:
            raise RuntimeError(
                f"Step {step}: bed changed {change:.4g} m; reduce evolution_step_years"
            )
        residual = _inventory(grid, scenario.sediment_porosity) - initial_inventory + exported_solid
        if abs(residual) > 1e-5 + 0.001 * transported_solid:
            raise RuntimeError(
                f"Step {step}: solids budget residual {residual:.6g} m3; "
                "reduce evolution_step_years (possible hillslope depth clipping)"
            )
    router.run_one_step()
    lake_records, water_budget = _route_lakes(grid, router, scenario)
    return Result(
        scenario, grid, initial, lake_records,
        {
            "terrain_template": scenario.terrain_template,
            "evolution_years": scenario.evolution_steps * scenario.evolution_step_years,
            "active_catchment_area_m2": float(len(grid.core_nodes) * grid.dx**2),
            "solid_boundary_export_m3": exported_solid,
            "solid_budget_residual_m3": residual,
            "solid_budget_scale_m3": transported_solid,
            "water": water_budget,
        },
    )


def _route_lakes(
    grid: RasterModelGrid, router: FlowAccumulator, scenario: Scenario
) -> tuple[list[dict], dict]:
    finder = router.depression_finder
    codes = finder.lake_codes
    outlets = np.asarray(finder.lake_outlets, dtype=np.int64)
    receivers = grid.at_node["flow__receiver_node"]
    order = grid.at_node["flow__upstream_node_order"]
    bed = grid.at_node["topographic__elevation"]
    label = np.full(grid.number_of_nodes, -1, dtype=np.int64)
    models = []
    for index, (code, outlet) in enumerate(zip(codes, outlets, strict=True)):
        mask = finder.lake_map == code
        label[mask] = index
        models.append(
            Lake(
                bed[mask], grid.dx**2, float(bed[outlet]),
                scenario.outlet_width_m, scenario.weir_coefficient_m_half_per_second,
            )
        )
    destination = label.copy()
    for node in order:
        if destination[node] < 0 and receivers[node] != node:
            destination[node] = destination[receivers[node]]
    area = np.bincount(
        destination[grid.core_nodes] + 1,
        weights=np.full(len(grid.core_nodes), grid.dx**2),
        minlength=len(models) + 1,
    )
    downstream = destination[outlets]
    ranks = np.empty(grid.number_of_nodes, dtype=np.int64)
    ranks[order] = np.arange(grid.number_of_nodes)
    lake_order = np.argsort(ranks[outlets])[::-1]
    position = {int(index): i for i, index in enumerate(lake_order)}
    for index, target in enumerate(downstream):
        if target >= 0 and position[index] >= position[int(target)]:
            raise RuntimeError("Lake routing graph is cyclic or has an invalid outlet")
    storages = np.array(
        [model.volume(model.spill) for model in models]
    ) * scenario.initial_lake_capacity_fraction
    initial_storage = float(storages.sum())
    input_volume = 0.0
    domain_outflow = 0.0
    elapsed = 0.0
    duration = scenario.snapshot_days * 86400.0
    rain = scenario.precipitation_m_per_year / SECONDS_PER_YEAR
    lake_outflow = np.zeros(len(models))
    while elapsed < duration:
        dt = min(scenario.hydraulic_step_seconds, duration - elapsed)
        incoming = area[1:] * rain * dt
        exported = area[0] * rain * dt
        input_volume += float(area.sum() * rain * dt)
        for index in lake_order:
            result = models[index].advance(float(storages[index]), float(incoming[index]), dt)
            storages[index] = result.storage_m3
            lake_outflow[index] += result.outflow_m3
            if downstream[index] < 0:
                exported += result.outflow_m3
            else:
                incoming[downstream[index]] += result.outflow_m3
        domain_outflow += exported
        elapsed += dt
    water_residual = float(storages.sum()) - initial_storage + domain_outflow - input_volume
    if abs(water_residual) > 1e-5 + 0.001 * (initial_storage + input_volume):
        raise RuntimeError(f"Catchment water budget did not close: {water_residual} m3")
    water_elevation = bed.copy()
    depth = np.zeros(grid.number_of_nodes)
    records = []
    for index, model in enumerate(models):
        stage = model.stage(float(storages[index]))
        mask = label == index
        depth[mask] = np.maximum(stage - bed[mask], 0.0)
        water_elevation[mask] = np.maximum(stage, bed[mask])
        records.append({
            "id": index, "pit_node": int(codes[index]), "outlet_node": int(outlets[index]),
            "downstream_lake": int(downstream[index]), "stage_m": stage,
            "spill_m": model.spill, "storage_m3": float(storages[index]),
            "outflow_m3": float(lake_outflow[index]),
            "direct_contributing_area_m2": float(area[index + 1]),
        })
    grid.add_field("lake__id", label, at="node")
    grid.add_field("lake__water_depth", depth, at="node")
    grid.add_field("lake__water_elevation", water_elevation, at="node")
    return records, {
        "initial_storage_m3": initial_storage, "final_storage_m3": float(storages.sum()),
        "precipitation_m3": input_volume, "boundary_outflow_m3": domain_outflow,
        "budget_residual_m3": water_residual, "duration_seconds": duration,
        "evaporation_m3": 0.0, "seepage_m3": 0.0,
    }
