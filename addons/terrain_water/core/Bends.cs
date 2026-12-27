#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace TerrainWater;

/// <summary>
/// River bends grown by curvature-driven bank erosion (Howard and Knutson, 1984), slowed where banks stand
/// high. The curvature, migration, cutoff and resampling steps follow meanderpy (Apache-2.0; see NOTICE.md).
/// </summary>
public static class Bends
{
    private const double Gravity = 9.81;
    private const double Step = .15; // largest bank retreat per step, in point spacings
    /// <summary>Natural bends rarely turn tighter than this (Hickin and Nanson, 1975).</summary>
    public const double MinimumRadiusWidths = 1.5;
    public const double MinimumBankGapM = 2; // land kept between separate channels

    /// <summary>Lets each reach meander between its fixed ends; returns the number of cutoffs.</summary>
    public static int Add(IReadOnlyList<Reach> reaches, Grid ground, bool[] lake, double spacing, double runoff,
        double retreatWidths, double roughness, IRandomStream random, CancellationToken cancel = default)
    {
        var total = 0;
        for (var index = 0; index < reaches.Count; index++)
        {
            cancel.ThrowIfCancellationRequested();
            var reach = reaches[index];
            var median = Numeric.Median(reach.Area);
            var (width, depth) = Rivers.ChannelSize(median, runoff);
            var others = reaches.Where((_, i) => i != index).Select(other => (
                Path: ((IReadOnlyList<Point>)other.Xy, other.Start, other.End),
                Width: Rivers.ChannelSize(Numeric.Median(other.Area), runoff).Width,
                Index: new PointIndex(other.Xy),
                Box: Box(other.Xy))).ToArray();

            // The least dry ground to other channels, away from where they join.
            double BankGap(IReadOnlyList<Point> xy)
            {
                var least = double.PositiveInfinity;
                var box = Box(xy);
                foreach (var other in others)
                {
                    var reachM = (width + other.Width) / 2;
                    double dx = Math.Max(0, Math.Max(other.Box.Low.X - box.High.X, box.Low.X - other.Box.High.X));
                    double dy = Math.Max(0, Math.Max(other.Box.Low.Y - box.High.Y, box.Low.Y - other.Box.High.Y));
                    if (Math.Sqrt(dx * dx + dy * dy) - reachM >= Math.Min(least, MinimumBankGapM)) continue;
                    var shared = new List<Point>();
                    foreach (var end in new[] { xy[0], xy[^1] })
                        if (Math.Min(Point.Distance(end, other.Path.Item1[0]), Point.Distance(end, other.Path.Item1[^1])) < 8)
                            shared.Add(end);
                    foreach (var p in xy)
                    {
                        if (shared.Any(end => Point.Distance(p, end) <= 3 * reachM)) continue;
                        var limit = Math.Min(least, MinimumBankGapM) + reachM;
                        var (nearest, distance) = other.Index.Nearest(p, Math.Max(limit, 0));
                        if (nearest >= 0) least = Math.Min(least, distance - reachM);
                    }
                }
                return least;
            }

            // Channels that already run close together may stay so, but not close in further.
            var allowed = Math.Min(MinimumBankGapM, BankGap(reach.Xy));
            bool Valid(IReadOnlyList<Point> path)
            {
                var candidate = (path, reach.Start, reach.End);
                var box = Box(path);
                if (BankGap(path) < allowed || Rivers.Intersects([candidate])) return false;
                return !others.Any(other => other.Box.Low.X <= box.High.X && other.Box.Low.Y <= box.High.Y &&
                    other.Box.High.X >= box.Low.X && other.Box.High.Y >= box.Low.Y &&
                    Rivers.Intersects([candidate, other.Path]));
            }

            var (xy, cutoffs) = Migrate(reach.Xy, width, depth, reach.Stage!, ground, lake, spacing, retreatWidths,
                roughness, runoff * median / 1e6, random, Valid);
            if (ReferenceEquals(xy, reach.Xy)) continue;
            var before = Numeric.ArcLength(reach.Xy);
            var after = Numeric.ArcLength(xy);
            // Restore even point spacing, so channels carve cleanly and export smoothly.
            var target = Numeric.Linspace(0, after[^1], (int)Math.Ceiling(after[^1] / Rivers.PointSpacingM) + 1);
            reach.Area = Numeric.Interp(target.Select(t => t / after[^1]).ToArray(),
                before.Select(a => a / before[^1]).ToArray(), reach.Area);
            reach.Xy = Numeric.Resample(target, after, xy);
            total += cutoffs;
        }
        return total;
    }

