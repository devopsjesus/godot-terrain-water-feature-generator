"""Save every stage of a Python map, so that the C# port can be checked against it.

    python tools/parity.py --seed 401 --output generated/parity/401
    dotnet run --project csharp/TerrainWater.Parity -c Release -- generated/parity/401
"""

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from terrain_water import landscape  # noqa: E402
from terrain_water.window import export_window  # noqa: E402


class _Recorder:
    """A random generator that keeps the numbers it hands out."""

    def __init__(self, generator, log: list):
        self._generator, self._log = generator, log

    def standard_normal(self, size):
        values = self._generator.standard_normal(size)
        self._log.append(values.ravel().copy())
        return values

    def uniform(self, low, high, size):
        values = self._generator.uniform(low, high, size)
        self._log.append(np.ravel(values).copy())
        return values


def dump(seed: int, causes: landscape.Causes, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)

    def save(name: str, value, kind: str = "f8") -> None:
        np.save(output / f"{name}.npy", np.ascontiguousarray(value, dtype=kind))

    (output / "causes.json").write_text(json.dumps(asdict(causes) | {"seed": seed}))

    first = []
    route = landscape._route

    def watch(mesh, z, rate, exponent):
        if not first:
            first.append((z.copy(), rate.copy()))
        return route(mesh, z, rate, exponent)

    landscape._route = watch
    # The five streams of `evolve`, in the order it spawns them.
    starting = [[] for _ in range(5)]
    make = np.random.default_rng

    def recording_start(key):
        if not isinstance(key, np.random.SeedSequence):
            return make(key)
        return _Recorder(make(key), starting[key.spawn_key[-1]])

    np.random.default_rng = recording_start
    try:
        mesh, bedrock, area = landscape.evolve(seed, causes)
    finally:
        landscape._route = route
        np.random.default_rng = make
    for name, log in zip(("mesh", "rock", "fine-rock", "relief", "surface"), starting, strict=True):
        save(f"random_{name}_0", log[0])
    lifted, rate = first[0]
    save("points", mesh.points)
    save("start", lifted - np.where(mesh.outlet, 0, causes.uplift_m_per_year * causes.step_years))
    save("rock", rate / causes.step_years)
    save("cell_area", mesh.cell_area)
    save("bedrock", bedrock)
    save("bedrock_area", area)

    logs: dict[int, list] = {}

    def recording(key):
        if not isinstance(key, list):
            return make(key)
        return _Recorder(make(key), logs.setdefault(key[1], []))

    np.random.default_rng = recording
    try:
        ground, filled_area, water, origin = landscape.build_map(
            seed, causes, mesh, bedrock, area, 2.0,
        )
    finally:
        np.random.default_rng = make
    save("ground", ground)
    save("area", filled_area)
    paths = landscape.chains(
        landscape.drainage(mesh, ground)[0], filled_area, causes.stream_area_m2,
    )
    save("path_lengths", [len(p) for p in paths], "i8")
    save("path_nodes", np.concatenate(paths), "i8")
    save("map_origin", origin)
    save("map_ground", water.ground)
    save("map_level", water.level)
    save("map_lake", water.lake_id >= 0, "i4")
    (output / "rivers.json").write_text(json.dumps(water.rivers))
    for stream, name in ((2, "dam-search"), (1, "water")):
        for index, values in enumerate(logs.get(stream, [])):
            save(f"random_{name}_{index}", values)

    bundle = output / "bundle"
    bundle.mkdir(exist_ok=True)
    np.savez(bundle / "fields.npz", elevation_m=water.ground, lake_id=water.lake_id)
    np.savez(bundle / "domain.npz", points_xy_m=mesh.points, elevation_m=ground)
    (bundle / "rivers.json").write_text(json.dumps(water.rivers))
    (bundle / "lakes.json").write_text(json.dumps(water.lakes))
    (bundle / "manifest.json").write_text(json.dumps({
        "bundle_type": "landscape", "seed": seed,
        "coordinates": {"spacing_m": 2.0, "map_origin_in_domain_m": origin.tolist()},
    }))
    features = []
    for feature in ("river", "junction", "lake"):
        window = output / f"window-{feature}"
        if window.exists():
            for file in window.iterdir():
                file.unlink()
            window.rmdir()
        try:
            export_window(bundle, window, roughness=0, feature=feature)
            features.append(feature)
        except RuntimeError:
            pass
    (output / "features.json").write_text(json.dumps(features))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=401)
    parser.add_argument("--config", type=Path, help="JSON causes; omitted fields use defaults")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    causes = landscape.load_causes(args.config) if args.config else landscape.Causes()
    dump(args.seed, causes, args.output)


if __name__ == "__main__":
    main()
