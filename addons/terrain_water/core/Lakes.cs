#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace TerrainWater;

/// <summary>A lake held behind a landslide, and where its river spills over.</summary>
public sealed record Dam(Grid Ground, bool[] Lake, double Level, int Reach, int Exit, Point Center, double Height)
{
    /// <summary>The spillway's way over the debris, or null if it keeps to the old river.</summary>
    public Point[]? Course { get; init; }
    /// <summary>Index of the reach point the course leads back to.</summary>
    public int Rejoin { get; init; }
}

/// <summary>The dam goes where the valley sides stand highest, the place a slide is most likely.</summary>
public static class Lakes
{
    private const double FaceSlope = .2;
    private const double HalfCrestM = 15;
    private const double ReachM = 600; // widest half-valley a slide can block
    private const double ApronM = 14; // height over which debris banks up against what it rests on
    private const double SpillNotchM = 1;
    private const double MinimumLakeM2 = 30_000, MaximumLakeM2 = 800_000;
    private const double MinimumDammedAreaM2 = 3_000_000;
    private static readonly (double Amplitude, double Wavelength)[] Lobes = [(18, 190), (8, 75)];
    private static readonly (double Size, double Height)[] Hummocks = [(8, 2), (20, 5)];

    /// <summary>
    /// Blocks a river at the most confined place that holds a lake, largest river first, trying slides of
    /// the full height and then smaller ones. A site found earlier is tried before searching.
    /// </summary>
    public static Dam? Build(IReadOnlyList<Reach> reaches, Grid ground, double spacing, double height,
        IRandomStream random, double margin = 500, Func<Dam, bool>? accept = null, (Point At, double Height)? site = null,
        CancellationToken cancel = default)
    {
        // Slide debris lies in mounds: small lumps, and hummocks tens of metres across.
        var hummocks = new Grid(ground.Rows, ground.Cols);
        foreach (var (patch, relief) in Hummocks)
        {
            var mounds = Numeric.Gaussian(new Grid(ground.Rows, ground.Cols, random.Normal(ground.Data.Length)), patch / spacing);
            double low = mounds.Data.Min(), range = Math.Max(mounds.Data.Max() - low, 1e-12);
            for (var i = 0; i < hummocks.Data.Length; i++) hummocks.Data[i] += relief * (mounds.Data[i] - low) / range;
        }
        var attempts = new List<(double Slide, Point? At)>();
        if (site is { } known) attempts.Add((known.Height, known.At));
        foreach (var slide in new[] { height, height * 2 / 3, height / 2, height / 3, height / 5 }) attempts.Add((slide, null));
        foreach (var (slide, at) in attempts)
            foreach (var stem in Rivers.Stems(reaches))
            {
                cancel.ThrowIfCancellationRequested();
                if (reaches[stem[^1]].Area[^1] < MinimumDammedAreaM2) break;
                if (DamRiver(reaches, stem, ground, spacing, slide, hummocks, margin, accept, at) is { } dam) return dam;
            }
        return null;
    }