    /// <summary>
    /// Rounds off the corners that the mesh leaves where reaches meet. The larger branch carries on through a
    /// junction no tighter than the minimum radius, and each other stream stops where it now reaches it.
    /// </summary>
    public static void RoundJunctions(IReadOnlyList<Reach> reaches, double runoff)
    {
        double WidthOf(double area) => Rivers.ChannelSize(area, runoff).Width;
        // A river into a lake names the outflow as downstream, but the two do not touch.
        var donors = Enumerable.Range(0, reaches.Count)
            .Where(i => reaches[i].Downstream >= 0 && reaches[i].EndLake < 0)
            .ToLookup(i => reaches[i].Downstream);
        var main = Enumerable.Range(0, reaches.Count)
            .Select(i => donors[i].DefaultIfEmpty(-1).MaxBy(d => d < 0 ? 0 : reaches[d].Area[^1])).ToArray();
        var courses = new List<List<int>>();
        for (var i = 0; i < reaches.Count; i++)
        {
            if (reaches[i].Downstream >= 0 && main[reaches[i].Downstream] == i) continue;
            var course = new List<int> { i };
            while (main[course[0]] >= 0) course.Insert(0, main[course[0]]);
            courses.Add(course);
        }
        // Area grows downstream, so every trunk is settled before the streams that join it.
        foreach (var course in courses.Where(c => c.Count > 1).OrderByDescending(c => reaches[c[^1]].Area[^1]))
        {
            var path = new List<Point>(reaches[course[0]].Xy);
            var area = new List<double>(reaches[course[0]].Area);
            var joints = new List<int>();
            foreach (var reach in course.Skip(1).Select(i => reaches[i]))
            {
                joints.Add(path.Count - 1);
                path.AddRange(reach.Xy.Skip(1));
                area.AddRange(reach.Area.Skip(1));
            }
            double Radius(int i) => MinimumRadiusWidths * WidthOf(area[i]);
            var arc = Numeric.ArcLength(path);
            bool NearJoint(int i, int joint) => Math.Abs(arc[i] - arc[joint]) <= 3 * Radius(joint);
            EaseTightBends(path, Radius, i => joints.Any(joint => NearJoint(i, joint)));

            var from = 0;
            for (var k = 0; k < course.Count; k++)
            {
                var to = path.Count - 1;
                if (k < joints.Count)
                {
                    var joint = joints[k];
                    // Keep a few points in the reaches on either side of the junction.
                    int low = from + 2, high = (k + 1 < joints.Count ? joints[k + 1] : path.Count - 1) - 2;
                    var window = Enumerable.Range(0, path.Count)
                        .Where(i => NearJoint(i, joint) && i >= low && i <= high).DefaultIfEmpty(joint).ToArray();
                    to = -1;
                    var joined = new List<(IReadOnlyList<Point> Xy, int Start, int End)>();
                    foreach (var side in donors[course[k + 1]].Where(i => i != course[k])
                                 .OrderByDescending(i => reaches[i].Area[^1]))
                    {
                        // The largest side stream settles where the junction is; any others join it there.
                        to = Meet(reaches[side], path, window, to, WidthOf(area[joint]),
                            WidthOf(reaches[side].Area[^1]), joined);
                        joined.Add((reaches[side].Xy, 3 + joined.Count, 1));
                    }
                    if (to < 0) to = joint;
                }
                var reach = reaches[course[k]];
                var count = to - from + 1;
                reach.Area = Stretch(reach.Area, count);
                reach.Xy = path.GetRange(from, count);
                from = to;
            }
        }
        // Streams that touch before they join already run as one river, so carry both flows from there. The very
        // last point keeps the branch's own flow: the river below covers it, and it tells the branches apart.
        foreach (var junction in donors)
        {
            var incoming = junction.Select(i => (Reach: reaches[i], Area: (double[])reaches[i].Area.Clone())).ToArray();
            foreach (var (reach, area) in incoming)
                for (var i = reach.Xy.Count - 2; i > 0; i--)
                {
                    var touching = incoming.Any(other => other.Reach != reach && other.Reach.Xy
                        .Where((p, k) => Point.Distance(p, reach.Xy[i]) < (WidthOf(area[i]) + WidthOf(other.Area[k])) / 2)
                        .Any());
                    if (!touching) break;
                    reach.Area[i] = reaches[junction.Key].Area[0];
                }
        }
    }

