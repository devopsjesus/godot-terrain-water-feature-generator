// Judging a generated map against the measurements of real places.

using System.Text.Json;
using System.Text.Json.Serialization;

namespace TerrainWater.Score;

internal sealed record Ranges(
    [property: JsonPropertyName("allowed_misses")] int AllowedMisses,
    [property: JsonPropertyName("leave_one_out_misses")] int[] LeaveOneOutMisses,
    [property: JsonPropertyName("wavelength_widths")] double[] WavelengthWidths,
    [property: JsonPropertyName("sites")] OrderedDictionary<string, OrderedDictionary<string, double?>> Sites)
{
    public static Ranges Load(string path) => JsonSerializer.Deserialize<Ranges>(File.ReadAllText(path))!;
}

internal sealed record MapResult(
    [property: JsonPropertyName("seed")] int Seed,
    [property: JsonPropertyName("passed")] bool Passed,
    [property: JsonPropertyName("must_haves")] bool MustHaves,
    [property: JsonPropertyName("outside")] IReadOnlyList<string> Outside,
    [property: JsonPropertyName("values")] OrderedDictionary<string, double?> Values,
    [property: JsonPropertyName("seconds")] double Seconds);

internal sealed record Summary(
    [property: JsonPropertyName("maps")] int Maps,
    [property: JsonPropertyName("passing")] int Passing,
    [property: JsonPropertyName("must_haves")] int MustHaves,
    [property: JsonPropertyName("set_of_five_chance")] double SetOfFiveChance,
    [property: JsonPropertyName("outside")] OrderedDictionary<string, int> Outside);

internal static class Verdict
{
    // Only an excess of closed hollows is a defect, and no miss is tolerated there.
    private const string UpperLimitOnly = "undrained_share";

    /// <summary>The river through the lake, or else the widest, in pieces split at lakes.</summary>
    /// <remarks>Reference sites are chosen so their largest river flows through the lake.</remarks>
    public static List<(Point[] Xy, double Width)> MainStem(IReadOnlyList<River> rivers)
    {
        int Widest(IEnumerable<int> reaches) => reaches.MaxBy(i => rivers[i].Width[^1]);
        var upstream = Enumerable.Range(0, rivers.Count).ToLookup(i => rivers[i].Downstream);
        var spill = Enumerable.Range(0, rivers.Count).Where(i => rivers[i].StartLake >= 0).ToArray();
        var node = spill.Length > 0 ? spill[0] : Widest(upstream[-1]);
        var chain = new List<int> { node };
        while (upstream.Contains(node)) chain.Add(node = Widest(upstream[node]));
        chain.Reverse();
        while (rivers[chain[^1]].Downstream >= 0) chain.Add(rivers[chain[^1]].Downstream);
        var pieces = new List<List<River>> { new() };
        foreach (var reach in chain.Select(i => rivers[i]))
        {
            if (reach.StartLake >= 0 && pieces[^1].Count > 0) pieces.Add([]);
            pieces[^1].Add(reach);
        }
        return pieces.Select(piece => (piece.SelectMany(r => r.Xy).ToArray(),
            Numeric.Median(piece.SelectMany(r => r.Width).ToArray()))).ToList();
    }

    /// <summary>Measure a map at the 8 m reference spacing.</summary>
    public static OrderedDictionary<string, double?> MeasureMap(Landscape map, double spacing)
    {
        var stride = Metrics.SpacingM / spacing;
        if (stride != (int)stride || stride < 1)
            throw new ArgumentException("Map spacing must divide the 8 m measurement spacing");
        var rows = (map.Ground.Rows - 1) / (int)stride + 1;
        var cols = (map.Ground.Cols - 1) / (int)stride + 1;
        if (rows != References.Nodes || cols != References.Nodes)
            throw new ArgumentException("Only 4 km maps can be compared with the references");
        Grid z = new(rows, cols);
        var lake = new bool[rows * cols];
        for (var row = 0; row < rows; row++)
            for (var col = 0; col < cols; col++)
            {
                var from = row * (int)stride * map.Ground.Cols + col * (int)stride;
                var wet = map.Level.Data[from] - map.Ground.Data[from] > 0;
                lake[row * cols + col] = map.Lake[from] && wet;
                // Elevation surveys see the water surface, not the bed.
                z[row, col] = wet ? map.Level.Data[from] : map.Ground.Data[from];
            }
        var result = Metrics.Terrain(z, lake);
        foreach (var (name, value) in Metrics.Lake(lake, rows, cols)) result[name] = value;
        result["sinuosity"] = result["wavelength_widths"] = null;
        if (map.Rivers.Count > 0)
        {
            var stems = MainStem(map.Rivers);
            result["sinuosity"] = Metrics.Sinuosity(stems.Select(s => s.Xy));
            var (xy, width) = stems.MaxBy(s => s.Xy.Length);
            var wavelength = Metrics.MeanderWavelength(xy, width);
            if (wavelength is { } length && result["sinuosity"] >= 1.1)
                result["wavelength_widths"] = length / width;
        }
        return result;
    }

