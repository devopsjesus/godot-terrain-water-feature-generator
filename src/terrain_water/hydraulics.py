"""CPU full-momentum hydraulics with explicit mixture and solids accounting."""

import sys
import warnings
from collections.abc import Callable
from contextlib import redirect_stdout
from importlib.metadata import version
from typing import TYPE_CHECKING

import numpy as np
from scipy.optimize import brentq

if TYPE_CHECKING:
    from anuga import Domain


def rectangular_domain(
    nx: int, ny: int, length_m: float, width_m: float,
    origin: tuple[float, float] = (0.0, 0.0),
) -> "Domain":
    with redirect_stdout(sys.stderr):
        import anuga

    domain = anuga.rectangular_cross_domain(
        nx, ny, len1=length_m, len2=width_m, origin=origin,
    )
    domain.set_flow_algorithm("DE0")
    domain.set_low_froude(0)
    domain.set_compute_mode("legacy", strict=True)
    domain.set_omp_num_threads(1, verbose=False)
    domain.store = False
    return domain


def _bedload_boundary_ledger(domain: "Domain") -> Callable[[], float]:
    """Integrate native boundary transport per fractional step, independently of dz.

    Reads the limited transport vectors and exhaustion flags left by ANUGA
    4.2.0's core_apply_bedload, upstream commit 44ed9a1. No flux or bed is changed.
    """
    from anuga import Operator
    from anuga.shallow_water.shallow_water_domain import MULTIPROCESSOR_OPENMP

    if (
        version("anuga") != "4.2.0" or domain.numproc != 1
        or domain.multiprocessor_mode != MULTIPROCESSOR_OPENMP
    ):
        raise ValueError("The bedload ledger requires ANUGA 4.2.0 serial legacy CPU mode")
    if domain.n_sediment_classes == 0:
        raise ValueError("Bedload requires a registered sediment fraction")
    total = 0.0

    class BoundaryFluxLedger(Operator):
        def __call__(self):
            nonlocal total
            if not domain.sediment_bedload_mode or not domain.sediment_bed_evolution:
                return
            ids = np.flatnonzero(domain.sediment_bedload_open)
            cells = domain.boundary_cells[ids]
            edges = domain.boundary_edges[ids]
            normal = domain.normals.reshape(-1, 3, 2)[cells, edges]
            flux = (
                domain.sediment_qbx[cells] * normal[:, 0]
                + domain.sediment_qby[cells] * normal[:, 1]
            )
            supply = domain.sediment_bedload_supply[ids]
            prescribed = supply >= 0
            if domain.sediment_has_z_base:
                if np.any(
                    domain.quantities["elevation"].centroid_values
                    < domain.sediment_z_base - 1e-8
                ):
                    raise RuntimeError("Native bedload crossed the finite erodible base")
                exhausted = domain.sediment_bed_exhausted[cells].astype(bool)
                flux[(flux > 0) & exhausted] = 0.0
            # A prescribed supply overrides transport and exhaustion at its edge.
            flux[prescribed] = -supply[prescribed]
            if not np.isfinite(flux).all():
                raise RuntimeError("Nonfinite native bedload boundary flux")
            total -= float(
                np.sum(flux * domain.edgelengths[cells, edges]) * domain.get_timestep()
            )

    BoundaryFluxLedger(domain, label="Independent bedload boundary ledger")
    return lambda: total


