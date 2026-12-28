#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace TerrainWater;

/// <summary>A stretch of river as placed on the map.</summary>
public sealed record River(Point[] Xy, double[] Stage, double[] Width, double[] Depth, int Downstream,
    int StartLake, int EndLake);

/// <summary>A 4 km map: ground and water on a 2 m grid, with the mesh it was cut from.</summary>
public sealed class Landscape
{
    public const double MapSizeM = 4000;
    public const double MapSpacingM = 2;
    private const double SearchSpacingM = 8;
    private const double SearchMarginM = 750;

    public required Mesh Mesh { get; init; }
    /// <summary>Ground height at each mesh node, after valleys filled.</summary>
    public required double[] MeshGround { get; init; }
    /// <summary>Where the map's first node lies on the mesh.</summary>
    public required Point Origin { get; init; }
    public required Grid Ground { get; init; }
    /// <summary>Water surface; equals the ground where dry.</summary>
    public required Grid Level { get; init; }
    public required bool[] Lake { get; init; }
    public double LakeStage { get; init; }
    public Point? DamAt { get; init; }
    public required IReadOnlyList<River> Rivers { get; init; }

    /// <summary>Erodes a world from its causes and cuts one map from it.</summary>
    public static Landscape Generate(IRandomSource random, Causes causes, CancellationToken cancel = default,
        IProgress<double>? progress = null, double minimumWindowReliefM = 50)
    {
        ValidateRelief(minimumWindowReliefM);
        var start = Erosion.Prepare(random, causes);
        var mesh = Mesh.Build(start.Points, causes);
        var (bedrock, area) = Erosion.Evolve(mesh, start.Ground, start.Rock, causes, cancel, progress);
        return Build(random, causes, mesh, bedrock, area, cancel, minimumWindowReliefM);
    }

    /// <summary>Fills valleys, chooses where to cut the map and adds its water.</summary>
    public static Landscape Build(IRandomSource random, Causes causes, Mesh mesh, double[] bedrock, double[] bedrockArea,
        CancellationToken cancel = default, double minimumWindowReliefM = 50)
    {
        ValidateRelief(minimumWindowReliefM);
        var (ground, area) = Erosion.Deposit(mesh, bedrock, bedrockArea, causes);
        var paths = TerrainWater.Rivers.Chains(Erosion.Drainage(mesh, ground).Receiver, area, causes.StreamAreaM2);
        var (origin, site) = ChooseWindow(random, causes, mesh, ground, area, paths, cancel, minimumWindowReliefM);
        var surface = Crop(mesh, ground, causes, MapSpacingM, origin, MapSizeM);
        return AddWater(random, causes, mesh, ground, paths, area, surface, origin, site, cancel);
    }

    /// <summary>A square of the mesh on a grid, with its lowest point at zero.</summary>
    public static Grid Crop(Mesh mesh, double[] values, Causes causes, double spacing, Point origin, double size)
    {
        var margin = 4 * causes.SpacingM;
        var near = Enumerable.Range(0, mesh.Count).Where(i =>
        {
            var p = mesh.Points[i];
            return p.X >= origin.X - margin && p.Y >= origin.Y - margin &&
                p.X <= origin.X + size + margin && p.Y <= origin.Y + size + margin;
        }).ToArray();
        var surface = new CloughTocher(near.Select(i => mesh.Points[i]).ToArray(), near.Select(i => values[i]).ToArray());
        // As many nodes as NumPy's arange(0, size + spacing / 2, spacing).
        var nodes = (int)Math.Ceiling((size + spacing / 2) / spacing - 1e-9);
        var result = surface.Sample(origin, spacing, nodes, nodes);
        var lowest = result.Data.Min();
        for (var i = 0; i < result.Data.Length; i++) result.Data[i] -= lowest;
        return result;
    }

    /// <summary>
    /// Where to cut the map, chosen as the real reference sites were: around a lake, with 50 to 300 m of
    /// relief. Without a usable dam site the central square is taken.
    /// </summary>
    private static (Point Origin, (Point At, double Height)? Site) ChooseWindow(IRandomSource random, Causes causes,
        Mesh mesh, double[] ground, double[] area, List<int[]> paths, CancellationToken cancel, double minimumWindowReliefM)
    {
        var centre = (causes.DomainSizeM - MapSizeM) / 2;
        var central = new Point(centre, centre);
        if (causes.LandslideDamHeightM == 0) return (central, null);
        var margin = Math.Min(SearchMarginM, centre);
        const double spacing = SearchSpacingM;
        var size = causes.DomainSizeM - 2 * margin;
        var corner = new Point(margin, margin);
        var region = Crop(mesh, ground, causes, spacing, corner, size);
        var reaches = TerrainWater.Rivers.MapReaches(paths, mesh.Points, area, corner, size);
        TerrainWater.Rivers.SetStages(reaches, region, spacing, causes.FloodRunoffM3PerSPerKm2);
        var nodes = (int)Math.Round(MapSizeM / spacing) + 1;

        (int Col, int Row) Window(Dam dam)
        {
            double rows = 0, cols = 0;
            var count = 0;
            for (var i = 0; i < dam.Lake.Length; i++)
                if (dam.Lake[i])
                {
                    rows += i / region.Cols;
                    cols += i % region.Cols;
                    count++;
                }
            return (Math.Clamp((int)Math.Round(cols / count - (nodes - 1) / 2.0), 0, region.Rows - nodes),
                Math.Clamp((int)Math.Round(rows / count - (nodes - 1) / 2.0), 0, region.Rows - nodes));
        }

        bool Suitable(Dam dam)
        {
            var (column, row) = Window(dam);
            var square = new double[nodes * nodes];
            var inside = 0;
            var onEdge = false;
            for (var r = 0; r < nodes; r++)
                for (var c = 0; c < nodes; c++)
                {
                    square[r * nodes + c] = region[row + r, column + c];
                    if (!dam.Lake[(row + r) * region.Cols + column + c]) continue;
                    inside++;
                    onEdge |= r == 0 || c == 0 || r == nodes - 1 || c == nodes - 1;
                }
            if (inside != dam.Lake.Count(wet => wet) || onEdge) return false;
            var position = dam.Center - new Point(column * spacing, row * spacing);
            if (Math.Min(position.X, position.Y) < 500 || Math.Max(position.X, position.Y) > MapSizeM - 500) return false;
            var relief = Numeric.Percentile(square, 95) - Numeric.Percentile(square, 5);
            return relief >= minimumWindowReliefM && relief <= 300;
        }

        var found = Lakes.Build(reaches, region, spacing, causes.LandslideDamHeightM, random.Stream("dam-search"),
            accept: Suitable, cancel: cancel);
        if (found == null) return (central, null);
        var (firstCol, firstRow) = Window(found);
        var first = new Point(firstCol * spacing, firstRow * spacing);
        return (corner + first, (found.Center - first, found.Height));
    }

