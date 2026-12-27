"""Generate many seeds and report how often maps pass and what the failures share.

Erosion results are cached under generated/reliability, so changes to valley fill
or water can be retried in a fraction of the time.
"""

import argparse
import hashlib
import inspect
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, fields
from pathlib import Path

# One thread per worker; must be set before numpy loads.
os.environ.setdefault("OMP_NUM_THREADS", "1")

import numpy as np  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from terrain_water import landscape  # noqa: E402
from terrain_water.flood import flood  # noqa: E402
from tools.references import RANGES, check_water, measure_map, verdict  # noqa: E402

CACHE = ROOT / "generated" / "reliability"
CSHARP = ROOT / "csharp" / "TerrainWater.Parity" / "bin" / "Release" / "net10.0" / (
    "TerrainWater.Parity.dll"
)
SPACING = 2.0
# Causes that act on the finished erosion surface, so they reuse its cache.
AFTER_EROSION = {
    "sediment_grade", "sediment_river_area_m2", "valley_side_slope",
    "flood_runoff_m3_per_s_per_km2", "stream_area_m2", "landslide_dam_height_m",
    "meander_widths", "channel_roughness",
}


def _erosion_key(causes: landscape.Causes) -> str:
    used = {k: v for k, v in asdict(causes).items() if k not in AFTER_EROSION}
    code = "".join(inspect.getsource(item) for item in (
        landscape.evolve, landscape.build_mesh, landscape._noise, landscape._route,
        landscape._receivers, landscape._erode_channels, landscape._creep, flood,
    ))
    return hashlib.sha256((json.dumps(used) + code).encode()).hexdigest()[:12]


def eroded(seed: int, causes: landscape.Causes):
    """The eroded mesh for a seed, from cache when its causes and code are unchanged."""
    path = CACHE / f"eroded_{seed}_{_erosion_key(causes)}.npz"
    names = [item.name for item in fields(landscape.Mesh)]
    if path.exists():
        with np.load(path) as data:
            mesh = landscape.Mesh(**{name: data[name] for name in names})
            return mesh, data["bedrock"], data["area"]
    mesh, bedrock, area = landscape.evolve(seed, causes)
    CACHE.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial.npz")
    np.savez(partial, bedrock=bedrock, area=area, **{n: getattr(mesh, n) for n in names})
    partial.replace(path)
    return mesh, bedrock, area


def measure(seed: int, causes: landscape.Causes, ground, level, lake_id, rivers, sediment) -> dict:
    values = measure_map(ground, level, level - ground, lake_id, SPACING, rivers)
    hard = check_water(rivers)
    failed, passed = verdict(values, hard, json.loads(RANGES.read_text(encoding="utf-8")))
    return {
        "seed": seed, "passed": passed, "must_haves": all(hard.values()), "outside": failed,
        "values": values, "maximum_sediment_m": sediment,
    }


def run(job: tuple[int, landscape.Causes]) -> dict:
    seed, causes = job
    mesh, bedrock, area = eroded(seed, causes)
    started = time.perf_counter()
    ground, _, water, _ = landscape.build_map(seed, causes, mesh, bedrock, area, SPACING)
    result = measure(
        seed, causes, water.ground, water.level, water.lake_id, water.rivers,
        float(np.max(ground - bedrock)),
    )
    return result | {
        "rejected_dam_sites": water.rejected_dam_sites,
        "water_seconds": time.perf_counter() - started,
    }


def run_csharp(job: tuple[int, landscape.Causes]) -> dict:
    """Score a map made by the C# port, which draws its own random numbers."""
    seed, causes = job
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as folder:
        config = Path(folder) / "causes.json"
        config.write_text(json.dumps(asdict(causes)), encoding="utf-8")
        subprocess.run(["dotnet", str(CSHARP), "map", str(seed), folder, str(config)], check=True)
        side = round(landscape.MAP_SIZE_M / SPACING) + 1
        ground, level = (
            np.fromfile(Path(folder) / f"{name}.f64").reshape(side, side)
            for name in ("ground", "level")
        )
        lake = np.fromfile(Path(folder) / "lake.u8", np.uint8).reshape(side, side)
        rivers = json.loads((Path(folder) / "rivers.json").read_text(encoding="utf-8"))
    result = measure(
        seed, causes, ground, level, np.where(lake > 0, 0, -1).astype(np.int32), rivers, None,
    )
    return result | {"rejected_dam_sites": {}, "water_seconds": time.perf_counter() - started}


def summarize(results: list[dict]) -> dict:
    """Pass rates, and the chance that five new maps pass as a set."""
    count = len(results)
    passing = sum(r["passed"] for r in results) / count
    near = sum(r["must_haves"] and not r["passed"] for r in results) / count
    return {
        "maps": count,
        "passing": sum(r["passed"] for r in results),
        "must_haves": sum(r["must_haves"] for r in results),
        # All five meet the must-haves and at least four pass.
        "set_of_five_chance": passing**5 + 5 * passing**4 * near,
        "outside": dict(Counter(name for r in results for name in r["outside"]).most_common()),
    }


def _seeds(text: str) -> list[int]:
    first, _, last = text.partition("-")
    return list(range(int(first), int(last or first) + 1))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=_seeds, required=True, help="e.g. 401-424")
    parser.add_argument("--config", type=Path, help="JSON causes; omitted fields use defaults")
    parser.add_argument("--jobs", type=int, help="Parallel maps; default 6, or 1 with --csharp")
    parser.add_argument("--output", type=Path, help="Write every seed's measurements as JSON")
    parser.add_argument(
        "--csharp", action="store_true",
        help="Score the C# generator; build csharp/TerrainWater.Parity in Release first",
    )
    args = parser.parse_args()
    causes = landscape.load_causes(args.config) if args.config else landscape.Causes()
    # The C# generator already uses every core.
    with ProcessPoolExecutor(max_workers=args.jobs or (1 if args.csharp else 6)) as pool:
        results = []
        worker = run_csharp if args.csharp else run
        for job in as_completed([pool.submit(worker, (seed, causes)) for seed in args.seeds]):
            result = job.result()
            results.append(result)
            reason = "" if result["must_haves"] else f" NO-LAKE {result['rejected_dam_sites']}"
            print(f"{result['seed']} {'pass' if result['passed'] else 'FAIL'} "
                  f"{result['water_seconds']:.0f}s {result['outside']}{reason}", flush=True)
    results.sort(key=lambda r: r["seed"])
    summary = summarize(results)
    print(json.dumps(summary, indent=2))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(
            {"causes": asdict(causes), "summary": summary, "maps": results}, indent=2,
        ) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