    private static Dam? DamRiver(IReadOnlyList<Reach> reaches, List<int> stem, Grid ground, double spacing, double height,
        Grid hummocks, double margin, Func<Dam, bool>? accept, Point? at)
    {
        var size = (ground.Rows - 1) * spacing;
        var xy = new List<Point>();
        var stage = new List<double>();
        var owner = new List<(int Reach, int Index)>();
        foreach (var i in stem)
        {
            xy.AddRange(reaches[i].Xy);
            stage.AddRange(reaches[i].Stage!);
            for (var k = 0; k < reaches[i].Xy.Count; k++) owner.Add((i, k));
        }
        var span = (int)Math.Round(100 / Rivers.PointSpacingM);
        var radius = (int)Math.Round(150 / spacing);
        int Cell(double v) => (int)Math.Round(v / spacing);

        var candidates = new List<(double Height, int Index)>();
        for (var index = 4 * span; index < xy.Count - 2 * span; index += span)
        {
            var p = xy[index];
            if (at != null || p.X < margin || p.Y < margin || p.X > size - margin || p.Y > size - margin) continue;
            int col = Cell(p.X), row = Cell(p.Y);
            var around = new List<double>();
            for (var r = Math.Max(row - radius, 0); r < Math.Min(row + radius, ground.Rows); r++)
                for (var c = Math.Max(col - radius, 0); c < Math.Min(col + radius, ground.Cols); c++)
                    around.Add(ground[r, c]);
            candidates.Add((Numeric.Percentile([.. around], 90) - stage[index], index));
        }
        if (at is { } position && xy.Count > 6 * span)
        {
            var nearest = 4 * span;
            for (var i = 4 * span; i < xy.Count - 2 * span; i++)
                if (Point.Distance(xy[i], position) < Point.Distance(xy[nearest], position)) nearest = i;
            if (Point.Distance(xy[nearest], position) < 3 * spacing + Rivers.PointSpacingM)
                candidates = [(0, nearest)];
        }

        foreach (var (_, index) in candidates.OrderByDescending(c => c.Height).ThenByDescending(c => c.Index))
        {
            var center = xy[index];
            var along = xy[index + span / 2] - xy[index - span / 2];
            along *= 1 / along.Length;
            int left = Math.Max((int)Math.Floor((center.X - ReachM) / spacing), 0);
            int top = Math.Max((int)Math.Floor((center.Y - ReachM) / spacing), 0);
            int right = Math.Min((int)Math.Ceiling((center.X + ReachM) / spacing) + 1, ground.Cols);
            int bottom = Math.Min((int)Math.Ceiling((center.Y + ReachM) / spacing) + 1, ground.Rows);
            int rows = bottom - top, cols = right - left;
            var across = new double[rows * cols];
            var crest = stage[index] + height;
            var surface = new double[rows * cols];
            // The margin's phase follows the river, so a site keeps its shape on a finer map.
            var phase = 5 * Math.Atan2(along.Y, along.X);
            for (var r = 0; r < rows; r++)
                for (var c = 0; c < cols; c++)
                {
                    double dx = (left + c) * spacing - center.X, dy = (top + r) * spacing - center.Y;
                    var i = r * cols + c;
                    across[i] = dy * along.X - dx * along.Y;
                    // A slide tongue bows downstream and has a lobed margin.
                    var downstream = dx * along.X + dy * along.Y - across[i] * across[i] / (2 * ReachM);
                    foreach (var (amplitude, wavelength) in Lobes)
                        downstream -= amplitude * Math.Sin(2 * Math.PI * across[i] / wavelength + phase);
                    surface[i] = crest - Math.Max(Math.Abs(downstream) - HalfCrestM, 0) * FaceSlope +
                        hummocks[top + r, left + c];
                }
            int damRow = Cell(center.Y) - top, damCol = Cell(center.X) - left;
            var body = Numeric.Component(rows, cols, damRow, damCol, i =>
                ground[top + i / cols, left + i % cols] < surface[i] && Math.Abs(across[i]) < ReachM);
            if (!body[damRow * cols + damCol]) continue;
            var tooWide = false;
            for (var i = 0; i < body.Length; i++)
                if (body[i] && Math.Abs(across[i]) > ReachM - 3 * spacing) tooWide = true;
            if (tooWide) continue;

            // Debris banks into the creases where it meets the ground, so the shore turns smoothly. The
            // banking fades with distance from the slide, so that it leaves no edge of its own.
            var dammed = ground.Copy();
            var away = Numeric.DistanceTo(body, rows, cols);
            for (var i = 0; i < away.Length; i++)
            {
                var weight = Math.Clamp(2 - 2 * away[i] * spacing / (ApronM / FaceSlope), 0, 1);
                if (weight == 0) continue;
                int r = top + i / cols, c = left + i % cols;
                var fill = Math.Max(ApronM - Math.Abs(ground[r, c] - surface[i]), 0);
                var heaped = Math.Max(ground[r, c], surface[i]) + fill * fill / (4 * ApronM);
                dammed[r, c] = ground[r, c] + weight * (heaped - ground[r, c]);
            }

            var level = crest - SpillNotchM;
            var offset = (int)Math.Round((height / FaceSlope + 2 * HalfCrestM) / Rivers.PointSpacingM);
            if (index < offset || index + offset >= xy.Count) continue;
            int Node(Point p) => Cell(p.Y) * ground.Cols + Cell(p.X);
            var seed = Node(xy[index - offset]);
            var lake = Numeric.Component(ground.Rows, ground.Cols, seed / ground.Cols, seed % ground.Cols,
                i => dammed.Data[i] < level);
            var firstWet = -1;
            var lastWet = -1;
            for (var i = 0; i <= index; i++)
                if (lake[Node(xy[i])])
                {
                    if (firstWet < 0) firstWet = i;
                    lastWet = i;
                }
            if (!lake[seed] || firstWet < 0 || lake[Node(xy[index + offset])]) continue;
            var edge = false;
            for (var c = 0; c < ground.Cols; c++) edge |= lake[c] || lake[(ground.Rows - 1) * ground.Cols + c];
            for (var r = 0; r < ground.Rows; r++) edge |= lake[r * ground.Cols] || lake[r * ground.Cols + ground.Cols - 1];
            var area = lake.Count(wet => wet) * spacing * spacing;
            if (edge || area < MinimumLakeM2 || area > MaximumLakeM2 || firstWet < 2) continue;
            var (reach, local) = owner[lastWet + 1];
            var dam = new Dam(dammed, lake, level, reach, local, center, height);
            if (accept != null && !accept(dam)) continue;
            return Spillway(dammed, ground, lake, spacing, xy, owner, reach, index + offset) is { } way
                ? dam with { Course = way.Course, Rejoin = way.Rejoin }
                : dam;
        }
        return null;
    }