    private static double[] Stretch(double[] values, int count) => count == values.Length
        ? values
        : Numeric.Interp(Numeric.Linspace(0, 1, count), Numeric.Linspace(0, 1, values.Length), values);

    /// <summary>
    /// Ends a side stream on the trunk, swinging in from a short way off so that it arrives pointing downstream,
    /// as tributaries do. <paramref name="node"/> is the trunk point to end on, or -1 to choose one; returns the
    /// point used. <paramref name="joined"/> are the streams already brought in here.
    /// </summary>
    private static int Meet(Reach side, List<Point> trunk, int[] window, int node, double trunkWidth, double width,
        List<(IReadOnlyList<Point> Xy, int Start, int End)> joined)
    {
        static Point Unit(Point p) => p * (1 / Math.Max(p.Length, 1e-9));
        int Nearest(Point p) => window.MinBy(i => Point.Distance(trunk[i], p));
        var stop = 1;
        while (stop < side.Xy.Count - 1
               && Point.Distance(side.Xy[stop], trunk[Nearest(side.Xy[stop])]) > trunkWidth / 2 + 2 * width) stop++;
        if (node < 0)
        {
            // About as far downstream as the stream is off to the side.
            node = Nearest(side.Xy[stop]);
            var off = Point.Distance(side.Xy[stop], trunk[node]);
            for (double along = 0; along < off && node < window[^1]; node++)
                along += Point.Distance(trunk[node], trunk[node + 1]);
        }
        var end = trunk[node];
        var downstream = Unit(trunk[Math.Min(node + 2, trunk.Count - 1)] - trunk[Math.Max(node - 2, 0)]);
        // The trunk for a good way either side, to keep the new curve from crossing it.
        var from = Math.Max(node - 100, 0);
        var above = trunk.GetRange(from, node - from + 1);
        var below = trunk.GetRange(node, Math.Min(100, trunk.Count - node));
        List<Point> path;
        while (true)
        {
            path = side.Xy.GetRange(0, stop);
            var last = path[^1];
            var gap = Point.Distance(last, end);
            var toward = Unit(end - last);
            // Leave along the stream's own heading, unless that points away from where it must go.
            var heading = last - path[Math.Max(path.Count - 3, 0)];
            var leave = heading.X * toward.X + heading.Y * toward.Y > 0 ? Unit(heading) : toward;
            Point first = last + leave * (gap / 3), second = end - Unit(toward + downstream) * (gap / 3);
            var steps = Math.Max(1, (int)Math.Ceiling(1.2 * gap / Rivers.PointSpacingM));
            path.AddRange(Enumerable.Range(1, steps).Select(i =>
            {
                double t = (double)i / steps, s = 1 - t;
                return i == steps ? end
                    : last * (s * s * s) + first * (3 * s * s * t) + second * (3 * s * t * t) + end * (t * t * t);
            }));
            // A curve that would swing across another channel has to start from further back.
            if (stop == 1 || !Rivers.Intersects([(above, 0, 1), (below, 1, 2), (path, joined.Count + 3, 1), .. joined]))
                break;
            stop--;
        }
        side.Area = Stretch(side.Area, path.Count);
        side.Xy = path;
        return node;
    }

    private static (Point Low, Point High) Box(IReadOnlyList<Point> path)
    {
        double minX = double.PositiveInfinity, minY = minX, maxX = double.NegativeInfinity, maxY = maxX;
        foreach (var p in path)
        {
            (minX, minY) = (Math.Min(minX, p.X), Math.Min(minY, p.Y));
            (maxX, maxY) = (Math.Max(maxX, p.X), Math.Max(maxY, p.Y));
        }
        return (new(minX, minY), new(maxX, maxY));
    }

