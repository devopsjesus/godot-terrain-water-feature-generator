namespace TerrainWater.Tests;

public class BendsTests
{
    private const double Width = 9, Depth = .6, Spacing = 2;

    private static double OpenFloor(double x, double y) => .001 * (1400 - x);

    /// <summary>A straight 1200 m channel along y = 500 on a 1600 by 1000 m map.</summary>
    private static (List<Point> Straight, List<Point> Path) Grow(Func<double, double, double> ground,
        double slope = .001, double retreat = 10)
    {
        var straight = Synthetic.Line(200, 1400, 500, 301);
        var level = straight.Select(p => slope * (1400 - p.X)).ToArray();
        var grid = Synthetic.Ground(501, 801, Spacing, ground);
        var (path, _) = Bends.Migrate(straight, Width, Depth, level, grid, new bool[grid.Data.Length], Spacing,
            retreat, .035, 4, new SeededRandom(3).Stream("test"), _ => true);
        return (straight, path);
    }

    private static double Widest(IEnumerable<Point> path) => path.Max(p => Math.Abs(p.Y - 500));

    [Fact]
    public void Bends_grow_between_fixed_ends()
    {
        var (straight, path) = Grow(OpenFloor);

        Assert.True(Point.Distance(path[0], straight[0]) < 1e-6 && Point.Distance(path[^1], straight[^1]) < 1e-6);
        Assert.True(Synthetic.Sinuosity(path) > 1.05);
    }

    [Fact]
    public void Growing_bends_do_not_fold_into_corners()
    {
        var (_, path) = Grow(OpenFloor);

        for (var i = 1; i + 1 < path.Count; i++)
        {
            Point before = path[i] - path[i - 1], after = path[i + 1] - path[i];
            var turn = Math.Acos(Math.Clamp(
                (before.X * after.X + before.Y * after.Y) / (before.Length * after.Length), -1, 1));
            var radius = (before.Length + after.Length) / 2 / Math.Max(turn, 1e-9);
            Assert.True(radius > .95 * Bends.MinimumRadiusWidths * Width, $"radius {radius:0.0} m at point {i}");
        }
    }

    [Fact]
    public void Valley_walls_confine_the_bends()
    {
        var (_, walled) = Grow((x, y) => OpenFloor(x, y) + (Math.Abs(y - 500) > 20 ? 30 : 0));
        var (_, free) = Grow(OpenFloor);

        Assert.True(Widest(walled) < 25);
        Assert.True(Widest(free) > 25);
    }

    [Fact]
    public void Steep_streams_keep_their_line()
    {
        var (straight, path) = Grow(OpenFloor, slope: .03);

        Assert.Same(straight, path);
    }

    [Fact]
    public void Corners_are_rounded_through_junctions_and_side_streams_still_meet()
    {
        // The trunk runs east into a junction and leaves it northward; a side stream joins from the west.
        static Reach Channel(Point from, Point to, double area, int downstream) => new()
        {
            Xy = Enumerable.Range(0, 51).Select(i => from + (to - from) * (i / 50.0)).ToList(),
            Area = Enumerable.Repeat(area, 51).ToArray(), Downstream = downstream,
        };
        var junction = new Point(200, 200);
        var reaches = new[]
        {
            Channel(new(0, 200), junction, 20e6, 2),
            Channel(new(60, 340), junction, 1e6, 2),
            Channel(junction, new(200, 400), 21e6, -1),
            // Flows into a lake whose outflow is the trunk below, without reaching it.
            Channel(new(400, 0), new(350, 50), 1e6, 2),
        };
        reaches[3].EndLake = 0;

        Bends.RoundJunctions(reaches, .5);

        Assert.Equal(new Point(350, 50), reaches[3].Xy[^1]);

        var trunk = reaches[0].Xy.Concat(reaches[2].Xy.Skip(1)).ToList();
        var radius = Bends.MinimumRadiusWidths * Rivers.ChannelSize(20e6, .5).Width;
        for (var i = 1; i + 1 < trunk.Count; i++)
        {
            Point before = trunk[i] - trunk[i - 1], after = trunk[i + 1] - trunk[i];
            var turn = Math.Acos(Math.Clamp(
                (before.X * after.X + before.Y * after.Y) / (before.Length * after.Length), -1, 1));
            Assert.True(turn * radius * .95 <= (before.Length + after.Length) / 2, $"corner at point {i}");
        }
        Assert.Equal(new Point(0, 200), trunk[0]);
        Assert.Equal(new Point(200, 400), trunk[^1]);
        Assert.True(Point.Distance(reaches[2].Xy[0], junction) > 1, "the junction moved off the corner");
        Assert.Equal(reaches[2].Xy[0], reaches[0].Xy[^1]);
        Assert.Equal(reaches[2].Xy[0], reaches[1].Xy[^1]);
        Assert.Equal(new Point(60, 340), reaches[1].Xy[0]);
        Point arriving = reaches[1].Xy[^1] - reaches[1].Xy[^2], onward = reaches[2].Xy[1] - reaches[2].Xy[0];
        Assert.True((arriving.X * onward.X + arriving.Y * onward.Y) / (arriving.Length * onward.Length) > .6,
            "the side stream joins pointing downstream");
        // Where the two run together they carry both flows, and so are no narrower than the river below.
        Assert.Equal(21e6, reaches[0].Area[^2]);
        Assert.Equal(21e6, reaches[1].Area[^2]);
        Assert.Equal(1e6, reaches[1].Area[0]);
        Assert.True(reaches[0].Area[^1] > reaches[1].Area[^1], "the larger branch can still be told apart");
        // The side stream comes from inside the corner, and must not end up across the river.
        Assert.False(Rivers.Intersects(
            [(reaches[0].Xy, 0, 9), (reaches[1].Xy, 1, 9), (reaches[2].Xy, 9, 3)]));
    }

    [Fact]
    public void Bends_do_not_grow_into_a_neighbouring_channel()
    {
        var ground = Synthetic.Ground(501, 801, Spacing, OpenFloor);
        var reaches = new[] { (Y: 500.0, Start: 0), (Y: 530.0, Start: 2) }.Select(channel =>
        {
            var xy = Synthetic.Line(200, 1400, channel.Y, 301);
            return new Reach
            {
                Xy = xy, Area = Enumerable.Repeat(4e6, xy.Count).ToArray(), Start = channel.Start,
                End = channel.Start + 1, Stage = xy.Select(p => .001 * (1400 - p.X)).ToArray(),
            };
        }).ToArray();

        Bends.Add(reaches, ground, new bool[ground.Data.Length], Spacing, .5, 10, .035,
            new SeededRandom(3).Stream("test"));

        var width = Rivers.ChannelSize(4e6, .5).Width;
        Assert.True(reaches[0].Xy.Max(p => p.Y) - reaches[0].Xy.Min(p => p.Y) > width, "it still bends");
        var apart = reaches[0].Xy.Min(a => reaches[1].Xy.Min(b => Point.Distance(a, b)));
        Assert.True(apart >= width, $"centres came within {apart:0.0} m");
    }
}
