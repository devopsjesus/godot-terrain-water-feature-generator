"""Physical acceptance checks for the full-momentum local CPU solver."""

import numpy as np
import pytest

from terrain_water.hydraulics import evolve_checked, rectangular_domain, stoker_solution


def closed(domain):
    from anuga import Reflective_boundary

    wall = Reflective_boundary(domain)
    domain.set_boundary({tag: wall for tag in domain.get_boundary_tags()})
    return domain


def test_still_water_over_nonflat_bed():
    d = closed(rectangular_domain(20, 10, 40, 20))
    d.set_quantity("elevation", lambda x, y: 0.2 * np.cos(x / 8) * np.cos(y / 5))
    d.set_quantity("stage", 1.0)
    d.set_quantity("friction", 0.03)
    result = evolve_checked(d, 10, 1)
    assert np.max(np.abs(d.quantities["stage"].centroid_values - 1)) < 1e-10
    assert np.max(np.abs(d.quantities["xmomentum"].centroid_values)) < 1e-9
    assert np.max(np.abs(d.quantities["ymomentum"].centroid_values)) < 1e-9
    assert abs(result["mixture_volume_residual_m3"]) < 1e-8


def test_nonlinear_dam_break_converges_in_depth_and_momentum():
    errors = []
    for nx in (100, 200):
        d = closed(rectangular_domain(nx, 4, 100, 4))
        d.set_quantity("elevation", 0)
        d.set_quantity("friction", 0)
        d.set_quantity("stage", lambda x, y: np.where(x < 50, 2.0, 1.0))
        result = evolve_checked(d, 3, 1)
        h, hu = stoker_solution(d.centroid_coordinates[:, 0], 3, 50, gravity_m_s2=d.g)
        errors.append(np.array([
            np.average(np.abs(d.quantities["stage"].centroid_values - h), weights=d.areas),
            np.average(np.abs(d.quantities["xmomentum"].centroid_values - hu), weights=d.areas),
        ]))
        assert abs(result["mixture_volume_residual_m3"]) < 1e-8
        assert result["minimum_depth_m"] > 0.99
    assert np.all(errors[1] < 0.8 * errors[0]), errors
    assert errors[1][0] < 0.02
    assert errors[1][1] < 0.08


def test_full_momentum_solver_maintains_analytical_manning_flow():
    d = rectangular_domain(40, 4, 200, 10)
    from anuga import Dirichlet_boundary, Reflective_boundary

    slope, depth, roughness = 0.001, 0.5, 0.03
    discharge_per_width = depth ** (5 / 3) * np.sqrt(slope) / roughness
    d.set_quantity("elevation", lambda x, y: -slope * x)
    d.set_quantity("stage", lambda x, y: depth - slope * x)
    d.set_quantity("xmomentum", discharge_per_width)
    d.set_quantity("friction", roughness)
    wall = Reflective_boundary(d)
    d.set_boundary({
        "left": Dirichlet_boundary([depth, discharge_per_width, 0]),
        "right": Dirichlet_boundary([depth - slope * 200, discharge_per_width, 0]),
        "top": wall, "bottom": wall,
    })
    result = evolve_checked(d, 30, 1)
    np.testing.assert_allclose(
        d.quantities["xmomentum"].centroid_values, discharge_per_width,
        rtol=0.01, atol=0,
    )
    np.testing.assert_allclose(
        d.quantities["stage"].centroid_values - d.quantities["elevation"].centroid_values,
        depth, rtol=0.01, atol=0,
    )
    assert abs(result["mixture_volume_residual_m3"]) < 1e-8


def test_settling_conserves_solids_and_liquid_including_pores():
    d = closed(rectangular_domain(8, 4, 16, 8))
    d.set_quantity("elevation", 0)
    d.set_quantity("stage", 1)
    d.set_quantity("friction", 0)
    d.initialize_sediment_operator(porosity=0.3, morphological_factor=1)
    d.add_sediment_fraction("sand", diameter=2e-4, initial_concentration=0.01)
    d.set_deposition(adaptation="none")
    result = evolve_checked(d, 5, 0.5)
    assert result["maximum_bed_change_m"] > 1e-4
    assert result["suspended_solid_volume_m3"] < result["initial_suspended_solid_volume_m3"]
    assert abs(result["solid_volume_residual_m3"]) < 1e-10
    assert abs(result["liquid_including_pores_change_m3"]) < 1e-10
    assert result["column_volume_m3"] < result["initial_column_volume_m3"]
    np.testing.assert_allclose(d.quantities["stage"].centroid_values, 1, atol=1e-12, rtol=0)