    /// <summary>
    /// Lets a channel with fixed ends migrate. <paramref name="retreatWidths"/> is how far the most active bend
    /// travels if nothing confines it; migration stops at the last path <paramref name="valid"/> accepts.
    /// </summary>
    public static (List<Point> Path, int Cutoffs) Migrate(List<Point> xy, double width, double depth, double[] level,
        Grid ground, bool[] blocked, double spacing, double retreatWidths, double roughness, double flow,
        IRandomStream random, Func<IReadOnlyList<Point>, bool> valid)
    {
        var stepM = Math.Max(width / 2, 4);
        var arc = Numeric.ArcLength(xy);
        if (arc[^1] < 12 * width) return (xy, 0); // too short for a bend between its fixed ends
        var original = new PointIndex(xy);
        // Leopold and Wolman (1957): channels meander below a slope of 0.012 Q^-0.44.
        var rise = Numeric.Gradient(level);
        var run = Numeric.Gradient(arc);
        var slope = Numeric.Gaussian(rise.Select((v, i) => -v / Math.Max(run[i], 1e-9)).ToArray(),
            Math.Max(5 * width / Math.Max(arc[^1] / (arc.Length - 1), 1e-9), 1), reflect: false);
        var gentle = slope.Select(s => Math.Clamp(2 - s / (.012 * Math.Pow(flow, -.44)), 0, 1)).ToArray();
        if (gentle.All(g => g == 0)) return (xy, 0);
        var path = Numeric.Resample(Numeric.Linspace(0, arc[^1], (int)Math.Ceiling(arc[^1] / stepM) + 1), arc, xy);

        double[] Taper(IReadOnlyList<Point> p)
        {
            var along = Numeric.ArcLength(p);
            return along.Select(a => Math.Clamp(Math.Min(a, along[^1] - a) / (3 * width), 0, 1)).ToArray();
        }

        // Small random irregularities for the bends to grow from.
        var noise = Numeric.Gaussian(random.Normal(path.Count), 1.5 * width / stepM, reflect: true);
        var mean = noise.Average();
        var spread = Math.Max(Math.Sqrt(noise.Sum(v => (v - mean) * (v - mean)) / noise.Length), 1e-12);
        var taper = Taper(path);
        for (var i = 0; i < noise.Length; i++)
            noise[i] *= .2 * width / spread * taper[i] * gentle[original.Nearest(path[i]).Index];
        var tx = Numeric.Gradient(path.Select(p => p.X).ToArray());
        var ty = Numeric.Gradient(path.Select(p => p.Y).ToArray());
        for (var i = 0; i < path.Count; i++)
        {
            var length = Math.Sqrt(tx[i] * tx[i] + ty[i] * ty[i]);
            path[i] = new(path[i].X - ty[i] / length * noise[i], path[i].Y + tx[i] / length * noise[i]);
        }

        var cutoffs = 0;
        var accepted = (xy, 0);
        var reference = depth + .5;
        var friction = Gravity * roughness * roughness / Math.Pow(depth, 1.0 / 3);
        var steps = (int)Math.Ceiling(retreatWidths * width / (Step * stepM));
        double limitX = (ground.Cols - 1) * spacing, limitY = (ground.Rows - 1) * spacing;
        for (var step = 1; step <= steps; step++)
        {
            var n = path.Count;
            var x = path.Select(p => p.X).ToArray();
            var y = path.Select(p => p.Y).ToArray();
            double[] dx = Numeric.Gradient(x), dy = Numeric.Gradient(y), ddx = Numeric.Gradient(dx), ddy = Numeric.Gradient(dy);
            var ds = new double[n];
            var curvature = new double[n];
            for (var i = 0; i < n; i++)
            {
                ds[i] = Math.Sqrt(dx[i] * dx[i] + dy[i] * dy[i]);
                curvature[i] = width * (dx[i] * ddy[i] - dy[i] * ddx[i]) / Math.Pow(dx[i] * dx[i] + dy[i] * dy[i], 1.5);
            }
            var total = 0.0;
            for (var i = 1; i < n; i++) total += ds[i];

            // Migration is local curvature plus a fading memory of the curvature upstream.
            var rate = new double[n];
            double weighted = 0, weight = 0;
            var alpha = 2 * friction / depth;
            for (var i = 0; i < n; i++)
            {
                var fade = i == 0 ? 0 : Math.Exp(-alpha * ds[i - 1]);
                weighted = curvature[i] + fade * weighted;
                weight = 1 + fade * weight;
                if (i >= 5) rate[i] = -curvature[i] + 2.5 * weighted / weight;
            }
            var sinuosity = total / Math.Max(Point.Distance(path[^1], path[0]), stepM);
            var damping = Math.Pow(sinuosity, -2.0 / 3);
            var largest = 1e-12;
            for (var i = 0; i < n; i++)
            {
                rate[i] *= damping;
                largest = Math.Max(largest, Math.Abs(rate[i]));
            }

            taper = Taper(path);
            for (var i = 0; i < n; i++)
            {
                var fastest = rate[i] / largest * Step * stepM;
                var move = new Point(fastest * dy[i] / ds[i], -fastest * dx[i] / ds[i]);
                var bank = path[i] + move * (width / 2 / Math.Max(move.Length, 1e-12));
                var nearest = original.Nearest(path[i]).Index;
                var height = ground.Sample(bank.Y / spacing, bank.X / spacing) - level[nearest];
                var held = reference / Math.Max(height, reference);
                var free = gentle[nearest] * held * held;
                var outside = bank.X < width || bank.Y < width || bank.X > limitX - width || bank.Y > limitY - width;
                var row = Math.Clamp((int)Math.Floor(bank.Y / spacing + .5), 0, ground.Rows - 1);
                var col = Math.Clamp((int)Math.Floor(bank.X / spacing + .5), 0, ground.Cols - 1);
                if (outside || blocked[row * ground.Cols + col]) free = 0;
                path[i] += move * (free * taper[i]);
            }
            if (path.Count > 25 + 4 * width / stepM) cutoffs += CutOff(path, 2 * width, stepM);
            path = Resample(path, stepM);
            if (step % 5 != 0 && step != steps) continue;
            EaseTightBends(path, _ => MinimumRadiusWidths * width);
            var candidate = new List<Point>(path);
            if (!valid(candidate)) break;
            accepted = (candidate, cutoffs);
        }
        return accepted;
    }

