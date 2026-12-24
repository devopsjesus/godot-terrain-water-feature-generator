"""Exercise the experimental native solver and SDK on a fixed-bed wet flume."""

import argparse
import hashlib
import json
import tempfile
from contextlib import ExitStack
from pathlib import Path

import numpy as np
from nays_support import native_sdk, run_native, write_case


def run_smoke(output: Path) -> dict:
    root = Path(__file__).resolve().parents[1]
    definition = root / ".build-tools" / "sources" / "nays2dh" / "install" / "definition.xml"
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    with ExitStack() as stack:
        iric, install, build = stack.enter_context(native_sdk(root))
        staging = Path(stack.enter_context(
            tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent)
        )) / "bundle"
        staging.mkdir()
        case = staging / "case.cgn"
        ni, nj = 41, 11
        duration, dt = 10.0, 0.02
        depth, velocity, manning = 1.0, 0.7, 0.03
        slope = manning**2 * velocity**2 / depth**(4 / 3)
        overrides = {
            "edition": 0, "j_qbs": 0, "j_bank": 0, "j_mix": 0, "j_conf": 0,
            "n_parallel": 1, "i_sec_hour": 1, "i_flow": 0, "j_wl": 0,
            "j_upv": 1, "j_upv_slope": 1,
            "h_down": depth, "h_slope": slope, "upv_slope": slope,
            "tuk": 5.0, "dt": dt, "ster": -1.0, "t_out_start": 0.0,
        }
        x, y = np.meshgrid(np.linspace(0, 40, ni), np.linspace(0, 10, nj))
        bed = slope * (40 - x)
        write_case(
            iric, case, definition, x, y, bed, manning=manning, overrides=overrides,
            duration=duration, discharge=7.0, stage=depth,
        )
        run_native(install, build, staging)
        fid = iric.cg_iRIC_Open(str(case), iric.IRIC_MODE_READ)
        try:
            steps = iric.cg_iRIC_Read_Sol_Count(fid)
            if steps < 2:
                raise RuntimeError(f"Solver wrote only {steps} states")
            elapsed = iric.cg_iRIC_Read_Sol_Time(fid, steps)
            if abs(elapsed - duration) > dt:
                raise RuntimeError(f"Solver stopped at {elapsed} s, expected {duration} s")
            if abs(iric.cg_iRIC_Read_Sol_Time(fid, 1)) > 1e-10:
                raise RuntimeError("Solver did not write an initial state")
            initial_bed = np.array(
                iric.cg_iRIC_Read_Sol_Node_Real(fid, 1, "Elevation(m)"),
                dtype="<f8", copy=True,
            )
            fields = {
                name: np.array(
                    iric.cg_iRIC_Read_Sol_Node_Real(fid, steps, name),
                    dtype="<f8", copy=True,
                )
                for name in (
                    "Depth(m)", "Elevation(m)", "WaterSurfaceElevation(m)",
                    "Velocity(ms-1)X", "Velocity(ms-1)Y",
                )
            }
        finally:
            iric.cg_iRIC_Close(fid)
        for name, values in fields.items():
            if values.shape != (ni * nj,) or not np.isfinite(values).all():
                raise RuntimeError(f"Invalid native field {name}: {values.shape}")
        if initial_bed.shape != (ni * nj,) or not np.isfinite(initial_bed).all():
            raise RuntimeError("Invalid native initial bed")
        if np.min(fields["Depth(m)"]) < -1e-10:
            raise RuntimeError("Native solver returned negative depth")
        if np.min(fields["Depth(m)"].reshape(nj, ni)[1:-1, 1:-1]) <= 0:
            raise RuntimeError("Wet-flume interior unexpectedly dried")
        # Native output reconstructs cell beds at nodes, including copied edge values.
        bed_change = float(np.max(np.abs(fields["Elevation(m)"] - initial_bed)))
        if bed_change > 1e-10:
            raise RuntimeError(f"Fixed bed changed by {bed_change:g} m")
        np.savez_compressed(staging / "fields.npz", **fields)
        report = {
            "validation_status": "headless_smoke_only",
            "build": build,
            "elapsed_s": elapsed,
            "shape_yx": [nj, ni],
            "length_m": 40.0, "width_m": 10.0, "spacing_m": 1.0,
            "inflow_m3_s": 7.0, "outlet_stage_m": depth,
            "manning_n": manning, "bed_slope": slope,
            "maximum_bed_change_m": bed_change,
            "maximum_initial_bed_resampling_m": float(np.max(np.abs(initial_bed - bed.ravel()))),
            "minimum_depth_m": float(np.min(fields["Depth(m)"])),
            "maximum_depth_m": float(np.max(fields["Depth(m)"])),
            "limitations": [
                "Build, SDK input/output and short fixed-bed execution only.",
                "Not a steady Manning-flow, water/sediment-budget or morphology benchmark.",
                "Bed transport, secondary flow and bank migration are not qualified.",
            ],
            "sha256": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(staging.iterdir()) if path.is_file()
            },
        }
        (staging / "report.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        staging.rename(output)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run_smoke(args.output), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
