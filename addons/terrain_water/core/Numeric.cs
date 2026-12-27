#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace TerrainWater;

/// <summary>A row-major raster; row is y and column is x.</summary>
public sealed class Grid
{
    public int Rows { get; }
    public int Cols { get; }
    public double[] Data { get; }

    public Grid(int rows, int cols, double[]? data = null)
    {
        data ??= new double[checked(rows * cols)];
        if (data.Length != rows * cols) throw new ArgumentException("Data does not match the shape.");
        Rows = rows;
        Cols = cols;
        Data = data;
    }

    public double this[int row, int col]
    {
        get => Data[row * Cols + col];
        set => Data[row * Cols + col] = value;
    }

    public Grid Copy() => new(Rows, Cols, (double[])Data.Clone());

    /// <summary>Linear interpolation at fractional indices, holding the edge values outside.</summary>
    public double Sample(double row, double col)
    {
        row = Math.Clamp(row, 0, Rows - 1);
        col = Math.Clamp(col, 0, Cols - 1);
        int top = Math.Min((int)row, Math.Max(Rows - 2, 0)), left = Math.Min((int)col, Math.Max(Cols - 2, 0));
        double down = row - top, across = col - left;
        var near = this[top, left] * (1 - across) + this[top, left + 1] * across;
        var far = this[top + 1, left] * (1 - across) + this[top + 1, left + 1] * across;
        return near * (1 - down) + far * down;
    }
}

public readonly record struct Point(double X, double Y)
{
    public static Point operator +(Point a, Point b) => new(a.X + b.X, a.Y + b.Y);
    public static Point operator -(Point a, Point b) => new(a.X - b.X, a.Y - b.Y);
    public static Point operator *(Point a, double s) => new(a.X * s, a.Y * s);
    public double Length => Math.Sqrt(X * X + Y * Y);
    public static double Distance(Point a, Point b) => (a - b).Length;
}

/// <summary>The few NumPy and SciPy operations the model relies on, with the same edge behavior.</summary>
internal static class Numeric
{
    public static double[] Linspace(double start, double end, int count)
    {
        var result = new double[count];
        var step = count > 1 ? (end - start) / (count - 1) : 0;
        for (var i = 0; i < count; i++) result[i] = start + step * i;
        if (count > 1) result[^1] = end;
        return result;
    }

    /// <summary>Cumulative distance along a path.</summary>
    public static double[] ArcLength(IReadOnlyList<Point> path)
    {
        var result = new double[path.Count];
        for (var i = 1; i < path.Count; i++) result[i] = result[i - 1] + Point.Distance(path[i], path[i - 1]);
        return result;
    }

    /// <summary>NumPy's interp: <paramref name="xs"/> must not decrease; ends are held.</summary>
    public static double[] Interp(IReadOnlyList<double> at, IReadOnlyList<double> xs, IReadOnlyList<double> ys)
    {
        var result = new double[at.Count];
        var n = xs.Count;
        var segment = 0;
        for (var i = 0; i < at.Count; i++)
        {
            var x = at[i];
            if (x <= xs[0]) { result[i] = x == xs[0] && n > 1 && xs[1] == xs[0] ? ys[1] : ys[0]; continue; }
            if (x >= xs[n - 1]) { result[i] = ys[n - 1]; continue; }
            if (x < xs[segment]) segment = 0;
            while (xs[segment + 1] <= x) segment++;
            var t = (x - xs[segment]) / (xs[segment + 1] - xs[segment]);
            result[i] = ys[segment] + t * (ys[segment + 1] - ys[segment]);
        }
        return result;
    }

    public static List<Point> Resample(IReadOnlyList<double> at, IReadOnlyList<double> arc, IReadOnlyList<Point> path)
    {
        var x = Interp(at, arc, path.Select(p => p.X).ToArray());
        var y = Interp(at, arc, path.Select(p => p.Y).ToArray());
        return Enumerable.Range(0, at.Count).Select(i => new Point(x[i], y[i])).ToList();
    }

    public static double[] Gradient(IReadOnlyList<double> values)
    {
        var n = values.Count;
        var result = new double[n];
        result[0] = values[1] - values[0];
        result[n - 1] = values[n - 1] - values[n - 2];
        for (var i = 1; i < n - 1; i++) result[i] = (values[i + 1] - values[i - 1]) / 2;
        return result;
    }

