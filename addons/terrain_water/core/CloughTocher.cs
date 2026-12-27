#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using TerrainWater.Delaunay;

namespace TerrainWater;

/// <summary>
/// Smooth interpolation of scattered heights: the Clough-Tocher scheme with estimated gradients, as in
/// SciPy's <c>CloughTocher2DInterpolator</c> (BSD licensed; see NOTICE.md), on which this is modelled.
/// </summary>
public sealed class CloughTocher
{
    private readonly Point[] _points;
    private readonly double[] _values;
    private readonly int[] _triangles;
    private readonly int[] _adjacent; // triangle opposite each corner, or -1
    private readonly double[] _gx, _gy;

    public CloughTocher(IReadOnlyList<Point> points, IReadOnlyList<double> values)
    {
        _points = points.ToArray();
        _values = values.ToArray();
        var delaunay = new Delaunator(_points.Select(p => (IPoint)new Delaunay.Point(p.X, p.Y)).ToArray());
        _triangles = delaunay.Triangles;
        _adjacent = new int[_triangles.Length];
        for (var t = 0; t < _triangles.Length / 3; t++)
            for (var corner = 0; corner < 3; corner++)
            {
                // The half-edge opposite a corner starts at the following corner.
                var other = delaunay.Halfedges[3 * t + (corner + 1) % 3];
                _adjacent[3 * t + corner] = other < 0 ? -1 : other / 3;
            }
        (_gx, _gy) = Gradients(delaunay.Halfedges);
    }

    private (double[], double[]) Gradients(int[] halfedges)
    {
        var count = _points.Length;
        var neighbors = new List<int>[count];
        for (var i = 0; i < count; i++) neighbors[i] = new(6);
        for (var e = 0; e < _triangles.Length; e++)
        {
            if (halfedges[e] > e) continue;
            int a = _triangles[e], b = _triangles[e % 3 == 2 ? e - 2 : e + 1];
            neighbors[a].Add(b);
            neighbors[b].Add(a);
        }
        double[] gx = new double[count], gy = new double[count];
        for (var iteration = 0; iteration < 400; iteration++)
        {
            double error = 0;
            for (var i = 0; i < count; i++)
            {
                double q0 = 0, q1 = 0, q3 = 0, s0 = 0, s1 = 0;
                foreach (var j in neighbors[i])
                {
                    double ex = _points[j].X - _points[i].X, ey = _points[j].Y - _points[i].Y;
                    var length = Math.Sqrt(ex * ex + ey * ey);
                    var cube = length * length * length;
                    var slope = -ex * gx[j] - ey * gy[j];
                    q0 += 4 * ex * ex / cube;
                    q1 += 4 * ex * ey / cube;
                    q3 += 4 * ey * ey / cube;
                    var rhs = 6 * (_values[i] - _values[j]) - 2 * slope;
                    s0 += rhs * ex / cube;
                    s1 += rhs * ey / cube;
                }
                if (neighbors[i].Count == 0) continue;
                var det = q0 * q3 - q1 * q1;
                var r0 = (q3 * s0 - q1 * s1) / det;
                var r1 = (-q1 * s0 + q0 * s1) / det;
                var change = Math.Max(Math.Abs(gx[i] + r0), Math.Abs(gy[i] + r1));
                (gx[i], gy[i]) = (-r0, -r1);
                change /= Math.Max(1, Math.Max(Math.Abs(r0), Math.Abs(r1)));
                error = Math.Max(error, change);
            }
            if (error < 1e-6) break;
        }
        return (gx, gy);
    }

    /// <summary>Heights at every node of a grid whose first node is at <paramref name="origin"/>.</summary>
    public Grid Sample(Point origin, double spacing, int rows, int cols)
    {
        var result = new Grid(rows, cols);
        Array.Fill(result.Data, double.NaN);
        // Visit each triangle's own nodes, rather than searching for a triangle per node.
        Parallel.For(0, _triangles.Length / 3, t =>
        {
            Point a = _points[_triangles[3 * t]], b = _points[_triangles[3 * t + 1]], c = _points[_triangles[3 * t + 2]];
            var left = Math.Max(0, (int)Math.Ceiling((Math.Min(a.X, Math.Min(b.X, c.X)) - origin.X) / spacing - 1e-9));
            var right = Math.Min(cols - 1, (int)Math.Floor((Math.Max(a.X, Math.Max(b.X, c.X)) - origin.X) / spacing + 1e-9));
            var top = Math.Max(0, (int)Math.Ceiling((Math.Min(a.Y, Math.Min(b.Y, c.Y)) - origin.Y) / spacing - 1e-9));
            var bottom = Math.Min(rows - 1, (int)Math.Floor((Math.Max(a.Y, Math.Max(b.Y, c.Y)) - origin.Y) / spacing + 1e-9));
            if (left > right || top > bottom) return;
            var patch = new Patch(this, t);
            for (var row = top; row <= bottom; row++)
                for (var col = left; col <= right; col++)
                {
                    var (b0, b1, b2) = Barycentric(a, b, c, new(origin.X + col * spacing, origin.Y + row * spacing));
                    if (b0 >= -1e-10 && b1 >= -1e-10 && b2 >= -1e-10) result[row, col] = patch.At(b0, b1, b2);
                }
        });
        return result;
    }