def evolve_checked(
    domain: "Domain", duration_s: float, check_interval_s: float,
    *, erodible_base_m: np.ndarray | None = None,
    max_bed_change_m: float = 0.1,
    solid_source_m3: Callable[[], float] | None = None,
) -> dict[str, float]:
    """Audit the column/bed mixture, suspended solids, and pore water.

    Open sediment boundaries are supported through ANUGA's tracer ledger.
    Sediment-bearing sources must provide an integrated net solids ledger.
    Bedload boundaries use the native limited flux at every fractional step.
    ANUGA holds stage during bed updates: open bedload can therefore leave a
    liquid-volume residual, which is reported and warned about, not certified.
    """
    for name, value in (
        ("duration_s", duration_s), ("check_interval_s", check_interval_s),
        ("max_bed_change_m", max_bed_change_m),
    ):
        if not np.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")
    if domain.get_time() != 0:
        raise ValueError("A checked hydraulic run must start at time zero")
    if domain.sediment_morphological_factor != 1.0:
        raise ValueError("Morphological acceleration is not supported")
    if erodible_base_m is not None:
        erodible_base_m = np.asarray(erodible_base_m, dtype=float)
        if erodible_base_m.shape != domain.areas.shape or not np.isfinite(
            erodible_base_m
        ).all():
            raise ValueError("Erodible base must have one finite value per triangle")
    bedload_ledger = (
        _bedload_boundary_ledger(domain) if domain.sediment_bedload_mode else None
    )

    areas = domain.areas
    bed0 = domain.quantities["elevation"].centroid_values.copy()
    previous_bed = bed0.copy()
    column0 = float(domain.get_water_volume())
    names = domain.get_sediment_names()
    suspended0 = sum(domain.get_tracer_mass(name) for name in names)
    porosity = domain.sediment_porosity
    domain.evolve_max_timestep = min(domain.evolve_max_timestep, check_interval_s)
    diagnostics = {}

    for _ in domain.evolve(yieldstep=check_interval_s, finaltime=duration_s):
        quantities = domain.quantities
        bed = quantities["elevation"].centroid_values
        depth = quantities["stage"].centroid_values - bed
        for name in ("elevation", "stage", "xmomentum", "ymomentum"):
            if not np.isfinite(quantities[name].centroid_values).all():
                raise RuntimeError(f"Nonfinite hydraulic {name}")
        if float(depth.min()) < -1e-8:
            raise RuntimeError(f"Negative hydraulic depth: {depth.min():g} m")
        if erodible_base_m is not None and np.any(bed < erodible_base_m - 1e-8):
            raise RuntimeError("Hydraulic erosion crossed the finite erodible base")
        if float(np.max(np.abs(bed - previous_bed))) > max_bed_change_m:
            raise RuntimeError("Excessive bed change between hydraulic checks")
        previous_bed[:] = bed
        for name in names:
            if not np.isfinite(domain.get_tracer(name)).all():
                raise RuntimeError(f"Nonfinite suspended concentration: {name}")
            if float(domain.get_tracer(name).min()) < -1e-12:
                raise RuntimeError(f"Negative suspended concentration: {name}")

        column = float(domain.get_water_volume())
        bed_bulk = float(np.sum((bed - bed0) * areas))
        bed_transport = float(np.sum(np.abs(bed - bed0) * areas))
        boundary = float(domain.get_boundary_flux_integral())
        source = float(domain.fractional_step_volume_integral)
        mixture_residual = column - column0 + bed_bulk - boundary - source
        suspended = sum(domain.get_tracer_mass(name) for name in names)
        suspended_boundary = sum(
            domain.get_tracer_boundary_flux_integral(name) for name in names
        )
        bedload_boundary = bedload_ledger() if bedload_ledger is not None else 0.0
        solid_boundary = suspended_boundary + bedload_boundary
        solid_source = float(solid_source_m3()) if solid_source_m3 is not None else 0.0
        solid_residual = (
            suspended - suspended0 + (1 - porosity) * bed_bulk - solid_boundary - solid_source
        )
        if not np.isfinite([
            column, bed_bulk, boundary, source, suspended, solid_boundary, solid_source,
        ]).all():
            raise RuntimeError("Nonfinite hydraulic volume ledger")
        mixture_scale = max(column0, column, bed_transport, abs(boundary), abs(source))
        solid_scale = max(
            suspended0, suspended, (1 - porosity) * bed_transport,
            abs(solid_boundary), abs(solid_source),
        )
        if abs(mixture_residual) > 1e-8 + 1e-6 * mixture_scale:
            raise RuntimeError(f"Hydraulic mixture-volume residual: {mixture_residual:g} m3")
        if abs(solid_residual) > 1e-9 + 1e-6 * solid_scale:
            raise RuntimeError(f"Hydraulic solids residual: {solid_residual:g} m3")
        diagnostics = {
            "elapsed_s": float(domain.get_time()),
            "initial_column_volume_m3": column0,
            "column_volume_m3": column,
            "boundary_mixture_inflow_m3": boundary,
            "source_mixture_volume_m3": source,
            "bed_displacement_volume_m3": bed_bulk,
            "initial_suspended_solid_volume_m3": float(suspended0),
            "suspended_solid_volume_m3": float(suspended),
            "boundary_solid_inflow_m3": float(solid_boundary),
            "boundary_suspended_solid_inflow_m3": float(suspended_boundary),
            "boundary_bedload_solid_inflow_m3": bedload_boundary,
            "source_solid_volume_m3": solid_source,
            "column_bed_geometric_residual_m3": mixture_residual,
            "mixture_volume_residual_m3": mixture_residual - bedload_boundary,
            "solid_volume_residual_m3": float(solid_residual),
            "liquid_including_pores_change_m3": (
                column - column0 - suspended + suspended0 + porosity * bed_bulk
            ),
            "liquid_volume_residual_m3": mixture_residual - solid_residual - bedload_boundary,
            "maximum_bed_change_m": float(np.max(np.abs(bed - bed0))),
            "minimum_depth_m": float(depth.min()),
        }
    if not diagnostics:
        raise RuntimeError("The hydraulic solver returned no states")
    if abs(diagnostics["liquid_volume_residual_m3"]) > 1e-8 + 1e-6 * mixture_scale:
        warnings.warn(
            "ANUGA's stage-held bedload update leaves a liquid-volume residual of "
            f"{diagnostics['liquid_volume_residual_m3']:g} m3. "
            "This run is not liquid-conservation validated.",
            RuntimeWarning, stacklevel=2,
        )
    return diagnostics


