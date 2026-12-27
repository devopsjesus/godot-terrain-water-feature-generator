namespace TerrainWater.Tests;

public class ScourTests
{
    private const double Runoff = .5;

    /// <summary>
    /// A river running east, joined at the origin by a stream coming in at an angle to it. Returns how much
    /// deeper than usual the river bed ends up at a distance downstream.
    /// </summary>
    private static double Deepening(double degrees, double sideArea, double downstream = 4)
    {
        static Reach Channel(Point from, Point to, double area, int below) => new()
        {
            Xy = Enumerable.Range(0, 101).Select(i => from + (to - from) * (i / 100.0)).ToList(),
            Area = Enumerable.Repeat(area, 101).ToArray(), Downstream = below,
        };
        var angle = degrees * Math.PI / 180;
        var reaches = new[]
        {
            Channel(new(-200, 0), new(0, 0), 20e6, 2),
            Channel(new(-200 * Math.Cos(angle), 200 * Math.Sin(angle)), new(0, 0), sideArea, 2),
            Channel(new(0, 0), new(200, 0), 20e6 + sideArea, -1),
        };
        var depths = reaches.Select(r => Rivers.ChannelWidths(r, Runoff).Depth).ToArray();
        var usual = depths[2][0];

        Rivers.Scour(reaches, depths, Runoff);

        return depths[2][(int)(downstream / 2)] - usual;
    }

    [Fact]
    public void Flows_that_collide_dig_a_pool_below_the_junction_only()
    {
        Assert.True(Deepening(60, 12e6) > .3);
        Assert.Equal(0, Deepening(60, 12e6, downstream: 100));
    }

    [Fact]
    public void The_pool_is_deeper_for_a_wider_angle_and_a_larger_stream()
    {
        Assert.True(Deepening(80, 12e6) > Deepening(40, 12e6));
        Assert.True(Deepening(60, 12e6) > Deepening(60, 2e6));
        Assert.True(Deepening(60, .2e6) < .05, "a trickle digs nothing to speak of");
    }
}
