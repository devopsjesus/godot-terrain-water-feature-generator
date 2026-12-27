#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace TerrainWater;

/// <summary>One stretch of river between heads, junctions, lakes and map edges.</summary>
public sealed class Reach
{
    public required List<Point> Xy { get; set; }
    /// <summary>Drainage area at each point, m2.</summary>
    public required double[] Area { get; set; }
    public int Start { get; set; }
    public int End { get; set; }
    public int Downstream { get; set; } = -1;
    public int StartLake { get; set; } = -1;
    public int EndLake { get; set; } = -1;
    public double[]? Stage { get; set; }
}

/// <summary>Rivers on the eroded ground. Channel size follows flow (Leopold and Maddock, 1953).</summary>
public static class Rivers
{
    public const double MinimumWidthM = 4;
    public const double PointSpacingM = 4;
    public const double BankSlope = .6;
    public const double SpillFlare = 1.5;
    public const double SpillFlareWidths = 2.5;

    public static (double Width, double Depth) ChannelSize(double area, double runoff)
    {
        var flow = runoff * area / 1e6;
        return (Math.Max(MinimumWidthM, 4 * Math.Sqrt(flow)), Math.Max(.3, .3 * Math.Pow(flow, .4)));
    }

    /// <summary>Width and depth along a reach; a lake's spillway notch flares where it leaves the lake.</summary>
    public static (double[] Width, double[] Depth) ChannelWidths(Reach reach, double runoff)
    {
        var width = reach.Area.Select(a => ChannelSize(a, runoff).Width).ToArray();
        var depth = reach.Area.Select(a => ChannelSize(a, runoff).Depth).ToArray();
        if (reach.StartLake >= 0)
        {
            var arc = Numeric.ArcLength(reach.Xy);
            var first = width[0];
            for (var i = 0; i < width.Length; i++)
                width[i] *= 1 + SpillFlare * Math.Exp(-arc[i] / (SpillFlareWidths * first));
        }
        return (width, depth);
    }

    /// <summary>Splits the channel network into node paths between heads, junctions and outlets.</summary>
    public static List<int[]> Chains(int[] receiver, double[] area, double threshold)
    {
        var channel = new bool[receiver.Length];
        var donors = new int[receiver.Length];
        for (var i = 0; i < receiver.Length; i++)
        {
            channel[i] = area[i] >= threshold && receiver[i] != i;
            if (channel[i]) donors[receiver[i]]++;
        }
        var paths = new List<int[]>();
        for (var start = 0; start < receiver.Length; start++)
        {
            if (!channel[start] || donors[start] == 1) continue;
            var path = new List<int> { start };
            while (true)
            {
                var node = receiver[path[^1]];
                path.Add(node);
                if (!channel[node] || donors[node] != 1) break;
            }
            paths.Add([.. path]);
        }
        return paths;
    }

