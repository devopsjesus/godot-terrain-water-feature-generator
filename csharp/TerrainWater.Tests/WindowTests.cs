namespace TerrainWater.Tests;

public class WindowTests
{
    private const int Nodes = 241; // a 480 m square at the map's 2 m spacing

    private static River Stream(Point from, Point to, Func<Point, double> level, double width, double depth = .8,
        int downstream = -1, int startLake = -1, int endLake = -1)
    {
        var count = (int)Math.Ceiling(Point.Distance(from, to) / 8) + 1;
        var xy = Enumerable.Range(0, count).Select(i => from + (to - from) * ((double)i / (count - 1))).ToArray();
        return new River(xy, xy.Select(level).ToArray(), Enumerable.Repeat(width, count).ToArray(),
            Enumerable.Repeat(depth, count).ToArray(), downstream, startLake, endLake);
    }

    private static Landscape Map(Grid ground, double[] meshGround, Point[] points, IReadOnlyList<River> rivers,
        bool[]? lake = null, double stage = 0, Point? dam = null) => new()
    {
        Mesh = new Mesh
        {
            Points = points, Outlet = [], Start = [], Neighbor = [], Distance = [], FaceOverDistance = [], CellArea = [],
        },
        MeshGround = meshGround, Origin = new(0, 0), Ground = ground, Level = ground.Copy(),
        Lake = lake ?? new bool[ground.Data.Length], LakeStage = stage, DamAt = dam, Rivers = rivers,
    };

    private static Point[] MeshPoints() =>
        Enumerable.Range(0, 43 * 43).Select(i => new Point(i % 43 * 16 - 96, i / 43 * 16 - 96)).ToArray();

    /// <summary>A gently tilted plain with one straight 10 m river along y = 240.</summary>
    private static Landscape Plain()
    {
        var points = MeshPoints();
        return Map(Synthetic.Ground(Nodes, Nodes, 2, (x, _) => .004 * x),
            points.Select(p => 40 + .004 * p.X).ToArray(), points,
            [Stream(new(0, 240), new(480, 240), p => .004 * p.X - .3, 10)]);
    }

    private static float Height(GameWindow window, double x, double y)
    {
        var side = 2 * window.SizeM + 1;
        var col = (int)Math.Round((x - window.Origin.X) * 2);
        var row = (int)Math.Round((y - window.Origin.Y) * 2);
        return window.Heights[row * side + col];
    }

    private static IEnumerable<float[]> Vertices(GameWindow window) => window.WaterVertices.Chunk(5);

    [Fact]
    public void The_channel_is_cut_at_half_metre_detail()
    {
        var window = GameWindow.Cut(Plain(), new SeededRandom(1), 64, Feature.River, roughness: 0);

        var level = Vertices(window).Select(v => v[1]).Order().ElementAt(window.WaterVertices.Length / 10);
        var column = Enumerable.Range(0, 129).Select(row => window.Heights[row * 129 + 64]).ToArray();
        var wet = column.Count(h => h < level - .05f);
        Assert.InRange(wet * .5, 8.5, 10.5); // a 10 m channel, narrower just above the bed
        var bed = column.Min();
        Assert.InRange(level - bed, .75f, .85f);
        var middle = Array.IndexOf(column, bed);
        // The floodplain, 10 m from midstream, where the window says it is.
        Assert.InRange(column[middle + 20] - window.FloodplainHeight, -.6f, .6f);
        Assert.InRange(window.Heights.Min(), 0, .001f);
        Assert.Null(window.LakeLevel);
        Assert.All(Vertices(window), v => Assert.Equal(1, Math.Abs(v[3]), 4)); // flows along the river
        for (var i = 0; i < window.WaterIndices.Length; i += 3)
        {
            var (a, b, c) = (Corner(i), Corner(i + 1), Corner(i + 2));
            Assert.True((b.X - a.X) * (c.Y - a.Y) - (b.Y - a.Y) * (c.X - a.X) > 0, "clockwise from above, as Godot draws");
        }

        Point Corner(int i) => new(window.WaterVertices[5 * window.WaterIndices[i]],
            window.WaterVertices[5 * window.WaterIndices[i] + 2]);
    }

