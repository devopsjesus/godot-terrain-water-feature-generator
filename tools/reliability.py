"""Generate many seeds and report how often maps pass and what the failures share.

    dotnet build csharp/TerrainWater.Score -c Release
    python tools/reliability.py --seeds 501-524 [--config my-causes.json]

Maps are made by the C# generator and judged against real places. Without --config
they use the settings a game uses.
"""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.references import RANGES, check_water, measure_map, verdict  # noqa: E402

GENERATOR = ROOT / "csharp" / "TerrainWater.Score" / "bin" / "Release" / "net10.0" / (
    "TerrainWater.Score.dll"
)
MAP_SIZE_M = 4000.0
SPACING = 2.0


def run(job: tuple[int, Path | None]) -> dict:
    seed, config = job
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as folder:
        command = ["dotnet", str(GENERATOR), str(seed), folder]
        subprocess.run(command + ([str(config)] if config else []), check=True)
        side = round(MAP_SIZE_M / SPACING) + 1
        ground, level = (
            np.fromfile(Path(folder) / f"{name}.f64").reshape(side, side)
            for name in ("ground", "level")
        )
        lake = np.fromfile(Path(folder) / "lake.u8", np.uint8).reshape(side, side)
        rivers = json.loads((Path(folder) / "rivers.json").read_text(encoding="utf-8"))
    lake_id = np.where(lake > 0, 0, -1).astype(np.int32)
    values = measure_map(ground, level, level - ground, lake_id, SPACING, rivers)
    hard = check_water(rivers)
    failed, passed = verdict(values, hard, json.loads(RANGES.read_text(encoding="utf-8")))
    return {
        "seed": seed, "passed": passed, "must_haves": all(hard.values()), "outside": failed,
        "values": values, "seconds": time.perf_counter() - started,
    }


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
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seeds", type=_seeds, required=True, help="e.g. 501-524")
    parser.add_argument("--config", type=Path, help="JSON causes; omitted ones keep game defaults")
    # The generator already uses every core.
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--output", type=Path, help="Write every seed's measurements as JSON")
    args = parser.parse_args()
    if not GENERATOR.exists():
        parser.error("build the generator first: dotnet build csharp/TerrainWater.Score -c Release")
    config = args.config.resolve() if args.config else None
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        results = []
        for job in as_completed([pool.submit(run, (seed, config)) for seed in args.seeds]):
            result = job.result()
            results.append(result)
            reason = "" if result["must_haves"] else " NO-LAKE"
            print(f"{result['seed']} {'pass' if result['passed'] else 'FAIL'} "
                  f"{result['seconds']:.0f}s {result['outside']}{reason}", flush=True)
    results.sort(key=lambda r: r["seed"])
    summary = summarize(results)
    print(json.dumps(summary, indent=2))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(
            {"config": str(config) if config else None, "summary": summary, "maps": results},
            indent=2,
        ) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