    private static void ValidateRelief(double minimumWindowReliefM)
    {
        if (!double.IsFinite(minimumWindowReliefM) || minimumWindowReliefM < 0 || minimumWindowReliefM > 300)
            throw new ArgumentOutOfRangeException(nameof(minimumWindowReliefM));
    }

    /// <summary>Puts rivers, and if a site allows a dammed lake, on a square of the eroded ground.</summary>
    private static Landscape AddWater(IRandomSource random, Causes causes, Mesh mesh, double[] meshGround,
        List<int[]> paths, double[] area, Grid surface, Point origin, (Point At, double Height)? site,
        CancellationToken cancel)
    {
        const double spacing = MapSpacingM;
        var runoff = causes.FloodRunoffM3PerSPerKm2;
        var stream = random.Stream("water");
        var reaches = TerrainWater.Rivers.MapReaches(paths, mesh.Points, area, origin, (surface.Rows - 1) * spacing);
        if (reaches.Count == 0) throw new InvalidOperationException("No river drains enough land to show on this map.");
        TerrainWater.Rivers.SetStages(reaches, surface, spacing, runoff);
        var ground = surface;
        Dam? dam = null;
        var floor = new Dictionary<int, double>();
        var lake = new bool[surface.Data.Length];
        if (causes.LandslideDamHeightM != 0)
            dam = Lakes.Build(reaches, surface, spacing, causes.LandslideDamHeightM, stream, site: site, cancel: cancel);
        if (dam != null)
        {
            (ground, lake) = (dam.Ground, dam.Lake);
            (reaches, floor) = Lakes.Cut(reaches, dam, spacing);
            TerrainWater.Rivers.SetStages(reaches, ground, spacing, runoff, floor);
        }
        if (causes.MeanderWidths != 0)
            Bends.Add(reaches, ground, lake, spacing, runoff, causes.MeanderWidths, causes.ChannelRoughness, stream, cancel);
        Bends.RoundJunctions(reaches, runoff);
        foreach (var reach in reaches) reach.Stage = reach.StartLake >= 0 ? [dam!.Level] : null;
        TerrainWater.Rivers.SetStages(reaches, ground, spacing, runoff, floor);

        var widths = reaches.Select(r => TerrainWater.Rivers.ChannelWidths(r, runoff)).ToArray();
        TerrainWater.Rivers.Scour(reaches, widths.Select(w => w.Depth).ToArray(), runoff);
        var (carved, water) = TerrainWater.Rivers.CutChannels(
            reaches.SelectMany(r => r.Xy).ToArray(), reaches.SelectMany(r => r.Stage!).ToArray(),
            widths.SelectMany(w => w.Width).ToArray(), widths.SelectMany(w => w.Depth).ToArray(), ground, spacing);
        var level = carved.Copy();
        for (var i = 0; i < level.Data.Length; i++)
            if (water.Data[i] > carved.Data[i]) level.Data[i] = water.Data[i];
        var wet = new bool[carved.Data.Length];
        if (dam != null)
            for (var i = 0; i < wet.Length; i++)
                if (dam.Lake[i] && carved.Data[i] < dam.Level) (wet[i], level.Data[i]) = (true, dam.Level);

        var rivers = new List<River>();
        for (var index = 0; index < reaches.Count; index++)
        {
            var reach = reaches[index];
            // Every other point is enough for wide rivers; small ones need all to stay smooth.
            var stride = TerrainWater.Rivers.ChannelSize(Numeric.Median(reach.Area), runoff).Width < 10 ? 1 : 2;
            var keep = Enumerable.Range(0, reach.Xy.Count).Where(i => i % stride == 0 || i == reach.Xy.Count - 1).ToArray();
            rivers.Add(new River(keep.Select(i => reach.Xy[i]).ToArray(), keep.Select(i => reach.Stage![i]).ToArray(),
                keep.Select(i => widths[index].Width[i]).ToArray(), keep.Select(i => widths[index].Depth[i]).ToArray(),
                reach.Downstream, reach.StartLake, reach.EndLake));
        }
        return new Landscape
        {
            Mesh = mesh, MeshGround = meshGround, Origin = origin, Ground = carved, Level = level, Lake = wet,
            LakeStage = dam?.Level ?? 0, DamAt = dam?.Center, Rivers = rivers,
        };
    }
}
