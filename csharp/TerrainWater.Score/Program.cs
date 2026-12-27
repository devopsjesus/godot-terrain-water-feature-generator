// Generates one 4 km map and writes it for tools/reliability.py to score.
// args: <seed> <output folder> [causes.json]
using System.Runtime.InteropServices;
using System.Text.Json;
using TerrainWater;

if (args is not [var seed, var target, .. var config])
{
    Console.Error.WriteLine("usage: TerrainWater.Score <seed> <output folder> [causes.json]");
    return 2;
}

// Score what a game makes: the quick mesh, unless the file says otherwise.
var causes = config is [var path] ? Causes.FromJson(File.ReadAllText(path), Causes.Quick) : Causes.Quick;
var map = Landscape.Generate(new SeededRandom(int.Parse(seed)), causes);

Directory.CreateDirectory(target);
File.WriteAllBytes(Path.Combine(target, "ground.f64"), MemoryMarshal.AsBytes(map.Ground.Data.AsSpan()).ToArray());
File.WriteAllBytes(Path.Combine(target, "level.f64"), MemoryMarshal.AsBytes(map.Level.Data.AsSpan()).ToArray());
File.WriteAllBytes(Path.Combine(target, "lake.u8"), map.Lake.Select(wet => wet ? (byte)1 : (byte)0).ToArray());
File.WriteAllText(Path.Combine(target, "rivers.json"), JsonSerializer.Serialize(map.Rivers.Select((r, id) => new
{
    id, downstream_reach = r.Downstream, start_lake_id = r.StartLake, end_lake_id = r.EndLake,
    points_xy_m = r.Xy.Select(p => new[] { p.X, p.Y }), water_elevation_m = r.Stage, width_m = r.Width,
    nominal_depth_m = r.Depth,
})));
return 0;
