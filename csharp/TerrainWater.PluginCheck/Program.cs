// Check that the addon works in an empty Godot project, as GDScript would use it.
// args: [--godot <path to the .NET edition of Godot 4.7>] [--keep <folder>]
//
// Builds a throwaway project twice, with the sources compiled into the game and with
// TerrainWater.props imported, then generates a map in each and queries it.

using System.Diagnostics;

const string projectFile = """
    config_version=5

    [application]
    config/name="PluginCheck"
    config/features=PackedStringArray("4.7", "C#")

    [dotnet]
    project/assembly_name="PluginCheck"

    [editor_plugins]
    enabled=PackedStringArray("res://addons/terrain_water/plugin.cfg")

    """;

const string script = """
    extends SceneTree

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
    	var good: bool = deepest > 0.2 and not hit.is_empty() and abs(hit.position.y - height) < 0.3 \
    		and image.get_width() == 641 and map.GetHeights().size() == 641 * 641
    	var found := "water vertices %d, deepest %.2f m, height %.2f m, ray %s" % [
    		vertices.size(), deepest, height, hit.get("position", "missed")]
    	if not good:
    		_end(found, 1)
    		return
    	# Settings left untouched must not override any of the generator's defaults.
    	var other = load("res://addons/terrain_water/TerrainWaterMap.cs").new()
    	other.Seed = 7
    	other.GenerateOnReady = false
    	other.BuildPreview = false
    	other.BuildCollision = false
    	other.Settings = load("res://addons/terrain_water/TerrainWaterCauses.cs").new()
    	other.Failed.connect(func(message): _end("FAILED with untouched settings " + message, 1))
    	other.Generated.connect(func():
    		var same: bool = other.GetHeights() == map.GetHeights()
    		_end(found + (", untouched settings match" if same else ", untouched settings CHANGE the map"), 0 if same else 1))
    	root.add_child(other)
    	await process_frame
    	other.Generate()

    func _end(message: String, code: int) -> void:
    	print("PLUGIN_CHECK ", "ok " if code == 0 else "BAD ", message)
    	quit(code)

    """;

var godot = "godot";
string? keep = null;
for (var i = 0; i + 1 < args.Length; i += 2)
    switch (args[i])
    {
        case "--godot": godot = args[i + 1]; break;
        case "--keep": keep = Path.GetFullPath(args[i + 1]); break;
        default: Console.Error.WriteLine("usage: [--godot <path>] [--keep <folder>]"); return 2;
    }

var addon = FindAddon();
var folder = keep ?? Directory.CreateTempSubdirectory("plugin-check-").FullName;
try
{
    return Check(imported: false) && Check(imported: true) ? 0 : 1;
}
finally
{
    // Godot can hold its caches open for a moment; leftovers in the temp folder are harmless.
    if (keep is null)
        try { Directory.Delete(folder, recursive: true); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
}

static string FindAddon()
{
    for (var at = new DirectoryInfo(AppContext.BaseDirectory); at is not null; at = at.Parent)
    {
        var addon = Path.Combine(at.FullName, "addons", "terrain_water");
        if (Directory.Exists(addon)) return addon;
    }
    throw new DirectoryNotFoundException("Cannot find addons/terrain_water");
}

bool Check(bool imported)
{
    var name = imported ? "imported" : "compiled-in";
    var project = Path.Combine(folder, name);
    var copy = Path.Combine(project, "addons", "terrain_water");
    foreach (var file in Directory.EnumerateFiles(addon, "*", SearchOption.AllDirectories))
    {
        var target = Path.Combine(copy, Path.GetRelativePath(addon, file));
        Directory.CreateDirectory(Path.GetDirectoryName(target)!);
        File.Copy(file, target);
    }
    // Deliberately bare: no implicit usings and no nullable, as a new project may be.
    var import = imported ? """<Import Project="addons\terrain_water\TerrainWater.props" />""" : "";
    File.WriteAllText(Path.Combine(project, "project.godot"), projectFile);
    File.WriteAllText(Path.Combine(project, "PluginCheck.csproj"), $"""
        <Project Sdk="Godot.NET.Sdk/4.7.2">
          <PropertyGroup>
            <TargetFramework>net10.0</TargetFramework>
            <EnableDynamicLoading>true</EnableDynamicLoading>
          </PropertyGroup>
          {import}
        </Project>
        """);
    File.WriteAllText(Path.Combine(project, "check.gd"), script);
    var build = Run("dotnet", 600, "build", "-nologo", "-v", "q", "PluginCheck.csproj");
    if (build.Code != 0) return Fail(build.Output);
    var scan = Run(godot, 300, "--headless", "--path", project, "--import");
    if (scan.Code != 0) return Fail(scan.Output);
    var result = Run(godot, 400, "--headless", "--path", project, "--script", "res://check.gd");
    var line = result.Output.Split('\n').LastOrDefault(l => l.Contains("PLUGIN_CHECK"));
    if (line is null || result.Code != 0) return Fail(line ?? result.Output);
    Console.WriteLine($"{name}: {line.Trim()}");
    return true;

    bool Fail(string output)
    {
        Console.WriteLine($"{name}: {output[Math.Max(0, output.Length - 2000)..]}");
        return false;
    }

    (int Code, string Output) Run(string program, int seconds, params string[] arguments)
    {
        var start = new ProcessStartInfo(program, arguments)
        {
            WorkingDirectory = project, RedirectStandardOutput = true, RedirectStandardError = true,
        };
        using var process = Process.Start(start)!;
        var output = process.StandardOutput.ReadToEndAsync();
        var errors = process.StandardError.ReadToEndAsync();
        if (!process.WaitForExit(TimeSpan.FromSeconds(seconds)))
        {
            process.Kill(entireProcessTree: true);
            return (1, $"{program} timed out");
        }
        return (process.ExitCode, output.GetAwaiter().GetResult() + errors.GetAwaiter().GetResult());
    }
}
