// Landform measurements applied identically to real terrain and generated maps.
// Grids are square, row 0 is at y=0, and lake cells are set to the water surface.

namespace TerrainWater.Score;

internal static class Metrics
{
    public const double SpacingM = 8;
    private const double ChannelAreaM2 = 50_000;
    private const int ArmSteps = 10; // about 80-110 m along a D8 path

    private static readonly (int Dy, int Dx)[] Neighbors =
        [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)];

    /// <summary>Priority-flood from the outlets, leaving a minimal gradient toward them.</summary>
    private static double[] Fill(Grid z, bool[] outlet)
    {
        var filled = (double[])z.Data.Clone();
        var seen = (bool[])outlet.Clone();
        var queue = new PriorityQueue<int, (double, int)>();
        for (var node = 0; node < filled.Length; node++)
            if (outlet[node]) queue.Enqueue(node, (filled[node], node));
        while (queue.TryDequeue(out var node, out var priority))
            foreach (var (dy, dx) in Neighbors)
            {
                int row = node / z.Cols + dy, col = node % z.Cols + dx;
                if (row < 0 || col < 0 || row >= z.Rows || col >= z.Cols) continue;
                var other = row * z.Cols + col;
                if (seen[other]) continue;
                seen[other] = true;
                // A nanometre keeps every computed slope above zero, even at elevation 0.
                filled[other] = Math.Max(filled[other], priority.Item1 + 1e-9);
                queue.Enqueue(other, (filled[other], other));
            }
        return filled;
    }

    /// <summary>D8 receivers, contributing area and whether each catchment lies inside the map.</summary>
    public static (double[] Filled, int[] Receiver, double[] Area, bool[] Complete) Drainage(
        Grid z, double spacing = SpacingM)
    {
        var edge = new bool[z.Data.Length];
        for (var i = 0; i < edge.Length; i++)
            edge[i] = i / z.Cols == 0 || i / z.Cols == z.Rows - 1 || i % z.Cols == 0 || i % z.Cols == z.Cols - 1;
        var filled = Fill(z, edge);
        var receiver = Enumerable.Range(0, filled.Length).ToArray();
        for (var row = 1; row < z.Rows - 1; row++)
            for (var col = 1; col < z.Cols - 1; col++)
            {
                var node = row * z.Cols + col;
                double best = 0;
                foreach (var (dy, dx) in Neighbors)
                {
                    var other = node + dy * z.Cols + dx;
                    var slope = (filled[node] - filled[other]) / (spacing * Math.Sqrt(dy * dy + dx * dx));
                    if (slope > best) (best, receiver[node]) = (slope, other);
                }
            }
        var order = Enumerable.Range(0, filled.Length).ToArray();
        Array.Sort(order, (a, b) => filled[a] != filled[b] ? filled[b].CompareTo(filled[a]) : b.CompareTo(a));
        var cells = new int[filled.Length];
        Array.Fill(cells, 1);
        var openEnded = (bool[])edge.Clone();
        foreach (var node in order)
        {
            var target = receiver[node];
            if (target == node) continue;
            cells[target] += cells[node];
            openEnded[target] |= openEnded[node];
        }
        return (filled, receiver, cells.Select(c => c * spacing * spacing).ToArray(),
            openEnded.Select(open => !open).ToArray());
    }

    /// <summary>Relief, slopes, valley incision, long-profile concavity and branching shape.</summary>
    public static OrderedDictionary<string, double?> Terrain(Grid z, bool[] lake, double spacing = SpacingM)
    {
        int rows = z.Rows, cols = z.Cols;
        var land = Enumerable.Range(0, z.Data.Length).Where(i => !lake[i]).ToArray();
        var slopes = land.Select(i =>
        {
            int row = i / cols, col = i % cols;
            int up = Math.Min(row + 1, rows - 1), down = Math.Max(row - 1, 0);
            int east = Math.Min(col + 1, cols - 1), west = Math.Max(col - 1, 0);
            var dy = (z[up, col] - z[down, col]) / ((up - down) * spacing);
            var dx = (z[row, east] - z[row, west]) / ((east - west) * spacing);
            return Math.Atan(double.Hypot(dy, dx)) * (180 / Math.PI);
        }).ToArray();
        var heights = land.Select(i => z.Data[i]).ToArray();
        var (filled, receiver, area, complete) = Drainage(z, spacing);
        var channel = new bool[z.Data.Length];
        foreach (var i in land) channel[i] = area[i] >= ChannelAreaM2 && receiver[i] != i;
        var result = new OrderedDictionary<string, double?>
        {
            ["relief_m"] = Numeric.Percentile(heights, 95) - Numeric.Percentile(heights, 5),
            ["median_slope_deg"] = Numeric.Median(slopes),
            ["steep_slope_deg"] = Numeric.Percentile(slopes, 90),
            // Running water integrates drainage; unshaped surfaces keep many closed hollows.
            ["undrained_share"] = land.Count(i => filled[i] - z.Data[i] > .5) / (double)land.Length,
            ["valley_depth_m"] = null,
            ["profile_concavity"] = null,
            ["junction_angle_deg"] = null,
            ["channel_direction_spread"] = null,
        };
        var channels = Enumerable.Range(0, z.Data.Length).Where(i => channel[i]).ToArray();
        if (channels.Length == 0) return result;

        var surroundings = BoxMean(z, (int)Math.Round(200 / spacing));
        result["valley_depth_m"] = Numeric.Median(channels.Select(i => surroundings.Data[i] - z.Data[i]).ToArray());

        Point At(int i) => new(i % cols * spacing, i / cols * spacing);

        // Largest channel donor of each node, for walking upstream.
        var donors = new Dictionary<int, List<int>>();
        foreach (var node in channels.OrderByDescending(i => area[i]).ThenByDescending(i => i))
        {
            if (!donors.TryGetValue(receiver[node], out var arms)) donors[receiver[node]] = arms = [];
            arms.Add(node);
        }
        var angles = new List<double>();
        foreach (var (junction, arms) in donors)
        {
            if (arms.Count < 2 || !channel[junction]) continue;
            var vectors = arms.Take(2).Select(arm =>
            {
                var node = arm;
                for (var step = 0; step < ArmSteps - 1 && donors.TryGetValue(node, out var next); step++)
                    node = next[0];
                return At(node) - At(junction);
            }).ToArray();
            Point a = vectors[0], b = vectors[1];
            if (Math.Min(a.Length, b.Length) < 5 * spacing) continue;
            var cosine = (a.X * b.X + a.Y * b.Y) / (a.Length * b.Length);
            angles.Add(Math.Acos(Math.Clamp(cosine, -1, 1)) * (180 / Math.PI));
        }
        if (angles.Count >= 5) result["junction_angle_deg"] = Numeric.Median([.. angles]);

        var headings = new int[18];
        var moved = 0;
        var drops = new List<(double Catchment, double Drop)>();
        foreach (var start in channels)
        {
            var end = start;
            double path = 0;
            for (var step = 0; step < ArmSteps; step++)
            {
                path += Point.Distance(At(receiver[end]), At(end));
                end = receiver[end];
            }
            if (path < (ArmSteps - 1) * spacing) continue;
            var direction = At(end) - At(start);
            var heading = Math.Atan2(direction.Y, direction.X) % Math.PI;
            if (heading < 0) heading += Math.PI;
            const double width = Math.PI / 18;
            var bin = Math.Min((int)(heading * (18 / Math.PI)), 17);
            if (heading < bin * width) bin--;
            else if (bin < 17 && heading >= (bin + 1) * width) bin++;
            headings[bin]++;
            moved++;
            if (complete[start]) drops.Add((area[start], (filled[start] - filled[end]) / path));
        }
        result["channel_direction_spread"] = -headings.Where(n => n > 0)
            .Sum(n => (double)n / moved * Math.Log((double)n / moved)) / Math.Log(18);
        result["profile_concavity"] = Concavity(drops);
        return result;
    }

    /// <summary>The exponent with which channel slope falls as the catchment grows.</summary>
    private static double? Concavity(List<(double Catchment, double Drop)> drops)
    {
        if (drops.Count < 100) return null;
        var first = Math.Log10(ChannelAreaM2);
        var last = Math.Log10(drops.Max(d => d.Catchment) * 1.001);
        var edges = Enumerable.Range(0, 9).Select(i => Math.Pow(10, first + i * (last - first) / 8)).ToArray();
        (edges[0], edges[8]) = (ChannelAreaM2, drops.Max(d => d.Catchment) * 1.001);
        var points = new List<(double X, double Y)>();
        for (var i = 0; i < 8; i++)
        {
            var inside = drops.Where(d => d.Catchment >= edges[i] && d.Catchment < edges[i + 1]).ToArray();
            if (inside.Length < 20) continue;
            var drop = Numeric.Median(inside.Select(d => d.Drop).ToArray());
            if (drop > 1e-5)
                points.Add((Math.Log(Numeric.Median(inside.Select(d => d.Catchment).ToArray())), Math.Log(drop)));
        }
        if (points.Count < 4) return null;
        double x = points.Average(p => p.X), y = points.Average(p => p.Y);
        return -points.Sum(p => (p.X - x) * (p.Y - y)) / points.Sum(p => (p.X - x) * (p.X - x));
    }

    /// <summary>The mean of the square of cells around each cell, mirrored at the edges.</summary>
    private static Grid BoxMean(Grid z, int radius)
    {
        static int Mirror(int i, int n)
        {
            i %= 2 * n;
            if (i < 0) i += 2 * n;
            return i < n ? i : 2 * n - 1 - i;
        }

        Grid Pass(Grid source, int dy, int dx)
        {
            var result = new Grid(source.Rows, source.Cols);
            Parallel.For(0, source.Rows, row =>
            {
                for (var col = 0; col < source.Cols; col++)
                {
                    double sum = 0;
                    for (var k = -radius; k <= radius; k++)
                        sum += source[Mirror(row + k * dy, source.Rows), Mirror(col + k * dx, source.Cols)];
                    result[row, col] = sum / (2 * radius + 1);
                }
            });
            return result;
        }

        return Pass(Pass(z, 1, 0), 0, 1);
    }

    /// <summary>Size and shoreline irregularity of the largest lake (a circle scores about 1).</summary>
    public static OrderedDictionary<string, double?> Lake(bool[] lake, int rows, int cols, double spacing = SpacingM)
    {
        var seen = new bool[lake.Length];
        bool[]? largest = null;
        var size = 0;
        for (var i = 0; i < lake.Length; i++)
        {
            if (!lake[i] || seen[i]) continue;
            var body = Numeric.Component(rows, cols, i / cols, i % cols, cell => lake[cell]);
            var count = 0;
            for (var cell = 0; cell < body.Length; cell++)
                if (body[cell]) (seen[cell], count) = (true, count + 1);
            if (count > size) (largest, size) = (body, count);
        }
        if (largest is null)
            return new() { ["lake_area_km2"] = null, ["shoreline_development"] = null };
        var area = size * spacing * spacing;
        return new()
        {
            ["lake_area_km2"] = area / 1e6,
            ["shoreline_development"] = LongestOutline(largest, rows, cols) * spacing / (2 * Math.Sqrt(Math.PI * area)),
        };
    }

    /// <summary>
    /// Marching squares: the length, in cells, of the longest closed outline halfway between wet and dry.
    /// Where two wet cells meet only at a corner, the outline keeps them apart.
    /// </summary>
    private static double LongestOutline(bool[] wet, int rows, int cols)
    {
        bool Wet(int row, int col) => row >= 0 && col >= 0 && row < rows && col < cols && wet[row * cols + col];

        // Points are the midpoints between neighbouring cells, in half-cell units.
        var links = new Dictionary<(int, int), List<(int, int)>>();
        void Join((int, int) a, (int, int) b)
        {
            foreach (var (from, to) in new[] { (a, b), (b, a) })
            {
                if (!links.TryGetValue(from, out var list)) links[from] = list = [];
                list.Add(to);
            }
        }

        for (var row = -1; row < rows; row++)
            for (var col = -1; col < cols; col++)
            {
                bool a = Wet(row, col), b = Wet(row, col + 1), c = Wet(row + 1, col), d = Wet(row + 1, col + 1);
                (int, int) top = (2 * row, 2 * col + 1), bottom = (2 * row + 2, 2 * col + 1);
                (int, int) left = (2 * row + 1, 2 * col), right = (2 * row + 1, 2 * col + 2);
                if (a && d && !b && !c) { Join(top, left); Join(bottom, right); continue; }
                if (b && c && !a && !d) { Join(top, right); Join(bottom, left); continue; }
                var crossings = new List<(int, int)>(2);
                if (a != b) crossings.Add(top);
                if (c != d) crossings.Add(bottom);
                if (a != c) crossings.Add(left);
                if (b != d) crossings.Add(right);
                if (crossings.Count == 2) Join(crossings[0], crossings[1]);
            }

        var visited = new HashSet<(int, int)>();
        double longest = 0;
        foreach (var start in links.Keys)
        {
            if (visited.Contains(start)) continue;
            double length = 0;
            var (previous, current) = (start, links[start][0]);
            visited.Add(start);
            while (true)
            {
                length += double.Hypot(current.Item1 - previous.Item1, current.Item2 - previous.Item2) / 2;
                if (current == start) break;
                visited.Add(current);
                (previous, current) = (current, links[current][0] == previous ? links[current][1] : links[current][0]);
            }
            longest = Math.Max(longest, length);
        }
        return longest;
    }

    /// <summary>Points at even steps along a path, smoothed.</summary>
    private static Point[] Resample(IReadOnlyList<Point> path, double step, double smooth)
    {
        var arc = Numeric.ArcLength(path);
        var at = Enumerable.Range(0, (int)Math.Ceiling(arc[^1] / step)).Select(i => i * step).ToArray();
        var points = Numeric.Resample(at, arc, path);
        if (points.Count < 3) return [.. points];
        var x = Numeric.Gaussian(points.Select(p => p.X).ToArray(), smooth / step, reflect: false);
        var y = Numeric.Gaussian(points.Select(p => p.Y).ToArray(), smooth / step, reflect: false);
        return x.Zip(y, (a, b) => new Point(a, b)).ToArray();
    }

    /// <summary>Median path length over straight distance, in windows along the main river.</summary>
    public static double? Sinuosity(IEnumerable<IReadOnlyList<Point>> lines, double window = 1000)
    {
        var ratios = new List<double>();
        var span = (int)Math.Round(window / 10);
        foreach (var line in lines)
        {
            var points = Resample(line, 10, 20);
            for (var first = 0; first < points.Length - span; first += 10)
                ratios.Add(window / Math.Max(Point.Distance(points[first + span], points[first]), 1));
        }
        return ratios.Count > 0 ? Math.Max(1, Numeric.Median([.. ratios])) : null;
    }

    /// <summary>Median straight distance spanning one full bend pair, between inflections.</summary>
    public static double? MeanderWavelength(IReadOnlyList<Point> line, double width)
    {
        var points = Resample(line, width / 4, width);
        if (points.Length < 8) return null;
        var x = Numeric.Gradient(points.Select(p => p.X).ToArray());
        var y = Numeric.Gradient(points.Select(p => p.Y).ToArray());
        var xx = Numeric.Gradient(x);
        var yy = Numeric.Gradient(y);
        var bends = x.Select((_, i) => double.IsNegative(x[i] * yy[i] - y[i] * xx[i])).ToArray();
        var inflections = Enumerable.Range(0, bends.Length - 1).Where(i => bends[i] != bends[i + 1]).ToArray();
        if (inflections.Length < 3) return null;
        return Numeric.Median(Enumerable.Range(2, inflections.Length - 2)
            .Select(i => Point.Distance(points[inflections[i]], points[inflections[i - 2]])).ToArray());
    }
}