    private static double[] Kernel(double sigma)
    {
        var radius = (int)(4 * sigma + .5);
        var kernel = new double[2 * radius + 1];
        for (var i = -radius; i <= radius; i++) kernel[i + radius] = Math.Exp(-.5 * i * i / (sigma * sigma));
        var sum = kernel.Sum();
        for (var i = 0; i < kernel.Length; i++) kernel[i] /= sum;
        return kernel;
    }

    private static int Edge(int i, int n, bool reflect)
    {
        if (i >= 0 && i < n) return i;
        if (!reflect) return i < 0 ? 0 : n - 1;
        var period = 2 * n;
        i %= period;
        if (i < 0) i += period;
        return i < n ? i : period - 1 - i;
    }

    public static double[] Gaussian(IReadOnlyList<double> values, double sigma, bool reflect)
    {
        var kernel = Kernel(sigma);
        var radius = kernel.Length / 2;
        var result = new double[values.Count];
        for (var i = 0; i < values.Count; i++)
        {
            double sum = 0;
            for (var k = -radius; k <= radius; k++) sum += kernel[k + radius] * values[Edge(i + k, values.Count, reflect)];
            result[i] = sum;
        }
        return result;
    }

    /// <summary>Two-dimensional Gaussian blur, reflecting at the edges.</summary>
    public static Grid Gaussian(Grid grid, double sigma)
    {
        var kernel = Kernel(sigma);
        var radius = kernel.Length / 2;
        var rows = new Grid(grid.Rows, grid.Cols);
        Parallel.For(0, grid.Rows, row =>
        {
            for (var col = 0; col < grid.Cols; col++)
            {
                double sum = 0;
                for (var k = -radius; k <= radius; k++) sum += kernel[k + radius] * grid[Edge(row + k, grid.Rows, true), col];
                rows[row, col] = sum;
            }
        });
        var result = new Grid(grid.Rows, grid.Cols);
        Parallel.For(0, grid.Rows, row =>
        {
            for (var col = 0; col < grid.Cols; col++)
            {
                double sum = 0;
                for (var k = -radius; k <= radius; k++) sum += kernel[k + radius] * rows[row, Edge(col + k, grid.Cols, true)];
                result[row, col] = sum;
            }
        });
        return result;
    }

    public static double Percentile(double[] values, double percent)
    {
        var sorted = (double[])values.Clone();
        Array.Sort(sorted);
        var position = percent / 100 * (sorted.Length - 1);
        var below = (int)Math.Floor(position);
        var above = Math.Min(below + 1, sorted.Length - 1);
        return sorted[below] + (sorted[above] - sorted[below]) * (position - below);
    }

    public static double Median(double[] values) => Percentile(values, 50);

    /// <summary>Cells connected to a start cell, corners included, among those that qualify.</summary>
    public static bool[] Component(int rows, int cols, int startRow, int startCol, Func<int, bool> qualifies)
    {
        var found = new bool[rows * cols];
        var start = startRow * cols + startCol;
        if (!qualifies(start)) return found;
        var stack = new Stack<int>();
        found[start] = true;
        stack.Push(start);
        while (stack.Count > 0)
        {
            var cell = stack.Pop();
            int row = cell / cols, col = cell % cols;
            for (var dy = -1; dy <= 1; dy++)
                for (var dx = -1; dx <= 1; dx++)
                {
                    int r = row + dy, c = col + dx;
                    if (r < 0 || c < 0 || r >= rows || c >= cols) continue;
                    var next = r * cols + c;
                    if (found[next] || !qualifies(next)) continue;
                    found[next] = true;
                    stack.Push(next);
                }
        }
        return found;
    }

    /// <summary>Each cell's straight-line distance, in cells, to the nearest marked one.</summary>
    public static double[] DistanceTo(bool[] marked, int rows, int cols)
    {
        // Lower envelope of parabolas, one dimension at a time (Felzenszwalb and Huttenlocher, 2012).
        const double far = 1e20;
        var squared = marked.Select(m => m ? 0 : far).ToArray();
        void Sweep(int start, int step, int length, double[] line, int[] site, double[] edge)
        {
            for (var i = 0; i < length; i++) line[i] = squared[start + i * step];
            var last = 0;
            site[0] = 0;
            edge[0] = double.NegativeInfinity;
            edge[1] = double.PositiveInfinity;
            for (var q = 1; q < length; q++)
            {
                double Cross(int v) => (line[q] + (double)q * q - (line[v] + (double)v * v)) / (2.0 * (q - v));
                var at = Cross(site[last]);
                while (at <= edge[last]) at = Cross(site[--last]);
                site[++last] = q;
                edge[last] = at;
                edge[last + 1] = double.PositiveInfinity;
            }
            for (int q = 0, k = 0; q < length; q++)
            {
                while (edge[k + 1] < q) k++;
                double gap = q - site[k];
                squared[start + q * step] = gap * gap + line[site[k]];
            }
        }
        var longest = Math.Max(rows, cols);
        double[] line = new double[longest], edge = new double[longest + 1];
        var site = new int[longest];
        for (var col = 0; col < cols; col++) Sweep(col, cols, rows, line, site, edge);
        for (var row = 0; row < rows; row++) Sweep(row * cols, 1, cols, line, site, edge);
        return squared.Select(Math.Sqrt).ToArray();
    }