    /// <summary>Removes loops whose necks have closed; returns how many.</summary>
    private static int CutOff(List<Point> path, double distance, double stepM)
    {
        var apart = (int)((distance + 20 * stepM) / stepM);
        var cutoffs = 0;
        while (true)
        {
            var found = false;
            for (var i = 0; i < path.Count && !found; i++)
                for (var j = i + apart + 1; j < path.Count; j++)
                {
                    if (Point.Distance(path[i], path[j]) > distance) continue;
                    path.RemoveRange(i + 1, j - i - 1);
                    cutoffs++;
                    found = true;
                    break;
                }
            if (!found) return cutoffs;
        }
    }

    /// <summary>Spaces points about a step apart along an interpolating spline.</summary>
    private static List<Point> Resample(List<Point> path, double stepM)
    {
        var x = path.Select(p => p.X).ToArray();
        var y = path.Select(p => p.Y).ToArray();
        double[] dx = Numeric.Gradient(x), dy = Numeric.Gradient(y);
        double length = 0;
        for (var i = 1; i < path.Count; i++) length += Math.Sqrt(dx[i] * dx[i] + dy[i] * dy[i]);
        var u = Numeric.ArcLength(path);
        var total = u[^1];
        for (var i = 0; i < u.Length; i++) u[i] /= total;
        var at = Numeric.Linspace(0, 1, 1 + (int)Math.Round(length / stepM));
        var newX = Spline.Evaluate(u, x, at, natural: false);
        var newY = Spline.Evaluate(u, y, at, natural: false);
        return Enumerable.Range(0, at.Length).Select(i => new Point(newX[i], newY[i])).ToList();
    }

    /// <summary>Relaxes points that turn tighter than their radius, keeping both ends where they are.</summary>
    private static void EaseTightBends(List<Point> path, Func<int, double> radius, Func<int, bool>? movable = null)
    {
        var n = path.Count;
        var tight = new bool[n];
        for (var pass = 0; pass < 500; pass++)
        {
            Array.Clear(tight);
            var any = false;
            for (var i = 1; i < n - 1; i++)
            {
                Point before = path[i] - path[i - 1], after = path[i + 1] - path[i];
                double a = Math.Max(before.Length, 1e-9), b = Math.Max(after.Length, 1e-9);
                var turn = Math.Acos(Math.Clamp((after.X * before.X + after.Y * before.Y) / (a * b), -1, 1));
                if (turn * radius(i) <= (a + b) / 2) continue;
                // Neighbours move too, so that a corner spreads out instead of shifting along.
                for (var k = Math.Max(1, i - 1); k <= Math.Min(n - 2, i + 1); k++)
                    if (movable?.Invoke(k) != false) tight[k] = any = true;
            }
            if (!any) break;
            var previous = path.ToArray();
            for (var i = 1; i < n - 1; i++)
                if (tight[i])
                    path[i] += ((previous[i - 1] + previous[i + 1]) * .5 - previous[i]) * .5;
        }
    }
}
