// Replays Python's inputs through the C# port and reports how far each stage differs.
// Make the inputs with tools/parity.py; see its header.
// With "map <seed> <folder>" it instead generates a new map and writes it for tools/reliability.py to score.
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using TerrainWater;

if (args is ["map", var seed, var target, .. var config])
{
    var settings = config is [var path] ? Load(path) : new Causes();
    var made = Landscape.Generate(new SeededRandom(int.Parse(seed)), settings);
    Directory.CreateDirectory(target);
    File.WriteAllBytes(Path.Combine(target, "ground.f64"), MemoryMarshal.AsBytes(made.Ground.Data.AsSpan()).ToArray());
    File.WriteAllBytes(Path.Combine(target, "level.f64"), MemoryMarshal.AsBytes(made.Level.Data.AsSpan()).ToArray());
    File.WriteAllBytes(Path.Combine(target, "lake.u8"), made.Lake.Select(wet => wet ? (byte)1 : (byte)0).ToArray());
    File.WriteAllText(Path.Combine(target, "rivers.json"), JsonSerializer.Serialize(made.Rivers.Select((r, id) => new
    {
        id, downstream_reach = r.Downstream, start_lake_id = r.StartLake, end_lake_id = r.EndLake,
        points_xy_m = r.Xy.Select(p => new[] { p.X, p.Y }), water_elevation_m = r.Stage, width_m = r.Width,
        nominal_depth_m = r.Depth,
    })));
    return 0;
}

var folder = args[0];
var failures = 0;
var watch = Stopwatch.StartNew();

var causes = Load(Path.Combine(folder, "causes.json"));

static Causes Load(string path) => JsonSerializer.Deserialize<Causes>(File.ReadAllText(path),
    new JsonSerializerOptions { PropertyNamingPolicy = new PythonNames() })!;

void Check(string name, double difference, double allowed, string unit = "")
{
    var ok = difference <= allowed;
    if (!ok) failures++;
    Console.WriteLine($"{(ok ? "ok  " : "FAIL")} {name,-30} {difference,11:G3} {unit,-5} (allowed {allowed:G3}) {watch.Elapsed.TotalSeconds,6:0.0}s");
    watch.Restart();
}

double Largest(IReadOnlyList<double> a, IReadOnlyList<double> b)
{
    if (a.Count != b.Count) return double.PositiveInfinity;
    double worst = 0;
    for (var i = 0; i < a.Count; i++) worst = Math.Max(worst, Math.Abs(a[i] - b[i]));
    return worst;
}

var begin = Erosion.Prepare(new Replay(Read, folder), causes);
Check("starting points", Largest(begin.Points.SelectMany(p => new[] { p.X, p.Y }).ToArray(), Read("points")), 1e-9, "m");
// Erosion holds the outlet, the first row of nodes, at zero.
var side = Mesh.Side(causes);
Check("starting ground", Largest(begin.Ground.Select((v, i) => i < side ? 0 : v).ToArray(), Read("start")), 1e-9, "m");
Check("rock strength", Largest(begin.Rock, Read("rock")), 1e-12);

var pointData = Read("points");
var points = Enumerable.Range(0, pointData.Length / 2).Select(i => new Point(pointData[2 * i], pointData[2 * i + 1])).ToArray();
var mesh = Mesh.Build(points, causes);
Check("mesh cell areas", Largest(mesh.CellArea, Read("cell_area")), 1e-6, "m2");

var (bedrock, _) = Erosion.Evolve(mesh, Read("start"), Read("rock"), causes);
Check("eroded ground", Largest(bedrock, Read("bedrock")), .01, "m");
var (ground, area) = Erosion.Deposit(mesh, Read("bedrock"), Read("bedrock_area"), causes);
Check("valley fill", Largest(ground, Read("ground")), 1e-6, "m");

var paths = Rivers.Chains(Erosion.Drainage(mesh, ground).Receiver, area, causes.StreamAreaM2);
var lengths = Read("path_lengths");
Check("stream network", Math.Abs(paths.Count - lengths.Length) +
    Largest(paths.SelectMany(p => p).Select(n => (double)n).ToArray(), Read("path_nodes")), 0, "nodes");

var map = Landscape.Build(new Replay(Read, folder), causes, mesh, Read("bedrock"), Read("bedrock_area"));
var origin = Read("map_origin");
Check("map position", Math.Max(Math.Abs(map.Origin.X - origin[0]), Math.Abs(map.Origin.Y - origin[1])), 1e-6, "m");
var mapGround = Read("map_ground");
Check("map ground, mean", Mean(map.Ground.Data, mapGround), .01, "m");
// Where reaches share a junction point, SciPy and this port may pick a different one of the tied points.
// Where reaches share a junction point, SciPy and this port may pick a different one of the tied points,
// so only differences away from where reaches end count.
var ends = map.Rivers.SelectMany(r => new[] { r.Xy[0], r.Xy[^1] }).ToArray();
Check("map ground, away from joins", mapGround.Select((v, i) => (v, i))
    .Count(c => Math.Abs(map.Ground.Data[c.i] - c.v) > .05 &&
        ends.Min(e => Point.Distance(e, new(c.i % map.Ground.Cols * 2.0, c.i / map.Ground.Cols * 2.0))) > 10), 0, "cells");
