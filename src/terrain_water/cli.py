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
    refine = commands.add_parser("refine", help="Run a one-way full-momentum local reach")
    refine.add_argument("--source", type=Path, required=True, help="Regional result directory")
    refine.add_argument("--config", type=Path, required=True, help="JSON reach configuration")
    refine.add_argument("--output", type=Path, required=True, help="New local result directory")
    rivers = commands.add_parser(
        "rivers", help="Shape physics-informed procedural rivers; not a physical simulation"
    )
    rivers.add_argument("--source", type=Path, required=True, help="Regional result directory")
    rivers.add_argument("--config", type=Path, help="JSON procedural river style")
    rivers.add_argument(
        "--output", type=Path, required=True, help="New procedural result directory"
    )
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
    args = parser.parse_args()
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
    if args.command == "rivers":
        from terrain_water.procedural import RiverStyle, generate_rivers

        try:
            style = RiverStyle.load(args.config) if args.config else RiverStyle()
            result = generate_rivers(args.source, style, args.output)
        except (ValueError, RuntimeError, OSError) as error:
            parser.exit(1, f"Procedural rivers failed: {error}\n")
        print(json.dumps({
            "output": str(args.output.resolve()),
            "validation_status": result["validation_status"], **result["diagnostics"],
        }, indent=2))
        return
    if args.command == "refine":
        from terrain_water.refinement import Reach, refine

        try:
            result = refine(args.source, Reach.load(args.config), args.output)
        except (ValueError, RuntimeError, OSError) as error:
            parser.exit(1, f"Refinement failed: {error}\n")
        print(json.dumps({
            "output": str(args.output.resolve()),
            "validation_status": result["validation_status"], **result["diagnostics"],
        }, indent=2))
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
    from terrain_water.hydraulics import evolve_checked, rectangular_domain

    domain = rectangular_domain(2, 2, 2, 2)
    from anuga import Reflective_boundary

    domain.set_quantity("elevation", 0)
    domain.set_quantity("stage", 1)
    wall = Reflective_boundary(domain)
    domain.set_boundary({tag: wall for tag in domain.get_boundary_tags()})
    evolve_checked(domain, 0.1, 0.1)
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "platform": platform.system(),
                "architecture": platform.machine(),
                "landlab": version("landlab"),
                "anuga": version("anuga"),
                "numpy": version("numpy"),
                "native_flow_routing": "passed",
                "native_full_momentum_cpu": "passed",
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
