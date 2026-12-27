using TerrainWater.Score;

namespace TerrainWater.Tests;

public class MetricsTests
{
    private static bool[] Mask(int size, Func<double, double, bool> inside) =>
        Enumerable.Range(0, size * size).Select(i => inside(i % size, i / size)).ToArray();

    private static Grid Surface(int size, Func<double, double, double> height)
    {
        var grid = new Grid(size, size);
        for (var row = 0; row < size; row++)
            for (var col = 0; col < size; col++)
                grid[row, col] = height(col * 8.0, row * 8.0);
        return grid;
    }

    [Fact]
    public void ShorelineDevelopmentIsNearOneForACircleAndGrowsWithElongation()
    {
        var circle = Metrics.Lake(Mask(101, (x, y) => Math.Pow(x - 50, 2) + Math.Pow(y - 50, 2) <= 900), 101, 101);
        var narrow = Metrics.Lake(
            Mask(101, (x, y) => Math.Pow((x - 50) / 45, 2) + Math.Pow((y - 50) / 6, 2) <= 1), 101, 101);
        Assert.InRange(circle["shoreline_development"]!.Value, .92, 1.08);
        Assert.True(narrow["shoreline_development"] > 1.6);
        var area = Math.PI * 240 * 240 / 1e6;
        Assert.InRange(circle["lake_area_km2"]!.Value, area * .98, area * 1.02);
        Assert.Null(Metrics.Lake(new bool[81], 9, 9)["lake_area_km2"]);
    }

    [Fact]
    public void SinuosityAndWavelengthOfKnownBends()
    {
        var x = Enumerable.Range(0, 801).Select(i => i * 5.0).ToArray();
        var straight = x.Select(v => new Point(v, 100)).ToArray();
        var bends = x.Select(v => new Point(v, 100 * Math.Sin(2 * Math.PI * v / 500))).ToArray();
        Assert.InRange(Metrics.Sinuosity([straight])!.Value, .999, 1.001);
        Assert.InRange(Metrics.Sinuosity([bends])!.Value, 1.2, 1.6);
        Assert.InRange(Metrics.MeanderWavelength(bends, 40)!.Value, 475, 525);
        Assert.Null(Metrics.MeanderWavelength(straight, 40));
    }

    [Fact]
    public void TerrainMetricsSeeAnIncisedBranchingValley()
    {
        var valleys = Surface(201, (x, y) =>
        {
            var distance = Math.Abs(x - 800);
            var side = -1;
            foreach (var mouth in new[] { 200, 400, 600, 800, 1000, 1200 })
            {
                if (y >= mouth && side * (x - 800) >= 0)
                    distance = Math.Min(distance, Math.Abs(side * (x - 800) - (y - mouth)) / Math.Sqrt(2));
                side = -side;
            }
            return .2 * distance + .004 * y;
        });
        var result = Metrics.Terrain(valleys, new bool[201 * 201]);
        Assert.True(result["valley_depth_m"] > 1);
        Assert.True(result["relief_m"] > 30);
        Assert.InRange(result["junction_angle_deg"]!.Value, 35, 55);
        var flat = Metrics.Terrain(Surface(201, (_, y) => .02 * y), new bool[201 * 201]);
        Assert.True(flat["relief_m"] > 0);
        Assert.Null(flat["valley_depth_m"]);
        Assert.Null(flat["junction_angle_deg"]);
    }

    [Fact]
    public void ClosedHollowsAreCountedButLakesAreNot()
    {
        static bool Pit(double col, double row) => col is >= 40 and <= 60 && row is >= 40 and <= 60;
        var z = Surface(101, (x, y) => 100 + .05 * y - (Pit(x / 8, y / 8) ? 10 : 0));
        var share = 441.0 / (101 * 101);
        Assert.InRange(Metrics.Terrain(z, new bool[101 * 101])["undrained_share"]!.Value, share * .9, share * 1.1);
        Assert.Equal(0, Metrics.Terrain(z, Mask(101, Pit))["undrained_share"]);
    }

    [Fact]
    public void CatchmentsTouchingTheMapEdgeAreNotComplete()
    {
        var bowl = Surface(41, (x, y) => double.Hypot(x - 160, y - 160) * .1);
        for (var row = 0; row < 41; row++) bowl[row, 20] -= 3 - 3 * row / 40.0; // drains through the y=max edge
        var (_, receiver, area, complete) = Metrics.Drainage(bowl);
        Assert.True(area[20 * 41 + 20] > 0);
        Assert.True(complete[20 * 41 + 10] || complete[10 * 41 + 20]);
        Assert.False(complete[0]);
        Assert.Equal(0, receiver[0]);
    }
}