var lake = Read("map_lake");
Check("lake cells that differ", map.Lake.Where((wet, i) => wet != (lake[i] != 0)).Count(), 20, "cells");

using var rivers = JsonDocument.Parse(File.ReadAllText(Path.Combine(folder, "rivers.json")));
var python = rivers.RootElement.EnumerateArray().ToArray();
Check("river count", Math.Abs(python.Length - map.Rivers.Count), 0);
double worstRiver = 0;
for (var i = 0; i < Math.Min(python.Length, map.Rivers.Count); i++)
{
    var theirs = python[i].GetProperty("points_xy_m").EnumerateArray()
        .SelectMany(p => p.EnumerateArray().Select(v => v.GetDouble())).ToArray();
    var ours = map.Rivers[i].Xy.SelectMany(p => new[] { p.X, p.Y }).ToArray();
    worstRiver = Math.Max(worstRiver, Largest(ours, theirs));
}
Check("river lines", worstRiver, .5, "m");

foreach (var name in JsonSerializer.Deserialize<string[]>(File.ReadAllText(Path.Combine(folder, "features.json")))!)
{
    var feature = Enum.Parse<Feature>(name, ignoreCase: true);
    var directory = Path.Combine(folder, $"window-{name}");
    using var manifest = JsonDocument.Parse(File.ReadAllText(Path.Combine(directory, "window.json")));
    var window = GameWindow.Cut(map, new SeededRandom(0), manifest.RootElement.GetProperty("size_m").GetInt32(),
        feature, roughness: 0);
    var at = manifest.RootElement.GetProperty("origin_in_map_m");
    Check($"{name} window position", Math.Max(Math.Abs(window.Origin.X - at[0].GetDouble()),
        Math.Abs(window.Origin.Y - at[1].GetDouble())), 1e-6, "m");
    var ours = window.Heights.Select(v => (double)v).ToArray();
    var heights = Floats(Path.Combine(directory, "heights.f32"));
    Check($"{name} window heights, mean", Mean(ours, heights), .01, "m");
    Check($"{name} window heights, worst", Largest(ours, heights), .5, "m");
    var count = Floats(Path.Combine(directory, "water_vertices.f32")).Length / 5;
    Check($"{name} water vertex count", Math.Abs(count - window.WaterVertices.Length / 5), count / 100.0);
}

Console.WriteLine(failures == 0 ? "All stages match." : $"{failures} checks failed.");
return failures == 0 ? 0 : 1;

static double Mean(IReadOnlyList<double> a, IReadOnlyList<double> b) =>
    a.Count != b.Count ? double.PositiveInfinity : Enumerable.Range(0, a.Count).Average(i => Math.Abs(a[i] - b[i]));

static double[] Floats(string path) =>
    MemoryMarshal.Cast<byte, float>(File.ReadAllBytes(path)).ToArray().Select(v => (double)v).ToArray();

// Reads a NumPy .npy file of doubles or integers.
double[] Read(string name)
{
    var bytes = File.ReadAllBytes(Path.Combine(folder, name + ".npy"));
    var data = 10 + BitConverter.ToUInt16(bytes, 8);
    var type = Encoding.ASCII.GetString(bytes, 10, data - 10).Split("'descr': '")[1].Split('\'')[0];
    var size = int.Parse(type[2..]);
    var values = new double[(bytes.Length - data) / size];
    for (var i = 0; i < values.Length; i++)
        values[i] = type[1..] switch
        {
            "f8" => BitConverter.ToDouble(bytes, data + i * size),
            "i8" => BitConverter.ToInt64(bytes, data + i * size),
            "i4" => BitConverter.ToInt32(bytes, data + i * size),
            _ => throw new NotSupportedException(type),
        };
    return values;
}

/// <summary>Hands back the random numbers Python used.</summary>
internal sealed class Replay(Func<string, double[]> read, string folder) : IRandomSource
{
    public IRandomStream Stream(string stream) => new Recorded(read, folder, stream);

    private sealed class Recorded(Func<string, double[]> read, string folder, string stream) : IRandomStream
    {
        private int _next;

        public double[] Normal(int count)
        {
            var name = $"random_{stream}_{_next++}";
            if (!File.Exists(Path.Combine(folder, name + ".npy")))
                throw new InvalidOperationException($"C# drew more random numbers than Python did ({name}).");
            var values = read(name);
            if (values.Length != count)
                throw new InvalidOperationException($"{name}: C# wants {count} numbers, Python drew {values.Length}.");
            return values;
        }

        public double[] Uniform(int count, double low, double high) => Normal(count);
    }
}

/// <summary>Maps <c>DomainSizeM</c> to <c>domain_size_m</c>.</summary>
internal sealed class PythonNames : JsonNamingPolicy
{
    public override string ConvertName(string name) => name switch
    {
        nameof(Causes.FloodRunoffM3PerSPerKm2) => "flood_runoff_m3_per_s_per_km2",
        nameof(Causes.DiffusivityM2PerYear) => "diffusivity_m2_per_year",
        _ => SnakeCaseLower.ConvertName(name),
    };
}
