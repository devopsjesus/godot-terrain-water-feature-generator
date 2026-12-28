#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace TerrainWater;

public enum Feature { River, Junction, Lake }

/// <summary>
/// A game-sized square of a landscape: ground every half metre and a water sheet. Ground texture finer than
/// the mesh is added noise, not modelled terrain.
/// </summary>
public sealed class GameWindow
{
    public const double SpacingM = .5;
    private const double RiverStepM = .5;
    private const double LakeDrift = .15;
    private const double MouthM = 14; // how far an inflow's channel carries on into the lake
    private const double MostFlare = .25; // metres of extra width per metre along a stream nearing a junction
    private const double BankReachM = 40;
    private const double LeveeM = 2;
    private const int MostTries = 8;

    public required int SizeM { get; init; }
    public required Point Origin { get; init; }
    /// <summary>Ground heights from 0 at the lowest, row by row along y, <c>2 * SizeM + 1</c> a side.</summary>
    public required float[] Heights { get; init; }
    /// <summary>
    /// The height of the low ground beside the water, for games that colour or place things by height.
    /// </summary>
    public required float FloodplainHeight { get; init; }
    /// <summary>The lake's surface height, or null where the square has no lake.</summary>
    public required float? LakeLevel { get; init; }
    /// <summary>Five values per vertex: x, water level, y, and the flow direction along x and y.</summary>
    public required float[] WaterVertices { get; init; }
    public required int[] WaterIndices { get; init; }
    /// <summary>
    /// The width of the channel nearest each one-metre cell, measured to its banks, <see cref="SizeM"/> a side,
    /// row by row along y; for shading banks.
    /// </summary>
    public required float[] CellChannelWidths { get; init; }

    /// <summary>
    /// The water in each one-metre cell, <see cref="SizeM"/> a side, row by row along y. A cell is wet where the
    /// sheet reaches the ground at any of its half-metre vertices; its level and flow are those at its centre.
    /// </summary>
    /// <param name="heights">
    /// Ground to test against, laid out as <see cref="Heights"/>, for a game that has reshaped it.
    /// </param>
    /// <returns>Surface heights, NaN where dry, and flow directions, zero where dry.</returns>
    public (float[] Levels, Point[] Flow) WaterCells(float[]? heights = null)
    {
        heights ??= Heights;
        var ground = 2 * SizeM + 1;
        if (heights.Length != ground * ground)
            throw new ArgumentException("Heights must be laid out as the window's own.", nameof(heights));
        var side = SizeM + 1;
        var vertex = new int[side * side];
        Array.Fill(vertex, -1);
        for (var i = 0; i < WaterVertices.Length; i += 5)
            vertex[(int)WaterVertices[i + 2] * side + (int)WaterVertices[i]] = i;

        var levels = new float[SizeM * SizeM];
        Array.Fill(levels, float.NaN);
        var flow = new Point[SizeM * SizeM];
        for (var row = 0; row < SizeM; row++)
            for (var col = 0; col < SizeM; col++)
            {
                var first = row * side + col;
                int nw = vertex[first], ne = vertex[first + 1], sw = vertex[first + side], se = vertex[first + side + 1];
                // The sheet's two triangles, as WaterMesh splits the cell; both lie on the diagonal from nw to se.
                bool upper = nw >= 0 && ne >= 0 && se >= 0, lower = nw >= 0 && se >= 0 && sw >= 0;
                var reached = false;
                for (var z = 0; z <= 2 && !reached; z++)
                    for (var x = 0; x <= 2 && !reached; x++)
                    {
                        float across = x * .5f, down = z * .5f, water;
                        if (upper && down <= across)
                            water = (1 - across) * WaterVertices[nw + 1] + (across - down) * WaterVertices[ne + 1] +
                                down * WaterVertices[se + 1];
                        else if (lower && down >= across)
                            water = (1 - down) * WaterVertices[nw + 1] + across * WaterVertices[se + 1] +
                                (down - across) * WaterVertices[sw + 1];
                        else continue;
                        // Ground that only just meets the sheet counts as wet.
                        reached = heights[(2 * row + z) * ground + 2 * col + x] <= water + .002f;
                    }
                if (!reached) continue;
                float Centre(int value) => (WaterVertices[nw + value] + WaterVertices[se + value]) / 2;
                levels[row * SizeM + col] = Centre(1);
                flow[row * SizeM + col] = new(Centre(3), Centre(4));
            }
        return (levels, flow);
    }