def stoker_solution(
    x_m: np.ndarray, time_s: float, dam_x_m: float,
    upstream_depth_m: float = 2.0, downstream_depth_m: float = 1.0,
    gravity_m_s2: float = 9.81,
) -> tuple[np.ndarray, np.ndarray]:
    """Exact frictionless wet/wet dam break: depth and x momentum (h*u)."""
    if not (
        np.isfinite([time_s, dam_x_m, upstream_depth_m, downstream_depth_m, gravity_m_s2])
    ).all() or not (time_s > 0 and upstream_depth_m > downstream_depth_m > 0
                   and gravity_m_s2 > 0):
        raise ValueError("Stoker solution needs positive time/gravity and h_left > h_right > 0")
    x_m = np.asarray(x_m, dtype=float)
    if not np.isfinite(x_m).all():
        raise ValueError("Stoker coordinates must be finite")
    g, hl, hr = gravity_m_s2, upstream_depth_m, downstream_depth_m
    cl = np.sqrt(g * hl)
    hs = brentq(
        lambda h: 2 * (np.sqrt(g * h) - cl) + (h - hr) * np.sqrt(g / 2 * (1 / h + 1 / hr)),
        hr, hl, xtol=1e-14,
    )
    us = 2 * (cl - np.sqrt(g * hs))
    shock_speed = hs * us / (hs - hr)
    similarity = (x_m - dam_x_m) / time_s
    h = np.where(similarity < shock_speed, hs, hr)
    u = np.where(similarity < shock_speed, us, 0.0)
    fan = (similarity >= -cl) & (similarity <= us - np.sqrt(g * hs))
    h[fan] = (2 * cl - similarity[fan]) ** 2 / (9 * g)
    u[fan] = 2 * (cl + similarity[fan]) / 3
    h[similarity < -cl] = hl
    u[similarity < -cl] = 0
    return h, h * u