    private static (double, double, double) Barycentric(Point a, Point b, Point c, Point p)
    {
        var det = (b.Y - c.Y) * (a.X - c.X) + (c.X - b.X) * (a.Y - c.Y);
        var u = ((b.Y - c.Y) * (p.X - c.X) + (c.X - b.X) * (p.Y - c.Y)) / det;
        var v = ((c.Y - a.Y) * (p.X - c.X) + (a.X - c.X) * (p.Y - c.Y)) / det;
        return (u, v, 1 - u - v);
    }

    private readonly struct Patch
    {
        private readonly double _c3000, _c2100, _c2010, _c2001, _c1200, _c1101, _c1020, _c1011, _c1002,
            _c0300, _c0210, _c0201, _c0120, _c0111, _c0102, _c0030, _c0021, _c0012, _c0003;

        public Patch(CloughTocher surface, int t)
        {
            int i1 = surface._triangles[3 * t], i2 = surface._triangles[3 * t + 1], i3 = surface._triangles[3 * t + 2];
            Point p1 = surface._points[i1], p2 = surface._points[i2], p3 = surface._points[i3];
            var e12 = p2 - p1;
            var e23 = p3 - p2;
            var e31 = p1 - p3;
            double[] gx = surface._gx, gy = surface._gy;
            double f1 = surface._values[i1], f2 = surface._values[i2], f3 = surface._values[i3];
            var df12 = gx[i1] * e12.X + gy[i1] * e12.Y;
            var df21 = -(gx[i2] * e12.X + gy[i2] * e12.Y);
            var df23 = gx[i2] * e23.X + gy[i2] * e23.Y;
            var df32 = -(gx[i3] * e23.X + gy[i3] * e23.Y);
            var df31 = gx[i3] * e31.X + gy[i3] * e31.Y;
            var df13 = -(gx[i1] * e31.X + gy[i1] * e31.Y);
            _c3000 = f1;
            _c2100 = (df12 + 3 * _c3000) / 3;
            _c2010 = (df13 + 3 * _c3000) / 3;
            _c0300 = f2;
            _c1200 = (df21 + 3 * _c0300) / 3;
            _c0210 = (df23 + 3 * _c0300) / 3;
            _c0030 = f3;
            _c1020 = (df31 + 3 * _c0030) / 3;
            _c0120 = (df32 + 3 * _c0030) / 3;
            _c2001 = (_c2100 + _c2010 + _c3000) / 3;
            _c0201 = (_c1200 + _c0300 + _c0210) / 3;
            _c0021 = (_c1020 + _c0120 + _c0030) / 3;

            Span<double> g = stackalloc double[3];
            for (var k = 0; k < 3; k++)
            {
                var next = surface._adjacent[3 * t + k];
                if (next < 0)
                {
                    g[k] = -.5;
                    continue;
                }
                var centroid = (surface._points[surface._triangles[3 * next]] + surface._points[surface._triangles[3 * next + 1]] +
                    surface._points[surface._triangles[3 * next + 2]]) * (1.0 / 3);
                var (c0, c1, c2) = Barycentric(p1, p2, p3, centroid);
                g[k] = k switch
                {
                    0 => (2 * c2 + c1 - 1) / (2 - 3 * c2 - 3 * c1),
                    1 => (2 * c0 + c2 - 1) / (2 - 3 * c0 - 3 * c2),
                    _ => (2 * c1 + c0 - 1) / (2 - 3 * c1 - 3 * c0),
                };
            }
            _c0111 = (g[0] * (-_c0300 + 3 * _c0210 - 3 * _c0120 + _c0030) + (-_c0300 + 2 * _c0210 - _c0120 + _c0021 + _c0201)) / 2;
            _c1011 = (g[1] * (-_c0030 + 3 * _c1020 - 3 * _c2010 + _c3000) + (-_c0030 + 2 * _c1020 - _c2010 + _c2001 + _c0021)) / 2;
            _c1101 = (g[2] * (-_c3000 + 3 * _c2100 - 3 * _c1200 + _c0300) + (-_c3000 + 2 * _c2100 - _c1200 + _c0201 + _c2001)) / 2;
            _c1002 = (_c1101 + _c1011 + _c2001) / 3;
            _c0102 = (_c1101 + _c0111 + _c0201) / 3;
            _c0012 = (_c1011 + _c0111 + _c0021) / 3;
            _c0003 = (_c1002 + _c0102 + _c0012) / 3;
        }

        public double At(double a, double b, double c)
        {
            var least = Math.Min(a, Math.Min(b, c));
            double b1 = a - least, b2 = b - least, b3 = c - least, b4 = 3 * least;
            return b1 * b1 * b1 * _c3000 + 3 * b1 * b1 * b2 * _c2100 + 3 * b1 * b1 * b3 * _c2010 +
                3 * b1 * b1 * b4 * _c2001 + 3 * b1 * b2 * b2 * _c1200 + 6 * b1 * b2 * b4 * _c1101 +
                3 * b1 * b3 * b3 * _c1020 + 6 * b1 * b3 * b4 * _c1011 + 3 * b1 * b4 * b4 * _c1002 +
                b2 * b2 * b2 * _c0300 + 3 * b2 * b2 * b3 * _c0210 + 3 * b2 * b2 * b4 * _c0201 +
                3 * b2 * b3 * b3 * _c0120 + 6 * b2 * b3 * b4 * _c0111 + 3 * b2 * b4 * b4 * _c0102 +
                b3 * b3 * b3 * _c0030 + 3 * b3 * b3 * b4 * _c0021 + 3 * b3 * b4 * b4 * _c0012 +
                b4 * b4 * b4 * _c0003;
        }
    }
}