    private sealed record Channel(Point[] Xy, double[] Stage, double[] Width, double[] Depth, int Downstream,
        bool IntoLake, bool FromLake);

    private static Channel Densify(River river)
    {
        var xy = new List<Point> { river.Xy[0] };
        var keep = new List<int> { 0 };
        for (var i = 1; i < river.Xy.Length; i++)
            if (Point.Distance(river.Xy[i], river.Xy[i - 1]) > 1e-6)
            {
                xy.Add(river.Xy[i]);
                keep.Add(i);
            }
        var arc = Numeric.ArcLength(xy);
        var target = Numeric.Linspace(0, arc[^1], (int)Math.Ceiling(arc[^1] / RiverStepM) + 1);
        double[] Along(double[] values) => Numeric.Interp(target, arc, keep.Select(i => values[i]).ToArray());
        var x = Spline.Evaluate(arc, xy.Select(p => p.X).ToArray(), target, natural: true);
        var y = Spline.Evaluate(arc, xy.Select(p => p.Y).ToArray(), target, natural: true);
        return new Channel(Enumerable.Range(0, target.Length).Select(i => new Point(x[i], y[i])).ToArray(),
            Along(river.Stage), Along(river.Width), Along(river.Depth), river.Downstream,
            river.EndLake >= 0, river.StartLake >= 0);
    }

    /// <summary>
    /// Where streams run together they share one width. Keeps it up to the join, and flares a stream into it
    /// gradually rather than in a step.
    /// </summary>
    private static Channel ShareWidth(Channel river)
    {
        if (river.Downstream < 0 || river.FromLake) return river;
        var arc = Numeric.ArcLength(river.Xy);
        var width = (double[])river.Width.Clone();
        for (var i = 1; i < width.Length; i++) width[i] = Math.Max(width[i], width[i - 1]);
        for (var i = width.Length - 2; i >= 0; i--)
            width[i] = Math.Max(width[i], width[i + 1] - MostFlare * (arc[i + 1] - arc[i]));
        return river with { Width = width };
    }

    /// <summary>Carries an inflow on into the lake, widening, so that no stub or sill is left between them.</summary>
    private static Channel OpenMouth(Channel river)
    {
        var back = Math.Min(river.Xy.Length, (int)Math.Round(5 / RiverStepM) + 1);
        var heading = river.Xy[^1] - river.Xy[^back];
        heading *= 1 / Math.Max(heading.Length, 1e-9);
        var more = (int)Math.Round(MouthM / RiverStepM);
        var arc = Numeric.ArcLength(river.Xy);
        var last = river.Width[^1];
        double[] Held(double[] values) => [.. values, .. Enumerable.Repeat(values[^1], more)];
        var width = Held(river.Width);
        for (var i = 0; i < width.Length; i++)
        {
            var shortOfMouth = i < river.Xy.Length ? arc[^1] - arc[i] : 0;
            width[i] *= 1 + Rivers.SpillFlare * Math.Exp(-shortOfMouth / (Rivers.SpillFlareWidths * last));
        }
        return river with
        {
            Xy = [.. river.Xy, .. Enumerable.Range(1, more).Select(i => river.Xy[^1] + heading * (i * RiverStepM))],
            Stage = Held(river.Stage), Width = width, Depth = Held(river.Depth),
        };
    }

    /// <summary>Where channels meet, with the width of the smaller one.</summary>
    private static List<(Point At, double Width)> Junctions(IReadOnlyList<Channel> channels)
    {
        var result = new List<(Point, double)>();
        for (var i = 0; i < channels.Count; i++)
        {
            var widths = channels.Where(c => c.Downstream == i && !c.IntoLake).Select(c => c.Width[^1]).ToArray();
            if (widths.Length > 1) result.Add((channels[i].Xy[0], widths.Min()));
        }
        return result;
    }