    /// <summary>Smooths mesh zigzags and keeps the parts of each path inside the square map.</summary>
    public static List<Reach> MapReaches(IReadOnlyList<int[]> paths, Point[] points, double[] area, Point origin, double size)
    {
        var reaches = new List<Reach>();
        var chainOf = new List<int>();
        var firstPiece = new Dictionary<int, int>();
        var spare = points.Length;
        for (var index = 0; index < paths.Count; index++)
        {
            var path = paths[index];
            var xy = path.Select(n => points[n] - origin).ToArray();
            if (xy.Length > 4)
            {
                var x = Numeric.Gaussian(xy.Select(p => p.X).ToArray(), 1.5, reflect: false);
                var y = Numeric.Gaussian(xy.Select(p => p.Y).ToArray(), 1.5, reflect: false);
                for (var i = 1; i < xy.Length - 1; i++) xy[i] = new(x[i], y[i]);
            }
            var arc = Numeric.ArcLength(xy);
            var target = Numeric.Linspace(0, arc[^1], Math.Max(2, (int)Math.Ceiling(arc[^1] / PointSpacingM) + 1));
            var dense = Numeric.Resample(target, arc, xy);
            var flow = Numeric.Interp(target, arc, path.Select(n => area[n]).ToArray());
            // The junction node carries the combined area of the branches below it.
            var cap = area[path[^2]];
            for (var i = 0; i < flow.Length; i++) flow[i] = Math.Min(flow[i], cap);
            var inside = dense.Select(p => p.X >= 0 && p.Y >= 0 && p.X <= size && p.Y <= size).ToArray();
            for (var first = 0; first < dense.Count;)
            {
                var end = first + 1;
                while (end < dense.Count && inside[end] == inside[first]) end++;
                if (inside[first] && end - first >= 3)
                {
                    int from = path[0], to = path[^1];
                    if (first != 0) from = spare++;
                    if (end != dense.Count) to = spare++;
                    if (first == 0) firstPiece[path[0]] = reaches.Count;
                    reaches.Add(new Reach
                    {
                        Xy = dense.GetRange(first, end - first), Area = flow[first..end], Start = from, End = to,
                    });
                    chainOf.Add(index);
                }
                first = end;
            }
        }
        for (var i = 0; i < reaches.Count; i++)
            if (reaches[i].End == paths[chainOf[i]][^1])
                reaches[i].Downstream = firstPiece.GetValueOrDefault(reaches[i].End, -1);
        return reaches;
    }

    /// <summary>Water levels just below the banks that never rise downstream.</summary>
    /// <param name="floor">Reaches that cannot drop under a level: that of the lake they feed.</param>
    public static void SetStages(IReadOnlyList<Reach> reaches, Grid ground, double spacing, double runoff,
        IReadOnlyDictionary<int, double>? floor = null)
    {
        var incoming = Enumerable.Range(0, reaches.Count).Where(i => reaches[i].Downstream >= 0)
            .ToLookup(i => reaches[i].Downstream);
        // Area only grows downstream, so this visits every branch before its trunk.
        foreach (var index in Enumerable.Range(0, reaches.Count).OrderBy(i => reaches[i].Area[0]))
        {
            var reach = reaches[index];
            var level = new double[reach.Xy.Count];
            for (var i = 0; i < level.Length; i++)
                level[i] = ground.Sample(reach.Xy[i].Y / spacing, reach.Xy[i].X / spacing) -
                    (.1 + .2 * ChannelSize(reach.Area[i], runoff).Depth);
            foreach (var above in incoming[index])
                if (reaches[above].Stage is { } stage) level[0] = Math.Min(level[0], stage[^1]);
            if (reach.Stage is { } own) level[0] = Math.Min(level[0], own[0]);
            for (var i = 1; i < level.Length; i++) level[i] = Math.Min(level[i], level[i - 1]);
            if (floor != null && floor.TryGetValue(index, out var least))
                for (var i = 0; i < level.Length; i++) level[i] = Math.Max(level[i], least);
            reach.Stage = level;
        }
    }

