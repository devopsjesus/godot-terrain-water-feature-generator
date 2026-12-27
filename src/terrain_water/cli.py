"""Offline catchment simulation and environment diagnostics."""

import argparse
import json
import platform
from importlib.metadata import version
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Check native flow routing and environment versions")
    generate = commands.add_parser(
        "generate", help="Evolve a catchment and export its lake snapshot"
    )
    generate.add_argument("--config", type=Path, help="JSON scenario; omitted fields use defaults")
    generate.add_argument("--output", type=Path, required=True, help="New result directory")
    landscape = commands.add_parser(
        "landscape", help="Erode hill country from causes, then add rivers and a lake",
    )
    landscape.add_argument("--seed", type=int, default=101)
    landscape.add_argument("--config", type=Path, help="JSON causes; omitted fields use defaults")
    landscape.add_argument("--spacing", type=float, default=2.0, choices=(2.0, 4.0, 8.0))
    landscape.add_argument("--output", type=Path, required=True, help="New result directory")
    meander = commands.add_parser(
        "meander", help="Evolve a main river with optional terrain-coupled tributaries",
    )
    meander.add_argument("--seed", type=int, default=101)
    meander.add_argument("--spacing", type=float, default=2.0, choices=(2.0, 4.0, 8.0))
    meander.add_argument("--migration-years", type=float, default=150)
    meander.add_argument(
        "--tributaries", action="store_true",
        help="Evolve model-derived tributaries draining to the fixed main river",
    )
    meander.add_argument(
        "--output", type=Path, required=True, help="New experimental map directory",
    )
    godot = commands.add_parser(
        "export-godot", help="Export river terrain for the Godot preview",
    )
    godot.add_argument("--source", type=Path, required=True, help="River terrain bundle")
    godot.add_argument(
        "--output", type=Path, required=True, help="New Godot preview data directory",
    )
    window = commands.add_parser(
        "window", help="Cut a game-sized river square out of a landscape, every half metre",
    )
    window.add_argument("--source", type=Path, required=True, help="Landscape bundle")
    window.add_argument("--output", type=Path, required=True, help="New window directory")
    window.add_argument("--size", type=int, default=320, help="Metres, a multiple of 32")
    window.add_argument(
        "--feature", default="river", choices=("river", "junction", "lake"),
        help="What the square is framed around",
    )
    window.add_argument(
        "--roughness", type=float, default=1.0,
        help="Strength of added ground texture, which is not modelled; 0 = none",
    )
    args = parser.parse_args()
    if args.command == "window":
        from terrain_water.window import export_window

        try:
            report = export_window(
                args.source, args.output, size=args.size, roughness=args.roughness,
                feature=args.feature,
            )
        except (ValueError, RuntimeError, OSError) as error:
            parser.exit(1, f"Window export failed: {error}\n")
        print(json.dumps({"output": str(args.output.resolve()), **report["diagnostics"]}, indent=2))
        return
    if args.command == "landscape":
        from terrain_water.landscape import Causes, generate_landscape, load_causes

        try:
            causes = load_causes(args.config) if args.config else Causes()
            report = generate_landscape(
                args.output, seed=args.seed, causes=causes, spacing=args.spacing,
            )
        except (ValueError, RuntimeError, OSError) as error:
            parser.exit(1, f"Landscape generation failed: {error}\n")
        print(json.dumps({"output": str(args.output.resolve()), **report["diagnostics"]}, indent=2))
        return
    if args.command == "meander":
        from terrain_water.meander import generate_meander

        try:
            result = generate_meander(
                args.output, seed=args.seed, spacing=args.spacing,
                migration_years=args.migration_years, tributaries=args.tributaries,
            )
        except (ValueError, RuntimeError, OSError) as error:
            parser.exit(1, f"Experimental meander generation failed: {error}\n")
        print(json.dumps({
            "output": str(args.output.resolve()), "validation_status": result["validation_status"],
            **result["diagnostics"],
        }, indent=2))
        return
    if args.command == "export-godot":
        from terrain_water.godot_export import export_godot

        try:
            report = export_godot(args.source, args.output)
        except (ValueError, RuntimeError, OSError) as error:
            parser.exit(1, f"Godot export failed: {error}\n")
        print(json.dumps({"output": str(args.output.resolve()), **report["diagnostics"]}, indent=2))
        return
    if args.command == "generate":
        from terrain_water.export import export_result
        from terrain_water.scenario import Scenario
        from terrain_water.simulation import simulate

        try:
            scenario = Scenario.load(args.config) if args.config else Scenario()
            if args.output.exists():
                raise FileExistsError(f"Output already exists: {args.output}")
            result = simulate(scenario)
            export_result(result, args.output)
        except (ValueError, RuntimeError, OSError) as error:
            parser.exit(1, f"Generation failed: {error}\n")
        print(json.dumps({"output": str(args.output.resolve()), **result.diagnostics}, indent=2))
        return

    from landlab import RasterModelGrid
    from landlab.components import FlowAccumulator

    grid = RasterModelGrid((5, 5), xy_spacing=8.0)
    grid.add_field("topographic__elevation", grid.x_of_node + grid.y_of_node, at="node")
    FlowAccumulator(grid, flow_director="D8").run_one_step()
    from terrain_water.meander import _model

    _model()
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "platform": platform.system(),
                "architecture": platform.machine(),
                "landlab": version("landlab"),
                "meanderpy": version("meanderpy"),
                "numpy": version("numpy"),
                "native_flow_routing": "passed",
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