    /// <summary>Squares showing a feature, best first, preferring gentle country to build on.</summary>
    private static IEnumerable<Point> RankOrigins(IReadOnlyList<Channel> channels, Grid ground, double spacing,
        bool[] lake, double size, Feature feature)
    {
        var extent = (ground.Rows - 1) * spacing;
        var gentle = new bool[ground.Data.Length];
        for (var row = 0; row < ground.Rows; row++)
            for (var col = 0; col < ground.Cols; col++)
            {
                int up = Math.Max(row - 1, 0), down = Math.Min(row + 1, ground.Rows - 1);
                int west = Math.Max(col - 1, 0), east = Math.Min(col + 1, ground.Cols - 1);
                var dy = (ground[down, col] - ground[up, col]) / ((down - up) * spacing);
                var dx = (ground[row, east] - ground[row, west]) / ((east - west) * spacing);
                gentle[row * ground.Cols + col] = Math.Sqrt(dx * dx + dy * dy) < .08;
            }
        var junctions = Junctions(channels);
        var mouths = channels.Where(c => c.IntoLake).Select(c => c.Xy[^1]).ToArray();
        var spillways = channels.Where(c => c.FromLake).Select(c => c.Xy[0]).ToArray();
        var lakeCells = lake.Count(wet => wet);

        var centers = new List<Point>();
        if (feature == Feature.River)
        {
            var all = channels.SelectMany(c => c.Xy).ToArray();
            for (var i = 0; i < all.Length; i += (int)(20 / RiverStepM)) centers.Add(all[i]);
        }
        else if (feature == Feature.Junction)
        {
            foreach (var (point, _) in junctions)
                for (var x = -80; x <= 80; x += 40)
                    for (var y = -80; y <= 80; y += 40)
                        centers.Add(point + new Point(x, y));
        }
        else if (lakeCells > 0)
        {
            var wet = Enumerable.Range(0, lake.Length).Where(i => lake[i]).ToArray();
            var every = (int)Math.Round(20 / spacing);
            int top = wet.Min(i => i / ground.Cols), bottom = wet.Max(i => i / ground.Cols);
            int left = wet.Min(i => i % ground.Cols), right = wet.Max(i => i % ground.Cols);
            for (var row = top; row <= bottom; row += every)
                for (var col = left; col <= right; col += every)
                    centers.Add(new(col * spacing, row * spacing));
        }

        var ranked = new List<(Point Origin, double Score)>();
        var nodes = (int)(size / spacing) + 1;
        var square = new double[nodes * nodes];
        foreach (var center in centers)
        {
            var origin = new Point(
                Math.Round(Math.Clamp(center.X - size / 2, 0, extent - size) / spacing) * spacing,
                Math.Round(Math.Clamp(center.Y - size / 2, 0, extent - size) / spacing) * spacing);
            int column = (int)(origin.X / spacing), firstRow = (int)(origin.Y / spacing);
            int flat = 0, wet = 0;
            double lowest = double.PositiveInfinity, highest = double.NegativeInfinity;
            for (var r = 0; r < nodes; r++)
                for (var c = 0; c < nodes; c++)
                {
                    var cell = (firstRow + r) * ground.Cols + column + c;
                    var height = square[r * nodes + c] = ground.Data[cell];
                    lowest = Math.Min(lowest, height);
                    highest = Math.Max(highest, height);
                    if (gentle[cell]) flat++;
                    if (lake[cell]) wet++;
                }
            var share = wet / (double)square.Length;
            if (feature == Feature.Lake ? share is < .12 or > .45 : wet > 0) continue;
            // Room to build and walk, and hills that do not wall the map in.
            var score = .2 + flat / (double)square.Length;
            if (!(highest - lowest <= 35))
            {
                var relief = Numeric.Percentile(square, 98) - Numeric.Percentile(square, 2);
                score *= Math.Min(1, Math.Pow(35 / Math.Max(relief, 1), 2));
            }
            bool Inside(Point p, double margin = 0) => p.X >= origin.X + margin && p.Y >= origin.Y + margin &&
                p.X <= origin.X + size - margin && p.Y <= origin.Y + size - margin;
            if (feature == Feature.Lake)
            {
                // As much of the whole lake as fits, with the rivers that feed it and its dam.
                var inlets = mouths.Count(p => Inside(p));
                score *= wet / (double)lakeCells * (inlets > 0 ? 1 : 0) * (1 + inlets) *
                    (spillways.Any(p => Inside(p)) ? 3 : 1);
            }
            else
            {
                double width = 0;
                foreach (var channel in channels)
                    for (var i = 0; i < channel.Xy.Length; i++)
                        if (Inside(channel.Xy[i])) width += channel.Width[i];
                score *= width;
            }
            if (feature == Feature.Junction)
            {
                var inner = junctions.Where(j => Inside(j.At, size / 5)).Select(j => j.Width).DefaultIfEmpty(0).Max();
                score *= inner * inner;
            }
            if (score > 0) ranked.Add((origin, score));
        }
        // A stable sort, so that equal scores keep their first-found order.
        return ranked.OrderByDescending(r => r.Score).Select(r => r.Origin);
    }

