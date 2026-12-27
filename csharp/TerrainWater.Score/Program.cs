// Generate many seeds and report how often maps pass and what the failures share.
// Without --config, maps use the settings a game uses.

using System.Diagnostics;
using System.Text.Json;
using TerrainWater;
using TerrainWater.Score;

const double mapSpacingM = 2;
const string usage = """
    usage: --seeds 501-524 [--config causes.json] [--output results.json] [--require passing]
           measure    measure the committed reference sites again
           select     choose new reference sites by rule (changes the reference set)
    """;

if (args is ["measure"]) { References.Measure(); return 0; }
if (args is ["select"]) { References.Select(); return 0; }

string? seeds = null, config = null, output = null;
int? require = null;
for (var i = 0; i + 1 < args.Length; i += 2)
    switch (args[i])
    {
        case "--seeds": seeds = args[i + 1]; break;
        case "--config": config = args[i + 1]; break;
        case "--output": output = args[i + 1]; break;
        case "--require": require = int.Parse(args[i + 1]); break;
        default: Console.Error.WriteLine(usage); return 2;
    }
if (seeds is null || args.Length % 2 != 0) { Console.Error.WriteLine(usage); return 2; }

var range = seeds.Split('-');
int first = int.Parse(range[0]), last = int.Parse(range[^1]);
var causes = config is null ? Causes.Quick : Causes.FromJson(File.ReadAllText(config), Causes.Quick);
var ranges = Ranges.Load(References.RangesPath);

var results = new List<MapResult>();
foreach (var seed in Enumerable.Range(first, last - first + 1))
{
    var watch = Stopwatch.StartNew();
    var map = Landscape.Generate(new SeededRandom(seed), causes);
    var values = Verdict.MeasureMap(map, mapSpacingM);
    var (downhill, throughLake) = Verdict.CheckWater(map.Rivers);
    var mustHaves = downhill && throughLake;
    var (outside, passed) = Verdict.Judge(values, mustHaves, ranges);
    results.Add(new(seed, passed, mustHaves, outside, values, watch.Elapsed.TotalSeconds));
    Console.WriteLine($"{seed} {(passed ? "pass" : "FAIL")} {watch.Elapsed.TotalSeconds:F0}s "
        + $"[{string.Join(", ", outside)}]{(mustHaves ? "" : " NO-LAKE")}");
}

var indented = new JsonSerializerOptions { WriteIndented = true };
var summary = Verdict.Summarize(results);
Console.WriteLine(JsonSerializer.Serialize(summary, indented));
if (output is not null)
{
    Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(output))!);
    File.WriteAllText(output, JsonSerializer.Serialize(new { config, summary, maps = results }, indented) + "\n");
}
// With --require, fail unless every map meets the must-haves and at least that many pass.
return require is null || (summary.MustHaves == summary.Maps && summary.Passing >= require) ? 0 : 1;