    [Fact]
    public void Water_cells_follow_the_river_and_the_ground_given()
    {
        var window = GameWindow.Cut(Plain(), new SeededRandom(1), 64, Feature.River, roughness: 0);
        var side = 2 * window.SizeM + 1;

        var (levels, flow) = window.WaterCells();

        var column = Enumerable.Range(0, window.SizeM).Select(row => row * window.SizeM + 32).ToArray();
        var wet = column.Where(i => !float.IsNaN(levels[i])).ToArray();
        Assert.InRange(wet.Length, 9, 13); // the 10 m river, and the cells its banks cross
        Assert.All(wet, i => Assert.Equal(1, Math.Abs(flow[i].X), 3));
        var middle = wet[wet.Length / 2];
        var bed = window.Heights[(2 * (middle / window.SizeM) + 1) * side + 65];
        Assert.InRange(levels[middle] - bed, .7f, .9f);
        Assert.True(float.IsNaN(levels[column[0]]));
        Assert.All(wet, i => Assert.Equal(10, window.CellChannelWidths[i], 3));

        var (raised, _) = window.WaterCells(window.Heights.Select(h => h + 2).ToArray());
        Assert.All(raised, level => Assert.True(float.IsNaN(level)));
    }

    /// <summary>A lake at 3 m around a river, held by a slide at x = 320.</summary>
    private static Landscape Dammed(Func<double, double, bool> sill, double width = 10, double depth = .8,
        double? lakeBed = null)
    {
        static bool Across(double y) => Math.Abs(y - 240) < 40;
        static bool Water(double x, double y) => Across(y) && x > 240 && x < 312;
        double Bed(double x, double y) =>
            Across(y) && x >= 312 && x <= 328 ? 6 : sill(x, y) ? 2.98 :
            Water(x, y) ? lakeBed ?? .004 * x - 2 : lakeBed.HasValue ? 3.2 : .004 * x;
        var ground = Synthetic.Ground(Nodes, Nodes, 2, Bed);
        var lake = Enumerable.Range(0, Nodes * Nodes).Select(i => Water(i % Nodes * 2, i / Nodes * 2)).ToArray();
        var points = MeshPoints();
        return Map(ground, points.Select(p => 40 + (lakeBed.HasValue ? Bed(p.X, p.Y) : .004 * p.X)).ToArray(), points,
            [Stream(new(0, 240), new(248, 240), _ => 3, width, depth, endLake: 0)], lake, 3, new(320, 240));
    }

    [Fact]
    public void A_lake_window_shows_the_slide_and_reports_the_water_level()
    {
        var window = GameWindow.Cut(Dammed((_, _) => false), new SeededRandom(1), 160, Feature.Lake, roughness: 0);

        var drifting = Vertices(window).Where(v => Math.Sqrt(v[3] * v[3] + v[4] * v[4]) < .5).ToArray();
        Assert.NotEmpty(drifting);
        var surface = drifting[0][1];
        Assert.All(drifting, v => Assert.Equal(surface, v[1], 4));
        Assert.Equal(surface, window.LakeLevel!.Value, 3);
        Assert.InRange(Height(window, 320, 240) - surface, 2.9f, 3.1f); // the slide stands in the valley
    }

    [Theory]
    [InlineData(0)]
    [InlineData(3)]
    public void An_inflow_runs_into_the_lake_without_a_sill(double minimumLakeDepthM)
    {
        // Ground just under the lake's surface, right where the river stops.
        var map = Dammed((x, y) => Math.Abs(y - 240) < 40 && x >= 248 && x <= 256, width: 6, depth: .5);

        var window = GameWindow.Cut(map, new SeededRandom(1), 160, Feature.Lake, roughness: 0,
            minimumLakeDepthM: minimumLakeDepthM);

        var surface = Vertices(window).Select(v => v[1]).Order().ElementAt(window.WaterVertices.Length / 10);
        for (var x = 240.0; x < 260; x += .5)
            Assert.True(surface - Height(window, x, 240) > .3f, $"shallow at x = {x}");
    }

    [Fact]
    public void A_shallow_lake_can_have_a_deep_interior_without_changing_its_shore()
    {
        var map = Dammed((_, _) => false, lakeBed: 2.7);
        var natural = GameWindow.Cut(map, new SeededRandom(1), 160, Feature.Lake, roughness: 0);
        var deep = GameWindow.Cut(map, new SeededRandom(1), 160, Feature.Lake, roughness: 0,
            minimumLakeDepthM: 3);

        Assert.Equal(natural.Origin, deep.Origin);
        Assert.InRange(natural.LakeLevel!.Value - Height(natural, 285, 240), 0, 1.2f);
        Assert.InRange(deep.LakeLevel!.Value - Height(deep, 285, 240), 2.99f, 3.01f);
        Assert.InRange(natural.LakeLevel.Value - Height(natural, 285, 202), .01f, .4f);
        Assert.Equal(natural.LakeLevel.Value - Height(natural, 285, 202),
            deep.LakeLevel.Value - Height(deep, 285, 202), 3);
    }

