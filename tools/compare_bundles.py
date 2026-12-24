"""Compare portable quickstart results without requiring byte-identical archives."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


def load_manifest(directory: Path) -> dict:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest["schema_version"] != 1:
        raise ValueError(f"{directory}: unsupported schema")
    for name, expected in manifest["sha256"].items():
        path = (directory / name).resolve()
        if path.parent != directory.resolve():
            raise ValueError(f"{directory}: invalid bundle file name: {name}")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"{path}: checksum mismatch")
    return manifest


def compare(reference: Path, candidate: Path) -> None:
    first, second = load_manifest(reference), load_manifest(candidate)
    if first["scenario"] != second["scenario"] or first["coordinates"] != second["coordinates"]:
        raise ValueError("Bundles do not use the same scenario and coordinates")
    with (
        np.load(reference / "fields.npz", allow_pickle=False) as a,
        np.load(candidate / "fields.npz", allow_pickle=False) as b,
    ):
        for field in (
            "initial_elevation_m", "elevation_m", "bedrock_elevation_m",
            "alluvium_depth_m", "lake_depth_m",
        ):
            np.testing.assert_allclose(
                a[field], b[field], rtol=1e-6, atol=1e-6,
                err_msg=f"Cross-platform numerical divergence: {field}",
            )
    for key in ("solid_boundary_export_m3", "solid_budget_residual_m3"):
        np.testing.assert_allclose(
            first["diagnostics"][key], second["diagnostics"][key], rtol=1e-6, atol=1e-5,
            err_msg=f"Cross-platform budget divergence: {key}",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    compare(args.reference, args.candidate)
    print("Physical fields agree within rtol=1e-6, atol=1e-6 m; bundle checksums passed.")


if __name__ == "__main__":
    main()
