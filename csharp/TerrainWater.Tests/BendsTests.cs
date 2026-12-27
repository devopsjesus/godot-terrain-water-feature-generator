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