    [Theory]
    [InlineData(-1)]
    [InlineData(double.NaN)]
    public void Invalid_lake_depth_is_rejected(double depth)
    {
        Assert.Throws<ArgumentOutOfRangeException>(() =>
            GameWindow.Cut(Plain(), new SeededRandom(1), minimumLakeDepthM: depth));
    }

    [Fact]
    public void Flow_turns_gradually_where_a_stream_joins()
    {
        var points = MeshPoints();
        var map = Map(Synthetic.Ground(Nodes, Nodes, 2, (_, _) => 0), new double[points.Length], points,
        [
            Stream(new(240, 240), new(480, 240), _ => -.3, 12),
            Stream(new(0, 240), new(240, 240), _ => -.3, 10, downstream: 0),
            Stream(new(240, 0), new(240, 240), _ => -.3, 8, downstream: 0), // joins at a right angle
        ]);

        var window = GameWindow.Cut(map, new SeededRandom(1), 96, Feature.Junction, roughness: 0);

        var water = Vertices(window).ToDictionary(v => (X: v[0], Y: v[2]));
        foreach (var (at, v) in water)
            foreach (var next in new[] { (at.X + 1, at.Y), (at.X, at.Y + 1) })
                if (water.TryGetValue(next, out var w))
                    Assert.True(v[3] * w[3] + v[4] * w[4] > Math.Cos(25 * Math.PI / 180) * Speed(v) * Speed(w),
                        $"flow snaps round at {at}");
        var upstream = water[((float)Math.Round(240 - window.Origin.X), (float)Math.Round(215 - window.Origin.Y))];
        Assert.True(upstream[4] > .95f, "the stream still runs down its own channel");

        static double Speed(float[] v) => Math.Sqrt(v[3] * v[3] + v[4] * v[4]);
    }

    [Fact]
    public void A_stream_eases_into_the_width_it_shares_at_a_junction()
    {
        // As the model leaves a side stream: its own 4 m, then the shared 14 m, then its own again at the end.
        var stream = Stream(new(240, 0), new(240, 240), _ => -.3, 4, downstream: 0);
        for (var i = stream.Width.Length / 2 + 8; i < stream.Width.Length - 1; i++) stream.Width[i] = 14;
        var points = MeshPoints();
        var map = Map(Synthetic.Ground(Nodes, Nodes, 2, (_, _) => 0), new double[points.Length], points,
        [
            Stream(new(240, 240), new(480, 240), _ => -.3, 4),
            stream,
            Stream(new(0, 240), new(240, 240), _ => -.3, 4, downstream: 0),
        ]);

        var window = GameWindow.Cut(map, new SeededRandom(1), 128, Feature.Junction, roughness: 0);

        var level = Vertices(window).Select(v => v[1]).Order().ElementAt(window.WaterVertices.Length / 10);
        double WetWidth(double y) => Enumerable.Range(0, 61).Count(i => Height(window, 225 + i * .5, y) < level - .05f) * .5;
        Assert.True(window.Origin.Y <= 180);
        var widths = Enumerable.Range(0, 28).Select(i => WetWidth(180 + i * 2)).ToArray();
        Assert.All(widths.Zip(widths.Skip(1)), pair => Assert.InRange(pair.Second - pair.First, -.5, 1.5));
        Assert.True(widths[^1] > 11, $"still {widths[^1]} m wide at the join");
    }

    [Fact]
    public void A_junction_window_frames_the_junction()
    {
        var points = MeshPoints();
        var map = Map(Synthetic.Ground(Nodes, Nodes, 2, (_, _) => 0), new double[points.Length], points,
        [
            Stream(new(300, 300), new(480, 300), _ => -.3, 14),
            Stream(new(100, 300), new(300, 300), _ => -.3, 10, downstream: 0),
            Stream(new(300, 80), new(300, 300), _ => -.3, 8, downstream: 0),
            Stream(new(0, 40), new(480, 40), _ => -.3, 40), // more river, but no junction
        ]);

        var window = GameWindow.Cut(map, new SeededRandom(1), 96, Feature.Junction, roughness: 0);

        Assert.InRange(window.Origin.X, 300 - 96 + 1, 299);
        Assert.InRange(window.Origin.Y, 300 - 96 + 1, 299);
    }
}
