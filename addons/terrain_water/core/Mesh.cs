#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using TerrainWater.Delaunay;

namespace TerrainWater;

/// <summary>An irregular mesh and the Voronoi cell of each node.</summary>
public sealed class Mesh
{
    public required Point[] Points { get; init; }
    public required bool[] Outlet { get; init; }
    /// <summary>Neighbors of node i are entries <c>Start[i]</c> to <c>Start[i + 1]</c>.</summary>
    public required int[] Start { get; init; }
    public required int[] Neighbor { get; init; }
    public required double[] Distance { get; init; }
    /// <summary>Cell face length over node distance, for each neighbor entry.</summary>
    public required double[] FaceOverDistance { get; init; }
    public required double[] CellArea { get; init; }

    public int Count => Points.Length;

    public static int Side(Causes causes) => (int)Math.Round(causes.DomainSizeM / causes.SpacingM) + 1;

    public static Point[] JitteredPoints(IRandomStream random, Causes causes)
    {
        var side = Side(causes);
        var jitter = random.Uniform(side * side * 2, -.3, .3);
        var points = new Point[side * side];
        for (var i = 0; i < points.Length; i++)
            points[i] = new(i % side * causes.SpacingM + jitter[2 * i] * causes.SpacingM,
                i / side * causes.SpacingM + jitter[2 * i + 1] * causes.SpacingM);
        return points;
    }

    public static Mesh Build(Point[] points, Causes causes)
    {
        var side = Side(causes);
        var spacing = causes.SpacingM;
        // Mirroring across each edge bounds every cell exactly at a no-flux outline.
        double low = -spacing / 2, high = (side - 1) * spacing + spacing / 2;
        var everything = new List<Point>(points);
        foreach (var alongY in new[] { false, true })
        {
            var mirrored = new List<Point>();
            foreach (var p in everything)
            {
                var v = alongY ? p.Y : p.X;
                if (v < low + 3 * spacing)
                    mirrored.Add(alongY ? p with { Y = 2 * low - v } : p with { X = 2 * low - v });
            }
            foreach (var p in everything)
            {
                var v = alongY ? p.Y : p.X;
                if (v > high - 3 * spacing)
                    mirrored.Add(alongY ? p with { Y = 2 * high - v } : p with { X = 2 * high - v });
            }
            everything.AddRange(mirrored);
        }

        var delaunay = new Delaunator(everything.Select(p => (IPoint)new Delaunay.Point(p.X, p.Y)).ToArray());
        var triangles = delaunay.Triangles;
        var halfedges = delaunay.Halfedges;
        var centres = new Point[triangles.Length / 3];
        for (var t = 0; t < centres.Length; t++)
            centres[t] = Circumcentre(everything[triangles[3 * t]], everything[triangles[3 * t + 1]],
                everything[triangles[3 * t + 2]]);

        var count = points.Length;
        var area = new double[count];
        var edges = new List<(int A, int B, double Length, double Face)>(count * 3);
        for (var e = 0; e < halfedges.Length; e++)
        {
            var other = halfedges[e];
            if (other < e) continue; // hull edges (-1) lie among the mirrored points
            int a = triangles[e], b = triangles[e % 3 == 2 ? e - 2 : e + 1];
            if (a >= count && b >= count) continue;
            var face = Point.Distance(centres[e / 3], centres[other / 3]);
            var length = Point.Distance(everything[a], everything[b]);
            if (a < count) area[a] += face * length / 4;
            if (b < count) area[b] += face * length / 4;
            if (a < count && b < count && face > 1e-6) edges.Add((a, b, length, face));
        }

        var start = new int[count + 1];
        foreach (var (a, b, _, _) in edges)
        {
            start[a + 1]++;
            start[b + 1]++;
        }
        for (var i = 1; i <= count; i++) start[i] += start[i - 1];
        var next = (int[])start.Clone();
        var neighbor = new int[start[count]];
        var distance = new double[neighbor.Length];
        var conductance = new double[neighbor.Length];
        foreach (var (a, b, length, face) in edges)
        {
            (neighbor[next[a]], distance[next[a]], conductance[next[a]]) = (b, length, face / length);
            next[a]++;
            (neighbor[next[b]], distance[next[b]], conductance[next[b]]) = (a, length, face / length);
            next[b]++;
        }
        var outlet = new bool[count];
        for (var i = 0; i < side; i++) outlet[i] = true; // the first row, along y = 0
        return new Mesh
        {
            Points = points, Outlet = outlet, Start = start, Neighbor = neighbor,
            Distance = distance, FaceOverDistance = conductance, CellArea = area,
        };
    }

    private static Point Circumcentre(Point a, Point b, Point c)
    {
        double dx = b.X - a.X, dy = b.Y - a.Y, ex = c.X - a.X, ey = c.Y - a.Y;
        var bl = dx * dx + dy * dy;
        var cl = ex * ex + ey * ey;
        var d = .5 / (dx * ey - dy * ex);
        return new(a.X + (ey * bl - dy * cl) * d, a.Y + (dx * cl - ex * bl) * d);
    }
}