    /// <summary>A <paramref name="size"/> metre square of a landscape, framed around a feature.</summary>
    /// <param name="accept">
    /// Whether a square will do, for instance because a game can be played on it. Squares are offered from the
    /// best framing down.
    /// </param>
    /// <param name="minimumLakeDepthM">
    /// Minimum depth in a sufficiently broad lake interior. Zero keeps the natural bed.
    /// </param>
    public static GameWindow Cut(Landscape map, IRandomSource random, int size = 320, Feature feature = Feature.River,
        double roughness = 1, Func<GameWindow, bool>? accept = null, double minimumLakeDepthM = 0)
    {
        if (size <= 0 || size % 32 != 0) throw new ArgumentException("Size must be a positive multiple of 32 m.");
        if (!double.IsFinite(minimumLakeDepthM) || minimumLakeDepthM < 0)
            throw new ArgumentOutOfRangeException(nameof(minimumLakeDepthM));
        var channels = map.Rivers.Select(Densify).ToArray();
        var tried = new List<Point>();
        foreach (var origin in RankOrigins(channels, map.Ground, Landscape.MapSpacingM, map.Lake, size, feature))
        {
            // Squares that nearly overlap would fail alike.
            if (tried.Any(other => Point.Distance(other, origin) < size / 4.0)) continue;
            tried.Add(origin);
            var window = CutAt(map, random, channels, origin, size, roughness, minimumLakeDepthM);
            if (accept == null || accept(window)) return window;
            if (tried.Count == MostTries) break;
        }
        throw new InvalidOperationException(tried.Count == 0
            ? $"No square of this size shows a {feature.ToString().ToLowerInvariant()}."
            : $"No suitable square shows a {feature.ToString().ToLowerInvariant()}.");
    }