    /// <summary>The outlet's course over the debris, and the reach point where it rejoins the old river.</summary>
    private static (Point[] Course, int Rejoin)? Spillway(Grid dammed, Grid ground, bool[] lake, double spacing,
        List<Point> xy, List<(int Reach, int Index)> owner, int reach, int start)
    {
        for (var index = start; index < xy.Count; index++)
        {
            var cell = (int)Math.Round(xy[index].Y / spacing) * ground.Cols + (int)Math.Round(xy[index].X / spacing);
            if (owner[index].Reach != reach) return null;
            if (dammed.Data[cell] - ground.Data[cell] >= .1) continue;
            var route = OverflowRoute(dammed, lake, cell, (int)Math.Round(ReachM / spacing));
            if (route == null || route.Count < 3) return null;
            var x = route.Select(c => c % ground.Cols * spacing).ToArray();
            var y = route.Select(c => c / ground.Cols * spacing).ToArray();
            // Water does not turn the sharp corners a grid path has.
            double[] smoothX = Numeric.Gaussian(x, 8 / spacing, reflect: false), smoothY = Numeric.Gaussian(y, 8 / spacing, reflect: false);
            var points = x.Select((v, i) => i == 0 || i == x.Length - 1
                ? new Point(v, y[i]) : new Point(smoothX[i], smoothY[i])).ToArray();
            var arc = Numeric.ArcLength(points);
            var target = Numeric.Linspace(0, arc[^1], (int)Math.Ceiling(arc[^1] / Rivers.PointSpacingM) + 1);
            return ([.. Numeric.Resample(target, arc, points)], owner[index].Index);
        }
        return null;
    }