    /// <summary>
    /// Deepens the bed where streams collide and stir it up. In field measurements the depth of the pool,
    /// over the mean depth of the two incoming channels, is 1.29 + 0.037 times the angle between them in
    /// degrees (Klaassen and Vermeer, 1988, large braided rivers, so an approximation for small streams).
    /// It fades out here for a stream much smaller than the one it joins.
    /// </summary>
    /// <param name="depths">Depth along each reach; deepened in place.</param>
    public static void Scour(IReadOnlyList<Reach> reaches, IReadOnlyList<double[]> depths, double runoff)
    {
        // A river into a lake names the outflow as downstream, but the two do not touch.
        var junctions = Enumerable.Range(0, reaches.Count)
            .Where(i => reaches[i].Downstream >= 0 && reaches[i].EndLake < 0)
            .GroupBy(i => reaches[i].Downstream);
        foreach (var junction in junctions.Where(j => j.Count() > 1))
        {
            var below = reaches[junction.Key];
            var node = below.Xy[0];
            var (width, depth) = ChannelSize(below.Area[0], runoff);

            // The direction a stream is heading as it arrives, taken over its last few widths.
            Point Arriving(Reach reach)
            {
                var back = 3 * ChannelSize(reach.Area[^1], runoff).Width;
                var from = reach.Xy.Count - 1;
                while (from > 0 && Point.Distance(reach.Xy[from], node) < back) from--;
                var heading = node - reach.Xy[from];
                return heading * (1 / Math.Max(heading.Length, 1e-9));
            }

            var main = junction.MaxBy(i => reaches[i].Area[^1]);
            double extra = 0;
            foreach (var side in junction.Where(i => i != main))
            {
                Point a = Arriving(reaches[main]), b = Arriving(reaches[side]);
                var degrees = Math.Min(Math.Acos(Math.Clamp(a.X * b.X + a.Y * b.Y, -1, 1)) * 180 / Math.PI, 90);
                // A parabolic channel's mean depth is two thirds of its greatest.
                var incoming = (ChannelSize(reaches[main].Area[^1], runoff).Depth
                    + ChannelSize(reaches[side].Area[^1], runoff).Depth) / 3;
                var share = Math.Min(1, 2 * reaches[side].Area[^1] / reaches[main].Area[^1]);
                extra = Math.Max(extra, (incoming * (1.29 + .037 * degrees) - depth) * share);
            }
            if (extra <= 0) continue;

            var onward = 1;
            while (onward < below.Xy.Count - 1 && Point.Distance(below.Xy[onward], node) < 2 * width) onward++;
            var toward = below.Xy[onward] - node;
            var centre = node + toward * (width / 2 / Math.Max(toward.Length, 1e-9));
            foreach (var i in junction.Append(junction.Key))
                for (var k = 0; k < depths[i].Length; k++)
                {
                    var away = Point.Distance(reaches[i].Xy[k], centre) / width;
                    if (away < 2.5) depths[i][k] += extra * Math.Exp(-away * away);
                }
        }
    }

    /// <summary>Each river leaving the map as reach indices from headwater to outlet, largest first.</summary>
    public static List<List<int>> Stems(IReadOnlyList<Reach> reaches)
    {
        var result = new List<List<int>>();
        foreach (var outlet in Enumerable.Range(0, reaches.Count).Where(i => reaches[i].Downstream < 0)
            .OrderByDescending(i => reaches[i].Area[^1]))
        {
            var stem = new List<int> { outlet };
            while (true)
            {
                var best = -1;
                for (var i = 0; i < reaches.Count; i++)
                    if (reaches[i].Downstream == stem[0] && (best < 0 || reaches[i].Area[^1] > reaches[best].Area[^1]))
                        best = i;
                if (best < 0) break;
                stem.Insert(0, best);
            }
            result.Add(stem);
        }
        return result;
    }

    /// <summary>
    /// Cuts channels given as points into a grid whose first node is at (0, 0), with banks rising for
    /// <paramref name="bankReach"/> metres. Returns the ground and the water level, minus infinity where dry.
    /// </summary>
    public static (Grid Ground, Grid Water) CutChannels(IReadOnlyList<Point> xy, IReadOnlyList<double> stage,
        IReadOnlyList<double> width, IReadOnlyList<double> depth, Grid ground, double spacing, double bankReach = 15)
    {
        var index = new PointIndex(xy);
        var reach = width.Max() / 2 + bankReach;
        var carved = ground.Copy();
        var water = new Grid(ground.Rows, ground.Cols);
        Array.Fill(water.Data, double.NegativeInfinity);
        double minX = xy.Min(p => p.X) - reach, maxX = xy.Max(p => p.X) + reach;
        double minY = xy.Min(p => p.Y) - reach, maxY = xy.Max(p => p.Y) + reach;
        int left = Math.Max(0, (int)(minX / spacing)), right = Math.Min(ground.Cols - 1, (int)Math.Ceiling(maxX / spacing));
        int top = Math.Max(0, (int)(minY / spacing)), bottom = Math.Min(ground.Rows - 1, (int)Math.Ceiling(maxY / spacing));
        if (top > bottom || left > right) return (carved, water);
        Parallel.For(top, bottom + 1, row =>
        {
            for (var col = left; col <= right; col++)
            {
                var (nearest, distance) = index.Nearest(new(col * spacing, row * spacing), reach);
                if (nearest < 0) continue;
                double half = width[nearest] / 2, level = stage[nearest], across = Math.Min(distance, half) / half;
                var profile = distance < half
                    ? level - depth[nearest] * (1 - across * across)
                    : level + (distance - half) * BankSlope;
                carved[row, col] = Math.Min(ground[row, col], profile);
                if (distance < half) water[row, col] = level;
            }
        });
        return (carved, water);
    }