    private static GameWindow CutAt(Landscape map, IRandomSource random, Channel[] channels, Point origin, int size,
        double roughness, double minimumLakeDepthM)
    {
        const double spacing = Landscape.MapSpacingM;
        var side = (int)(size / SpacingM) + 1;
        var points = map.Mesh.Points;
        var offset = map.Origin;
        var near = Enumerable.Range(0, points.Length).Where(i =>
        {
            var p = points[i] - offset - origin;
            return p.X >= -100 && p.Y >= -100 && p.X <= size + 100 && p.Y <= size + 100;
        }).ToArray();
        var surface = new CloughTocher(near.Select(i => points[i] - offset).ToArray(),
            near.Select(i => map.MeshGround[i]).ToArray());
        var smooth = surface.Sample(origin, SpacingM, side, side);
        var column = (int)Math.Round(origin.X / spacing);
        var firstRow = (int)Math.Round(origin.Y / spacing);
        var nodes = (int)(size / spacing) + 1;
        var mapped = surface.Sample(origin, spacing, nodes, nodes);
        var raised = new Grid(nodes, nodes);
        for (var r = 0; r < nodes; r++)
            for (var c = 0; c < nodes; c++)
                raised[r, c] = map.Ground[firstRow + r, column + c] - mapped[r, c];
        // The map's heights start from its own lowest point; most of its nodes are uncut.
        var datum = Numeric.Median(raised.Data);
        // What stands above the mesh is the landslide that dams the lake.
        var above = new Grid(nodes, nodes, raised.Data.Select(v => Math.Max(v - datum, 0)).ToArray());
        const double step = SpacingM / spacing;
        for (var r = 0; r < side; r++)
            for (var c = 0; c < side; c++)
                smooth[r, c] += datum + above.Sample(r * step, c * step);

        var wetNodes = new bool[nodes * nodes];
        for (var r = 0; r < nodes; r++)
            for (var c = 0; c < nodes; c++)
                wetNodes[r * nodes + c] = map.Lake[(firstRow + r) * map.Ground.Cols + column + c];
        var hasLake = wetNodes.Any(wet => wet);
        var widened = hasLake ? Numeric.Dilate(wetNodes, nodes, nodes, 4) : wetNodes;
        var reach = new bool[side * side];
        for (var r = 0; r < side; r++)
            for (var c = 0; c < side; c++)
                reach[r * side + c] = widened[(int)Math.Floor(r * step + .5) * nodes + (int)Math.Floor(c * step + .5)];
        var stage = hasLake ? map.LakeStage : double.NegativeInfinity;

        var local = new List<Channel>();
        foreach (var course in channels)
        {
            var channel = course.IntoLake ? OpenMouth(course) : ShareWidth(course);
            var keep = Enumerable.Range(0, channel.Xy.Length).Where(i =>
            {
                var p = channel.Xy[i] - origin;
                return p.X > -BankReachM && p.Y > -BankReachM && p.X < size + BankReachM && p.Y < size + BankReachM;
            }).ToArray();
            if (keep.Length > 1)
                local.Add(channel with
                {
                    Xy = keep.Select(i => channel.Xy[i] - origin).ToArray(),
                    Stage = keep.Select(i => channel.Stage[i]).ToArray(),
                    Width = keep.Select(i => channel.Width[i]).ToArray(),
                    Depth = keep.Select(i => channel.Depth[i]).ToArray(),
                });
        }
        var (ground, level, beyond, width) = FineGround(smooth, local, roughness, random.Stream("texture"), reach, stage);
        if (hasLake && minimumLakeDepthM > 0) DeepenLake(ground, reach, stage, minimumLakeDepthM);

        // The low end of the ground beside the water. With a lake the slide stands far above the ground below
        // it, so all the dry ground counts.
        var low = Numeric.Percentile(Enumerable.Range(0, beyond.Length)
            .Where(i => beyond[i] > 3 && (hasLake ? !(reach[i] && ground.Data[i] < stage) : beyond[i] < 15))
            .Select(i => ground.Data[i]).ToArray(), 10);
        var inLake = new bool[side * side];
        for (var i = 0; i < inLake.Length; i++) inLake[i] = reach[i] && ground.Data[i] < stage;
        var lowest = ground.Data.Min();
        for (var i = 0; i < ground.Data.Length; i++)
        {
            ground.Data[i] -= lowest;
            level.Data[i] -= lowest;
        }
        Point? outlet = hasLake ? map.DamAt!.Value - origin : null;
        var (vertices, indices) = WaterMesh(ground, level, local, inLake, outlet);
        var channelWidths = new float[size * size];
        for (var row = 0; row < size; row++)
            for (var col = 0; col < size; col++)
                channelWidths[row * size + col] = (float)width[(2 * row + 1) * side + 2 * col + 1];
        return new GameWindow
        {
            SizeM = size, Origin = origin, Heights = ground.Data.Select(v => (float)v).ToArray(),
            FloodplainHeight = (float)(low - lowest), LakeLevel = hasLake ? (float)(stage - lowest) : null,
            WaterVertices = vertices, WaterIndices = indices, CellChannelWidths = channelWidths,
        };
    }

    private static void DeepenLake(Grid ground, bool[] reach, double stage, double depth)
    {
        var dry = new bool[ground.Data.Length];
        for (var i = 0; i < dry.Length; i++) dry[i] = !reach[i] || ground.Data[i] >= stage;
        var shore = Numeric.DistanceTo(dry, ground.Rows, ground.Cols);
        const double shoreWidthM = 12;
        for (var i = 0; i < dry.Length; i++)
        {
            if (dry[i]) continue;
            var t = Math.Clamp(shore[i] * SpacingM / shoreWidthM, 0, 1);
            var basin = depth * t * t * (3 - 2 * t);
            ground.Data[i] = Math.Min(ground.Data[i], stage - basin);
        }
    }