    /// <summary>Cells within a number of edge steps of a marked cell.</summary>
    public static bool[] Dilate(bool[] marked, int rows, int cols, int steps)
    {
        var result = (bool[])marked.Clone();
        var front = new List<int>();
        for (var i = 0; i < marked.Length; i++) if (marked[i]) front.Add(i);
        for (var step = 0; step < steps && front.Count > 0; step++)
        {
            var next = new List<int>();
            foreach (var cell in front)
            {
                int row = cell / cols, col = cell % cols;
                void Add(int r, int c)
                {
                    if (r < 0 || c < 0 || r >= rows || c >= cols || result[r * cols + c]) return;
                    result[r * cols + c] = true;
                    next.Add(r * cols + c);
                }
                Add(row - 1, col);
                Add(row + 1, col);
                Add(row, col - 1);
                Add(row, col + 1);
            }
            front = next;
        }
        return result;
    }
}

/// <summary>Nearest-neighbor search over fixed points, by buckets.</summary>
internal sealed class PointIndex
{
    private readonly IReadOnlyList<Point> _points;
    private readonly double _cell, _minX, _minY;
    private readonly int _cols, _rows;
    private readonly int[] _first, _items;

    public PointIndex(IReadOnlyList<Point> points, double cell = 8)
    {
        _points = points;
        _cell = cell;
        _minX = points.Min(p => p.X);
        _minY = points.Min(p => p.Y);
        _cols = (int)((points.Max(p => p.X) - _minX) / cell) + 1;
        _rows = (int)((points.Max(p => p.Y) - _minY) / cell) + 1;
        _first = new int[_cols * _rows + 1];
        _items = new int[points.Count];
        var bucket = points.Select(p => (int)((p.Y - _minY) / cell) * _cols + (int)((p.X - _minX) / cell)).ToArray();
        foreach (var b in bucket) _first[b + 1]++;
        for (var i = 1; i < _first.Length; i++) _first[i] += _first[i - 1];
        var next = (int[])_first.Clone();
        for (var i = 0; i < points.Count; i++) _items[next[bucket[i]]++] = i;
    }

    /// <summary>The closest point within <paramref name="limit"/>, or -1 and infinity.</summary>
    public (int Index, double Distance) Nearest(Point at, double limit = double.PositiveInfinity)
    {
        int cx = (int)Math.Floor((at.X - _minX) / _cell), cy = (int)Math.Floor((at.Y - _minY) / _cell);
        var best = -1;
        var bestSquared = double.IsPositiveInfinity(limit) ? double.PositiveInfinity : limit * limit;
        var farthest = Math.Max(Math.Max(Math.Abs(cx), Math.Abs(cx - (_cols - 1))),
            Math.Max(Math.Abs(cy), Math.Abs(cy - (_rows - 1))));
        for (var ring = 0; ring <= farthest; ring++)
        {
            var reach = (ring - 1) * _cell;
            if (reach > 0 && reach * reach >= bestSquared) break;
            for (var y = Math.Max(cy - ring, 0); y <= Math.Min(cy + ring, _rows - 1); y++)
            {
                var whole = Math.Abs(y - cy) == ring;
                for (var x = cx - ring; x <= cx + ring; x += whole || ring == 0 ? 1 : 2 * ring)
                {
                    if (x < 0 || x >= _cols) continue;
                    var b = y * _cols + x;
                    for (var k = _first[b]; k < _first[b + 1]; k++)
                    {
                        var p = _points[_items[k]];
                        var squared = (p.X - at.X) * (p.X - at.X) + (p.Y - at.Y) * (p.Y - at.Y);
                        if (squared < bestSquared) (best, bestSquared) = (_items[k], squared);
                    }
                }
            }
        }
        return (best, best < 0 ? double.PositiveInfinity : Math.Sqrt(bestSquared));
    }
}
