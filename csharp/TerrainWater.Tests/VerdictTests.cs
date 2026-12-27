using TerrainWater.Score;

namespace TerrainWater.Tests;

public class VerdictTests
{
    private static OrderedDictionary<string, double?> Values(double? relief, double? sinuosity = 1.2) =>
        new() { ["relief_m"] = relief, ["sinuosity"] = sinuosity };

    private static River Reach(double[] stage, int downstream, int start = -1, int end = -1, double x = 0,
        double width = 5) =>
        new([new(x, 0), new(x, 10)], stage, [width, width], [1, 1], downstream, start, end);

    [Fact]
    public void SetOfFiveChanceNeedsAllMustHavesAndFourPasses()
    {
        static Summary Of(int passing, int near, int broken) => Verdict.Summarize(
        [
            .. Enumerable.Repeat(new MapResult(0, true, true, [], [], 0), passing),
            .. Enumerable.Repeat(new MapResult(0, false, true, ["relief_m"], [], 0), near),
            .. Enumerable.Repeat(new MapResult(0, false, false, [], [], 0), broken),
        ]);

        Assert.Equal(1, Of(10, 0, 0).SetOfFiveChance);
        Assert.Equal(0, Of(0, 10, 0).SetOfFiveChance);
        var half = Of(5, 5, 0);
        Assert.Equal(Math.Pow(.5, 5) + 5 * Math.Pow(.5, 5), half.SetOfFiveChance, 12);
        Assert.Equal(5, Assert.Single(half.Outside).Value);
        Assert.Equal(Math.Pow(.5, 5), Of(5, 0, 5).SetOfFiveChance, 12);
    }

    [Fact]
    public void MissingAndOutOfRangeMeasurementsAreMisses()
    {
        var references = new[] { Values(50, null), Values(90) };
        Assert.Empty(Verdict.Judge(Values(90), references));
        Assert.Equal(["relief_m", "sinuosity"], Verdict.Judge(Values(91, null), references));
    }

    [Fact]
    public void AllowedMissesJudgesEachSiteAgainstTheOthers()
    {
        var references = Enumerable.Range(0, 10).Select(v => Values(v)).ToArray();
        var (allowed, misses) = Verdict.AllowedMisses(references);
        Assert.Equal([0, 0, 0, 0, 0, 0, 0, 0, 1, 1], misses); // only the two extremes fall outside
        Assert.Equal(1, allowed);
    }

    [Fact]
    public void TheMainRiverIsTheOneThroughTheLake()
    {
        var stems = Verdict.MainStem(
        [
            Reach([2, 1], 1, end: 0, x: 1),
            Reach([1, 0], -1, start: 0, x: 2, width: 6),
            Reach([1, 0], -1, x: 9, width: 30),
        ]);
        Assert.Equal([1, 2], stems.Select(s => s.Xy[0].X)); // split where it crosses the lake
    }

    [Fact]
    public void WaterChecksNeedDownhillFlowAndARiverThroughTheLake()
    {
        Assert.Equal((true, true), Verdict.CheckWater([Reach([9, 8], -1, end: 0), Reach([8, 7], -1, start: 0)]));
        Assert.Equal((false, false), Verdict.CheckWater([Reach([9, 8], 1, end: 0), Reach([8.5, 7], -1)]));
    }
}