    /// <summary>Roughens the ground, cuts its channels and fills the lake.</summary>
    private static (Grid Ground, Grid Level, double[] Beyond, double[] Width) FineGround(Grid smooth,
        IReadOnlyList<Channel> channels, double roughness, IRandomStream random, bool[] lake, double stage)
    {
        var side = smooth.Rows;
        var beyond = new double[side * side];
        var bankStage = new double[side * side];
        var bankWidth = new double[side * side];
        Array.Fill(beyond, double.PositiveInfinity);
        foreach (var channel in channels)
        {
            var index = new PointIndex(channel.Xy);
            Parallel.For(0, side, row =>
            {
                for (var col = 0; col < side; col++)
                {
                    var (nearest, distance) = index.Nearest(new(col * SpacingM, row * SpacingM));
                    var outside = distance - channel.Width[nearest] / 2;
                    var i = row * side + col;
                    if (outside < beyond[i])
                        (beyond[i], bankStage[i], bankWidth[i]) = (outside, channel.Stage[nearest], channel.Width[nearest]);
                }
            });
        }

        var baseGround = smooth.Copy();
        if (roughness != 0)
        {
            var texture = new double[side * side];
            foreach (var (patch, part) in new[] { (24.0, .6), (9.0, .3), (3.0, .1) })
            {
                var cells = (int)Math.Ceiling(side * SpacingM / patch) + 3;
                var lattice = new Grid(cells, cells, random.Normal(cells * cells));
                for (var r = 0; r < side; r++)
                    for (var c = 0; c < side; c++)
                        texture[r * side + c] += part * Cubic(lattice, r * SpacingM / patch + 1, c * SpacingM / patch + 1);
            }
            for (var r = 0; r < side; r++)
                for (var c = 0; c < side; c++)
                {
                    int up = Math.Max(r - 1, 0), down = Math.Min(r + 1, side - 1);
                    int west = Math.Max(c - 1, 0), east = Math.Min(c + 1, side - 1);
                    var dy = (smooth[down, c] - smooth[up, c]) / ((down - up) * SpacingM);
                    var dx = (smooth[r, east] - smooth[r, west]) / ((east - west) * SpacingM);
                    var i = r * side + c;
                    var height = Math.Min(.08 + 1.5 * Math.Sqrt(dx * dx + dy * dy), .6) * Math.Clamp(beyond[i] / 10, 0, 1);
                    baseGround.Data[i] += roughness * height * texture[i];
                }
        }

        var ground = baseGround.Copy();
        var water = new Grid(side, side);
        Array.Fill(water.Data, double.NegativeInfinity);
        // One channel at a time, so a stream cannot shape the bed of the river it joins.
        foreach (var channel in channels)
        {
            var (cut, level) = Rivers.CutChannels(channel.Xy, channel.Stage, channel.Width, channel.Depth, baseGround,
                SpacingM, BankReachM);
            for (var i = 0; i < ground.Data.Length; i++)
            {
                ground.Data[i] = Math.Min(ground.Data[i], cut.Data[i]);
                water.Data[i] = Math.Max(water.Data[i], level.Data[i]);
            }
        }
        for (var i = 0; i < ground.Data.Length; i++)
        {
            // A low bank keeps the water sheet from ending in mid air over a hollow.
            if (beyond[i] >= 0 && beyond[i] < LeveeM && !lake[i]) ground.Data[i] = Math.Max(ground.Data[i], bankStage[i] + .05);
            if (lake[i] && ground.Data[i] < stage) water.Data[i] = Math.Max(water.Data[i], stage);
            if (!(water.Data[i] > ground.Data[i])) water.Data[i] = ground.Data[i];
        }
        return (ground, water, beyond, bankWidth);
    }

    /// <summary>Catmull-Rom interpolation of a lattice of random values.</summary>
    private static double Cubic(Grid lattice, double row, double col)
    {
        static double Blend(double a, double b, double c, double d, double t) =>
            b + .5 * t * (c - a + t * (2 * a - 5 * b + 4 * c - d + t * (3 * (b - c) + d - a)));
        int top = (int)row, left = (int)col;
        double down = row - top, across = col - left;
        double At(int r, int c) => lattice[Math.Clamp(r, 0, lattice.Rows - 1), Math.Clamp(c, 0, lattice.Cols - 1)];
        double Row(int r) => Blend(At(r, left - 1), At(r, left), At(r, left + 1), At(r, left + 2), across);
        return Blend(Row(top - 1), Row(top), Row(top + 1), Row(top + 2), down);
    }

