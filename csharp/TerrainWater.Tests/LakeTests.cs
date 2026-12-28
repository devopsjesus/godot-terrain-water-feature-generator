namespace TerrainWater.Tests;

public class LakeTests
{
    private const double Runoff = .5;

    [Theory]
    [InlineData(10)]
    [InlineData(17)]
    public void Gentle_country_can_have_a_lake_with_an_inflow_and_outlet(int seed)
    {
        var causes = Causes.Quick with { UpliftMPerYear = .0001, InheritedReliefM = 30 };
        var random = new SeededRandom(seed);

        var landscape = Landscape.Generate(random, causes, minimumWindowReliefM: 0);
        var window = GameWindow.Cut(landscape, random, 320, Feature.Lake);

        Assert.NotNull(window.LakeLevel);
        Assert.Contains(landscape.Rivers, river => river.EndLake >= 0);
        Assert.Contains(landscape.Rivers, river => river.StartLake >= 0);
    }

    [Fact]
    public void Invalid_window_relief_is_rejected_before_generation()
    {
        Assert.Throws<ArgumentOutOfRangeException>(() =>
            Landscape.Generate(new SeededRandom(1), Causes.Quick, minimumWindowReliefM: double.NaN));
    }

    /// <summary>A straight V-shaped valley falling toward +x, with one river.</summary>
    private static (Grid Ground, List<Reach> Reaches) Valley(double spacing, int nodes)
    {
        var ground = Synthetic.Ground(nodes, nodes, spacing, (x, y) => 20 + .01 * (1600 - x) + .15 * Math.Abs(y - 800));
        var xy = Synthetic.Line(0, 1600, 800, 401);
        var area = Enumerable.Range(0, xy.Count).Select(i => 4e6 + 1e6 * i / (xy.Count - 1)).ToArray();
        var reaches = new List<Reach> { new() { Xy = xy, Area = area, Start = 0, End = 1 } };
        Rivers.SetStages(reaches, ground, spacing, Runoff);
        return (ground, reaches);
    }

    private static Dam Dammed(Grid ground, IReadOnlyList<Reach> reaches, double spacing) =>
        Lakes.Build(reaches, ground, spacing, 10, new SeededRandom(1).Stream("test"), margin: 300)!;

    [Fact]
    public void A_dam_makes_a_lake_that_the_river_enters_and_leaves()
    {
        var (ground, reaches) = Valley(8, 201);

        var dam = Dammed(ground, reaches, 8);
        var (pieces, floor) = Lakes.Cut(reaches, dam, 8);
        Rivers.SetStages(pieces, dam.Ground, 8, Runoff, floor);

        Assert.All(Enumerable.Range(0, ground.Data.Length), i => Assert.True(dam.Ground.Data[i] >= ground.Data[i]));
        var inflow = Assert.Single(pieces, p => p.EndLake == 0);
        var outlet = Assert.Single(pieces, p => p.StartLake == 0);
        Assert.All(new[] { inflow, outlet }, p => Assert.True(p.Stage!.Zip(p.Stage!.Skip(1)).All(s => s.Second <= s.First)));
        Assert.Equal(dam.Level, inflow.Stage![^1], 6);
        Assert.True(outlet.Stage![0] <= dam.Level);
        var notch = Rivers.ChannelWidths(outlet, Runoff).Width;
        Assert.True(notch[0] > 2 * notch[^1], "the spillway flares where it leaves the lake");
    }

    [Fact]
    public void The_slide_margin_is_lobed_rather_than_a_straight_wall()
    {
        var (ground, reaches) = Valley(2, 801);

        var dam = Dammed(ground, reaches, 2);

        var shore = new List<(double Row, double Shore)>();
        for (var row = 0; row < ground.Rows; row++)
            for (var col = ground.Cols - 1; col >= 0; col--)
                if (dam.Lake[row * ground.Cols + col])
                {
                    shore.Add((row, col * 2.0));
                    break;
                }
        var inner = shore.Skip(4).SkipLast(4).ToArray();
        double meanRow = inner.Average(s => s.Row), meanShore = inner.Average(s => s.Shore);
        var slope = inner.Sum(s => (s.Row - meanRow) * (s.Shore - meanShore)) /
            inner.Sum(s => (s.Row - meanRow) * (s.Row - meanRow));
        Assert.True(inner.Max(s => Math.Abs(s.Shore - meanShore - slope * (s.Row - meanRow))) > 5);
    }

    [Fact]
    public void The_spillway_finds_its_own_way_over_the_debris()
    {
        // A ridge between lake and target with one low gap, well off the straight line.
        var surface = Synthetic.Ground(41, 61, 1, (x, y) => (x == 30 ? (y == 32 ? 6 : 9) : 5) + .01 * (60 - x));
        var lake = Enumerable.Range(0, 41 * 61).Select(i => i % 61 < 10).ToArray();
        var target = 10 * 61 + 55;

        var route = Lakes.OverflowRoute(surface, lake, target, 100)!;

        Assert.True(lake[route[0]]);
        Assert.Equal(target, route[^1]);
        Assert.Contains(32 * 61 + 30, route);
    }
}