    /// <summary>
    /// Grid cells from the lake to <paramref name="target"/> along the way spilled water goes: flooding uphill
    /// from the target until the lake is reached crosses the debris at its lowest saddle.
    /// </summary>
    internal static List<int>? OverflowRoute(Grid surface, bool[] lake, int target, int limit)
    {
        int rows = surface.Rows, cols = surface.Cols;
        var parent = new Dictionary<int, int> { [target] = -1 };
        var queue = new PriorityQueue<int, (double, int)>();
        queue.Enqueue(target, (surface.Data[target], target));
        while (queue.TryDequeue(out var cell, out var key))
        {
            if (lake[cell])
            {
                var path = new List<int>();
                for (; cell >= 0; cell = parent[cell]) path.Add(cell);
                return path;
            }
            for (var dy = -1; dy <= 1; dy++)
                for (var dx = -1; dx <= 1; dx++)
                {
                    int row = cell / cols + dy, col = cell % cols + dx;
                    var other = row * cols + col;
                    if (row < 0 || col < 0 || row >= rows || col >= cols || parent.ContainsKey(other) ||
                        Math.Max(Math.Abs(row - target / cols), Math.Abs(col - target % cols)) > limit) continue;
                    parent[other] = cell;
                    queue.Enqueue(other, (Math.Max(surface.Data[other], key.Item1 + 1e-9), other));
                }
        }
        return null;
    }

    /// <summary>
    /// Ends rivers where they enter the lake and restarts the main river at its spillway. Also returns the
    /// lake level as a floor for every reach that drains into it.
    /// </summary>
    public static (List<Reach> Reaches, Dictionary<int, double> Floor) Cut(
        IReadOnlyList<Reach> reaches, Dam dam, double spacing)
    {
        bool Upstream(int index)
        {
            for (; index >= 0; index = reaches[index].Downstream)
                if (index == dam.Reach) return true;
            return false;
        }

        var pieces = new List<(int Old, Reach Piece)>();
        var outlet = -1;
        for (var index = 0; index < reaches.Count; index++)
        {
            var reach = reaches[index];
            if (!Upstream(index))
            {
                pieces.Add((index, reach));
                continue;
            }
            var stop = index == dam.Reach ? dam.Exit : reach.Xy.Count;
            var wet = -1;
            for (var i = 0; i < stop && wet < 0; i++)
                if (dam.Lake[(int)Math.Round(reach.Xy[i].Y / spacing) * dam.Ground.Cols + (int)Math.Round(reach.Xy[i].X / spacing)])
                    wet = i;
            if (wet < 0)
            {
                if (index != dam.Reach) pieces.Add((index, reach));
            }
            else if (wet >= 2)
                pieces.Add((index, new Reach
                {
                    Xy = reach.Xy.GetRange(0, wet + 1), Area = reach.Area[..(wet + 1)], Start = reach.Start,
                    End = -2 - index, Downstream = reach.Downstream, EndLake = 0,
                }));
            if (index == dam.Reach)
            {
                outlet = pieces.Count;
                var xy = reach.Xy.GetRange(dam.Exit, reach.Xy.Count - dam.Exit);
                var area = reach.Area[dam.Exit..];
                if (dam.Course is { } course)
                {
                    var rest = dam.Rejoin + 1;
                    xy = [.. course, .. reach.Xy.Skip(rest)];
                    area = [.. Enumerable.Repeat(reach.Area[dam.Exit], course.Length), .. reach.Area[rest..]];
                }
                pieces.Add((index, new Reach
                {
                    Xy = xy, Area = area,
                    Start = -1_000_000, End = reach.End, Downstream = reach.Downstream, StartLake = 0,
                    Stage = [dam.Level],
                }));
            }
        }
        var position = new Dictionary<int, int>();
        for (var i = 0; i < pieces.Count; i++) position.TryAdd(pieces[i].Old, i);
        // Decide this before relinking, which edits the reaches that Upstream walks.
        var feedsLake = pieces.Select(p => Upstream(p.Old)).ToArray();
        var result = new List<Reach>();
        var floor = new Dictionary<int, double>();
        for (var i = 0; i < pieces.Count; i++)
        {
            var piece = pieces[i].Piece;
            if (feedsLake[i] && i != outlet) floor[i] = dam.Level;
            if (piece.EndLake >= 0) piece.Downstream = outlet;
            else if (piece.Downstream >= 0) piece.Downstream = position.GetValueOrDefault(piece.Downstream, -1);
            if (piece.StartLake < 0) piece.Stage = null;
            result.Add(piece);
        }
        return (result, floor);
    }
}