    /// <summary>A one-metre water sheet; lake water drifts slowly toward the outlet and the rest follows its river.</summary>
    private static (float[], int[]) WaterMesh(Grid ground, Grid level, IReadOnlyList<Channel> channels, bool[] lake,
        Point? outlet)
    {
        var side = (ground.Rows - 1) / 2 + 1;
        var bed = new double[side * side];
        var surface = new double[side * side];
        for (var r = 0; r < side; r++)
            for (var c = 0; c < side; c++)
                (bed[r * side + c], surface[r * side + c]) = (ground[2 * r, 2 * c], level[2 * r, 2 * c]);

        // The sheet reaches one node under its banks, so the terrain draws the shoreline.
        var stage = new double[side * side];
        var covered = new bool[side * side];
        for (var r = 0; r < side; r++)
            for (var c = 0; c < side; c++)
            {
                var i = r * side + c;
                if (surface[i] > bed[i]) (covered[i], stage[i]) = (true, surface[i]);
                else
                {
                    var highest = double.NegativeInfinity;
                    for (var y = Math.Max(r - 1, 0); y <= Math.Min(r + 1, side - 1); y++)
                        for (var x = Math.Max(c - 1, 0); x <= Math.Min(c + 1, side - 1); x++)
                            if (surface[y * side + x] > bed[y * side + x])
                                highest = Math.Max(highest, surface[y * side + x]);
                    (covered[i], stage[i]) = (bed[i] >= highest && !double.IsNegativeInfinity(highest), highest);
                }
            }

        var xy = channels.SelectMany(c => c.Xy).ToArray();
        var flows = channels.SelectMany(c =>
        {
            var x = Numeric.Gradient(c.Xy.Select(p => p.X).ToArray());
            var y = Numeric.Gradient(c.Xy.Select(p => p.Y).ToArray());
            return x.Select((v, i) => new Point(v, y[i]) * (1 / Math.Max(Math.Sqrt(v * v + y[i] * y[i]), 1e-9)));
        }).ToArray();
        var index = new PointIndex(xy);
        var current = new Point[side * side];
        var speed = new double[side * side];
        for (var i = 0; i < covered.Length; i++)
        {
            if (!covered[i]) continue;
            var at = new Point(i % side * 2 * SpacingM, i / side * 2 * SpacingM);
            var flow = flows[index.Nearest(at).Index];
            if (outlet is { } toward && lake[(int)(at.Y / SpacingM) * ground.Cols + (int)(at.X / SpacingM)])
                flow = (toward - at) * (LakeDrift / Math.Max((toward - at).Length, 1e-9));
            (current[i], speed[i]) = (flow, flow.Length);
        }
        Mix(current, speed, covered, side);

        var vertices = new List<float>();
        var number = new int[side * side];
        Array.Fill(number, -1);
        for (var i = 0; i < covered.Length; i++)
        {
            if (!covered[i]) continue;
            var at = new Point(i % side * 2 * SpacingM, i / side * 2 * SpacingM);
            var flow = current[i] * (speed[i] / Math.Max(current[i].Length, 1e-9));
            number[i] = vertices.Count / 5;
            vertices.AddRange([(float)at.X, (float)stage[i], (float)at.Y, (float)flow.X, (float)flow.Y]);
        }
        var indices = new List<int>();
        for (var r = 0; r + 1 < side; r++)
            for (var c = 0; c + 1 < side; c++)
            {
                int a = number[r * side + c], b = number[r * side + c + 1];
                int d = number[(r + 1) * side + c], e = number[(r + 1) * side + c + 1];
                // Godot draws clockwise faces seen from above.
                if (a >= 0 && b >= 0 && e >= 0) indices.AddRange([a, b, e]);
                if (a >= 0 && e >= 0 && d >= 0) indices.AddRange([a, e, d]);
            }
        return ([.. vertices], [.. indices]);
    }

    /// <summary>
    /// Where currents meet they turn into one another over a few metres, not along a line: each pass averages
    /// every wet cell's heading and speed with those of its wet neighbours.
    /// </summary>
    private static void Mix(Point[] current, double[] speed, bool[] wet, int side)
    {
        const int passes = 40; // spreads a change over about 4 m
        var cells = Enumerable.Range(0, wet.Length).Where(i => wet[i]).ToArray();
        Point[] heading = (Point[])current.Clone(), nextHeading = (Point[])current.Clone();
        double[] pace = (double[])speed.Clone(), nextPace = (double[])speed.Clone();
        for (var pass = 0; pass < passes; pass++)
        {
            foreach (var i in cells)
            {
                var (sum, total, count) = (heading[i], pace[i], 1);
                void Add(int j, bool inside)
                {
                    if (inside && wet[j]) (sum, total, count) = (sum + heading[j], total + pace[j], count + 1);
                }
                Add(i - 1, i % side > 0);
                Add(i + 1, i % side < side - 1);
                Add(i - side, i >= side);
                Add(i + side, i < wet.Length - side);
                (nextHeading[i], nextPace[i]) = (sum * (1.0 / count), total / count);
            }
            (heading, nextHeading, pace, nextPace) = (nextHeading, heading, nextPace, pace);
        }
        heading.CopyTo(current, 0);
        pace.CopyTo(speed, 0);
    }
}
