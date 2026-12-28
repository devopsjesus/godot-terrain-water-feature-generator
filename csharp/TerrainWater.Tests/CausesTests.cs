namespace TerrainWater.Tests;

public class CausesTests
{
    [Fact]
    public void A_settings_file_changes_only_what_it_names()
    {
        var causes = Causes.FromJson("""{ "meander_widths": 25, "flood_runoff_m3_per_s_per_km2": 1.5 }""", Causes.Quick);

        Assert.Equal(Causes.Quick with { MeanderWidths = 25, FloodRunoffM3PerSPerKm2 = 1.5 }, causes);
    }

    [Theory]
    [InlineData("""{ "meander_width": 25 }""")]
    [InlineData("""{ "erodibility": 0 }""")]
    [InlineData("""{ "uplift_m_per_year": -1 }""")]
    [InlineData("""{ "domain_size_m": 1000 }""")]
    public void Mistakes_fail_at_once(string json) =>
        Assert.Throws<ArgumentException>(() => Causes.FromJson(json, Causes.Quick));

    [Fact]
    public void The_same_seed_makes_the_same_window()
    {
        var causes = Causes.Quick with { SpacingM = 64, Years = 300_000, LandslideDamHeightM = 0 };
        GameWindow Make()
        {
            var random = new SeededRandom(5);
            return GameWindow.Cut(Landscape.Generate(random, causes), random, 128);
        }

        var (first, second) = (Make(), Make());

        Assert.Equal(first.Heights, second.Heights);
        Assert.Equal(first.WaterVertices, second.WaterVertices);
    }

    [Theory]
    [InlineData(10)]
    [InlineData(5000)]
    public void Drainage_follows_the_downhill_chain_and_accumulates_area(int count)
    {
        var start = new int[count + 1];
        var neighbors = new List<int>();
        for (var i = 0; i < count; i++)
        {
            if (i > 0) neighbors.Add(i - 1);
            if (i + 1 < count) neighbors.Add(i + 1);
            start[i + 1] = neighbors.Count;
        }
        var mesh = new Mesh
        {
            Points = Enumerable.Range(0, count).Select(i => new Point(i, 0)).ToArray(),
            Outlet = Enumerable.Range(0, count).Select(i => i == 0).ToArray(),
            Start = start, Neighbor = neighbors.ToArray(),
            Distance = Enumerable.Repeat(1.0, neighbors.Count).ToArray(),
            FaceOverDistance = Enumerable.Repeat(1.0, neighbors.Count).ToArray(),
            CellArea = Enumerable.Repeat(1.0, count).ToArray(),
        };
        var ground = Enumerable.Range(0, count).Select(i => (double)i).ToArray();

        var (receiver, area) = Erosion.Drainage(mesh, ground);

        for (var i = 0; i < count; i++)
        {
            Assert.Equal(Math.Max(0, i - 1), receiver[i]);
            Assert.Equal(count - i, area[i]);
        }
    }
}