    /// <summary>Requirements with no tolerance: downhill water and a lake that a river crosses.</summary>
    public static (bool Downhill, bool ThroughLake) CheckWater(IReadOnlyList<River> rivers)
    {
        var downhill = rivers.All(r =>
            r.Stage.Zip(r.Stage.Skip(1)).All(pair => pair.Second - pair.First <= 1e-6)
            && (r.Downstream < 0 || rivers[r.Downstream].Stage[0] <= r.Stage[^1] + 1e-6));
        var entered = rivers.Select(r => r.EndLake).Where(id => id >= 0);
        var left = rivers.Select(r => r.StartLake).Where(id => id >= 0);
        return (downhill, entered.Intersect(left).Any());
    }

    /// <summary>Names of measurements that are missing or outside the reference ranges.</summary>
    public static List<string> Judge(
        IReadOnlyDictionary<string, double?> values, IReadOnlyList<OrderedDictionary<string, double?>> references)
    {
        var failed = new List<string>();
        foreach (var name in references[0].Keys)
        {
            var known = references.Select(r => r[name]).OfType<double>().ToArray();
            var low = name == UpperLimitOnly ? double.NegativeInfinity : known.Min();
            if (values.GetValueOrDefault(name) is not { } value || value < low || value > known.Max())
                failed.Add(name);
        }
        return failed;
    }

    /// <summary>Leave-one-out: the fewest misses that lets <paramref name="share"/> of real sites pass.</summary>
    public static (int Allowed, int[] Misses) AllowedMisses(
        IReadOnlyList<OrderedDictionary<string, double?>> references, double share = .9)
    {
        var misses = references
            .Select((site, i) => Judge(site, references.Where((_, other) => other != i).ToList()).Count)
            .Order().ToArray();
        return (misses[(int)Math.Ceiling(share * misses.Length) - 1], misses);
    }

    /// <summary>Measures outside the real range, and whether the map passes.</summary>
    public static (List<string> Outside, bool Passed) Judge(
        IReadOnlyDictionary<string, double?> values, bool mustHaves, Ranges ranges)
    {
        var failed = Judge(values, ranges.Sites.Values.ToList());
        if (values.GetValueOrDefault("wavelength_widths") is { } bends
            && (bends < ranges.WavelengthWidths[0] || bends > ranges.WavelengthWidths[1]))
            failed.Add("wavelength_widths");
        var passed = mustHaves && !failed.Contains(UpperLimitOnly) && failed.Count <= ranges.AllowedMisses;
        return (failed, passed);
    }

    /// <summary>Pass rates, and the chance that five new maps pass as a set.</summary>
    public static Summary Summarize(IReadOnlyList<MapResult> results)
    {
        var passing = results.Count(r => r.Passed) / (double)results.Count;
        var near = results.Count(r => r.MustHaves && !r.Passed) / (double)results.Count;
        var outside = new OrderedDictionary<string, int>();
        foreach (var group in results.SelectMany(r => r.Outside).GroupBy(n => n).OrderByDescending(g => g.Count()))
            outside[group.Key] = group.Count();
        return new(results.Count, results.Count(r => r.Passed), results.Count(r => r.MustHaves),
            // All five meet the must-haves and at least four pass.
            Math.Pow(passing, 5) + 5 * Math.Pow(passing, 4) * near, outside);
    }
}