@pytest.mark.parametrize("bedload", [False, True])
def test_shear_moves_finite_alluvium_conservatively(bedload):
    d = closed(rectangular_domain(30, 8, 60, 16))
    x = d.centroid_coordinates[:, 0]
    d.set_quantity("elevation", -0.01 * x, location="centroids")
    d.set_quantity("stage", -0.01 * x + 0.6, location="centroids")
    d.set_quantity("xmomentum", 1.2)
    d.set_quantity("friction", 0.03)
    d.initialize_sediment_operator(porosity=0.3, morphological_factor=1)
    d.add_sediment_fraction("sand", diameter=3e-4)
    d.set_deposition(adaptation="none")
    base = -0.01 * x - 0.5
    d.set_erodible_base(elevation=base)
    if bedload:
        d.set_bedload("wong_parker_eq24", min_depth=10 * 3e-4)
    result = evolve_checked(d, 5, 0.25, erodible_base_m=base)
    assert result["maximum_bed_change_m"] > 1e-4
    assert result["suspended_solid_volume_m3"] > 0
    assert abs(result["solid_volume_residual_m3"]) < 1e-9


def test_closed_bedload_moves_solids_without_suspended_exchange():
    d = closed(rectangular_domain(20, 4, 40, 8))
    d.set_quantity("elevation", 0)
    d.set_quantity("stage", 1)
    d.set_quantity("xmomentum", 2)
    d.set_quantity("friction", 0.03)
    d.initialize_sediment_operator(porosity=0.3, morphological_factor=1)
    d.add_sediment_fraction("sand", diameter=1e-3, tau_c_star=1e6)
    d.set_deposition(law="threshold", tau_d=0, adaptation="none")
    d.set_bedload("wong_parker_eq24", min_depth=0.01)
    result = evolve_checked(d, 1, 0.1)
    assert result["suspended_solid_volume_m3"] == 0
    assert result["maximum_bed_change_m"] > 1e-6
    assert abs(result["bed_displacement_volume_m3"]) < 1e-10
    assert abs(result["solid_volume_residual_m3"]) < 1e-10


@pytest.mark.parametrize("base_at_bed", [False, True])
def test_prescribed_bedload_supply_is_integrated_even_at_an_exhausted_base(base_at_bed):
    d = closed(rectangular_domain(8, 4, 16, 8))
    d.set_quantity("elevation", 0)
    d.set_quantity("stage", 1)
    d.set_quantity("friction", 0)
    d.initialize_sediment_operator(porosity=0.3, morphological_factor=1)
    d.add_sediment_fraction("sand", diameter=1e-3, tau_c_star=1e6)
    d.set_deposition(law="threshold", tau_d=0, adaptation="none")
    base = np.zeros(len(d.areas)) if base_at_bed else None
    if base_at_bed:
        d.set_erodible_base(elevation=base)
    d.set_bedload("wong_parker_eq24", supply={"left": 2e-6})
    result = evolve_checked(d, 2, 0.1, erodible_base_m=base)
    assert result["boundary_bedload_solid_inflow_m3"] == pytest.approx(2e-6 * 8 * 2)
    assert result["boundary_suspended_solid_inflow_m3"] == 0
    assert result["suspended_solid_volume_m3"] == 0
    assert abs(result["solid_volume_residual_m3"]) < 1e-10
    assert abs(result["column_bed_geometric_residual_m3"]) < 1e-10
    assert result["mixture_volume_residual_m3"] == pytest.approx(-2e-6 * 8 * 2, abs=1e-10)
    assert result["liquid_volume_residual_m3"] == pytest.approx(-2e-6 * 8 * 2, abs=1e-10)


