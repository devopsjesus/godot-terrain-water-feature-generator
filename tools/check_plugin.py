"""Check that the addon works in an empty Godot project, as GDScript would use it.

    python tools/check_plugin.py --godot C:/path/to/godot.exe

Builds a throwaway project twice, with the sources compiled into the game and with
TerrainWater.props imported, then generates a map in each and queries it.
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ADDON = Path(__file__).resolve().parents[1] / "addons" / "terrain_water"

PROJECT = """config_version=5

[application]
config/name="PluginCheck"
config/features=PackedStringArray("4.7", "C#")

[dotnet]
project/assembly_name="PluginCheck"

[editor_plugins]
enabled=PackedStringArray("res://addons/terrain_water/plugin.cfg")
"""

# Deliberately bare: no implicit usings and no nullable, as a new project may be.
CSPROJ = """<Project Sdk="Godot.NET.Sdk/4.7.2">
  <PropertyGroup>
    <TargetFramework>net10.0</TargetFramework>
    <EnableDynamicLoading>true</EnableDynamicLoading>
  </PropertyGroup>
{imports}
</Project>
"""

SCRIPT = """extends SceneTree

func _initialize() -> void:
	var map = load("res://addons/terrain_water/TerrainWaterMap.cs").new()
	map.Seed = 7
	map.GenerateOnReady = false
	map.Failed.connect(func(message): _end("FAILED " + message, 1))
	map.Generated.connect(_check.bind(map))
	root.add_child(map)
	await process_frame
	map.Generate()
	create_timer(300).timeout.connect(func(): _end("timed out", 1))

func _check(map) -> void:
	var water: ArrayMesh = map.GetWaterMesh()
	var vertices: PackedVector3Array = water.surface_get_arrays(0)[Mesh.ARRAY_VERTEX]
	var deepest := 0.0
	for v in vertices:
		deepest = max(deepest, map.WaterDepthAt(Vector2(v.x, v.z)))
	await physics_frame
	await physics_frame
	var at := Vector2(100.5, 200.5)
	var from := Vector3(at.x, 500, at.y)
	var ray := PhysicsRayQueryParameters3D.create(from, from + Vector3.DOWN * 1000)
	var hit := root.world_3d.direct_space_state.intersect_ray(ray)
	var height: float = map.HeightAt(at)
	var image: Image = map.GetHeightImage()
	var good: bool = deepest > 0.2 and not hit.is_empty() and abs(hit.position.y - height) < 0.3 \\
		and image.get_width() == 641 and map.GetHeights().size() == 641 * 641
	_end("water vertices %d, deepest %.2f m, height %.2f m, ray %s" % [
		vertices.size(), deepest, height, hit.get("position", "missed")], 0 if good else 1)

func _end(message: String, code: int) -> void:
	print("PLUGIN_CHECK ", "ok " if code == 0 else "BAD ", message)
	quit(code)
"""


def check(godot: str, imported: bool, keep: Path) -> None:
    project = keep / ("imported" if imported else "compiled-in")
    shutil.copytree(ADDON, project / "addons" / "terrain_water")
    imports = '  <Import Project="addons\\terrain_water\\TerrainWater.props" />' if imported else ""
    (project / "project.godot").write_text(PROJECT, encoding="utf-8")
    (project / "PluginCheck.csproj").write_text(CSPROJ.format(imports=imports), encoding="utf-8")
    (project / "check.gd").write_text(SCRIPT, encoding="utf-8")
    subprocess.run(["dotnet", "build", "-nologo", "-v", "q", "PluginCheck.csproj"], cwd=project,
                   check=True)
    subprocess.run([godot, "--headless", "--path", str(project), "--import"], check=True,
                   capture_output=True, timeout=300)
    result = subprocess.run(
        [godot, "--headless", "--path", str(project), "--script", "res://check.gd"],
        capture_output=True, text=True, timeout=400,
    )
    lines = [line for line in result.stdout.splitlines() if "PLUGIN_CHECK" in line]
    print(f"{project.name}: {lines[-1] if lines else result.stderr[-2000:]}")
    if result.returncode or not lines:
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--godot", default="godot", help="The .NET edition of Godot 4.7")
    parser.add_argument("--keep", type=Path, help="Build the projects here and leave them")
    args = parser.parse_args()
    if args.keep:
        for imported in (False, True):
            check(args.godot, imported, args.keep.resolve())
        return
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        for imported in (False, True):
            check(args.godot, imported, Path(folder))


if __name__ == "__main__":
    main()