    /// <summary>Whether any paths meet anywhere other than a shared end node.</summary>
    internal static bool Intersects(IReadOnlyList<(IReadOnlyList<Point> Xy, int Start, int End)> paths)
    {
        var segments = new List<(Point From, Point Along, int Path, int Local)>();
        double longest = 0;
        for (var p = 0; p < paths.Count; p++)
            for (var i = 0; i + 1 < paths[p].Xy.Count; i++)
            {
                var along = paths[p].Xy[i + 1] - paths[p].Xy[i];
                if (along.Length < 1e-9) return true;
                longest = Math.Max(longest, along.Length);
                segments.Add((paths[p].Xy[i], along, p, i));
            }
        if (segments.Count < 2) return false;
        var buckets = new Dictionary<(long, long), List<int>>();
        for (var i = 0; i < segments.Count; i++)
        {
            var middle = segments[i].From + segments[i].Along * .5;
            var key = ((long)Math.Floor(middle.X / longest), (long)Math.Floor(middle.Y / longest));
            if (!buckets.TryGetValue(key, out var bucket)) buckets[key] = bucket = [];
            bucket.Add(i);
        }
        static double Cross(Point a, Point b) => a.X * b.Y - a.Y * b.X;
        static double Dot(Point a, Point b) => a.X * b.X + a.Y * b.Y;
        foreach (var ((x, y), bucket) in buckets)
            for (var dx = -1; dx <= 1; dx++)
                for (var dy = -1; dy <= 1; dy++)
                {
                    if (!buckets.TryGetValue((x + dx, y + dy), out var others)) continue;
                    foreach (var i in bucket)
                        foreach (var j in others)
                        {
                            if (j <= i) continue;
                            var (a, b) = (segments[i], segments[j]);
                            if (a.Path == b.Path && Math.Abs(a.Local - b.Local) <= 1) continue;
                            var denominator = Cross(a.Along, b.Along);
                            var delta = b.From - a.From;
                            Point point;
                            if (Math.Abs(denominator) < 1e-10)
                            {
                                if (Math.Abs(Cross(delta, a.Along)) > 1e-8) continue;
                                var squared = Dot(a.Along, a.Along);
                                var t = Dot(delta, a.Along) / squared;
                                var u = t + Dot(b.Along, a.Along) / squared;
                                var overlap = Math.Min(1, Math.Max(t, u)) - Math.Max(0, Math.Min(t, u));
                                if (overlap > 1e-8) return true;
                                if (overlap < -1e-8) continue;
                                point = a.From + a.Along * Math.Clamp(Math.Max(0, Math.Min(t, u)), 0, 1);
                            }
                            else
                            {
                                var t = Cross(delta, b.Along) / denominator;
                                var u = Cross(delta, a.Along) / denominator;
                                if (!(t >= -1e-8 && t <= 1 + 1e-8 && u >= -1e-8 && u <= 1 + 1e-8)) continue;
                                point = a.From + a.Along * t;
                            }
                            var first = paths[a.Path];
                            var second = paths[b.Path];
                            var joined = false;
                            foreach (var node in new[] { first.Start, first.End })
                                if ((node == second.Start || node == second.End) &&
                                    Point.Distance(point, first.Xy[node == first.Start ? 0 : first.Xy.Count - 1]) < 1e-7)
                                    joined = true;
                            if (!joined) return true;
                        }
                }
        return false;
    }
}