def test_open_bedload_outflow_uses_the_native_transport_vector():
    d = rectangular_domain(8, 4, 16, 8)
    from anuga import Dirichlet_boundary, Reflective_boundary

    d.set_quantity("elevation", 0)
    d.set_quantity("stage", 1)
    d.set_quantity("xmomentum", 1)
    d.set_quantity("friction", 0)
    wall = Reflective_boundary(d)
    flow = Dirichlet_boundary([1, 1, 0])
    d.set_boundary({"left": flow, "right": flow, "top": wall, "bottom": wall})
    d.initialize_sediment_operator(porosity=0.3, morphological_factor=1)
    d.add_sediment_fraction("sand", diameter=1e-3)
    d.set_bedload("grass", K=0.001, open_boundaries=["right"], supply={"left": 0.0005})
    dt = 0.001
    result = evolve_checked(d, dt, dt)
    expected = (0.0005 - 0.001 * 1**3) * 8 * dt
    assert result["boundary_bedload_solid_inflow_m3"] == pytest.approx(expected)
    assert result["bed_displacement_volume_m3"] == pytest.approx(expected / 0.7)
    assert abs(result["solid_volume_residual_m3"]) < 1e-10


def test_open_bedload_does_not_hide_stage_held_liquid_loss():
    d = closed(rectangular_domain(8, 4, 16, 8))
    d.set_quantity("elevation", 0)
    d.set_quantity("stage", 1)
    d.set_quantity("friction", 0)
    d.add_sediment_fraction("sand", diameter=1e-3)
    d.set_bedload("wong_parker_eq24", supply={"left": 0.001})
    with pytest.warns(RuntimeWarning, match="not liquid-conservation validated"):
        result = evolve_checked(d, 1, 0.1)
    assert result["liquid_volume_residual_m3"] == pytest.approx(-0.001 * 8, abs=1e-10)
    assert abs(result["solid_volume_residual_m3"]) < 1e-10


def test_suspended_erosion_exhausts_but_does_not_cross_thin_alluvium():
    d = closed(rectangular_domain(20, 4, 40, 8))
    d.set_quantity("elevation", 0)
    d.set_quantity("stage", 1)
    d.set_quantity("xmomentum", 2)
    d.set_quantity("friction", 0.03)
    d.initialize_sediment_operator(porosity=0.3, morphological_factor=1)
    d.add_sediment_fraction("sand", diameter=3e-4)
    d.set_deposition(adaptation="none")
    base = np.full(len(d.areas), -1e-5)
    d.set_erodible_base(elevation=base)
    result = evolve_checked(d, 1, 0.05, erodible_base_m=base)
    remaining = d.quantities["elevation"].centroid_values - base
    assert remaining.min() == pytest.approx(0, abs=1e-12)
    assert np.all(remaining >= -1e-12)
    assert abs(result["solid_volume_residual_m3"]) < 1e-10


@pytest.mark.parametrize("critical_shear_pa", [0.1, 1e6])
def test_cohesive_exchange_matches_dimensional_excess_shear_law(critical_shear_pa):
    d = closed(rectangular_domain(20, 8, 40, 16))
    d.set_quantity("elevation", 0)
    d.set_quantity("stage", 1)
    d.set_quantity("xmomentum", 2)
    d.set_quantity("friction", 0.03)
    d.initialize_sediment_operator(porosity=0.3, morphological_factor=1)
    d.add_sediment_fraction("silt", diameter=6.5e-5)
    coefficient = 5e-7
    d.set_bed_material("cohesive", tau_crit=critical_shear_pa, K_e=coefficient)
    d.set_deposition(law="threshold", tau_d=0, adaptation="none")
    dt = 0.001
    evolve_checked(d, dt, dt)
    shear = 1000 * d.g * 0.03**2 * 2**2
    expected_dz = -coefficient * max(shear - critical_shear_pa, 0) * dt / (1 - 0.3)
    x, y = d.centroid_coordinates.T
    interior = (x > 12) & (x < 28) & (y > 4) & (y < 12)
    np.testing.assert_allclose(
        d.quantities["elevation"].centroid_values[interior],
        expected_dz, rtol=0.002, atol=1e-13,
    )
