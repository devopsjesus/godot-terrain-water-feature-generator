namespace TerrainWater.Tests;

/// <summary>Faults that are obvious to the eye, checked on whole generated maps.</summary>
public class ShapeTests
{
    private static readonly Lazy<Landscape[]> Maps = new(() =>
        new[] { 501, 38565 }.Select(seed => Landscape.Generate(new SeededRandom(seed), Causes.Quick)).ToArray());

    [Fact]
    public void Rivers_turn_no_corners_even_where_streams_join()
    {
        foreach (var map in Maps.Value)
        {
            var rivers = map.Rivers;
            for (var i = 0; i < rivers.Count; i++)
            {
                // The river carries on into its downstream reach; side streams are free to curve in.
                var below = rivers[i].Downstream;
                var main = below >= 0 && rivers[i].EndLake < 0 && !rivers.Any(other =>
                    other.Downstream == below && other.EndLake < 0 && other.Width[^1] > rivers[i].Width[^1]);
                if (!main) continue;
                var xy = rivers[i].Xy.TakeLast(8).Concat(rivers[below].Xy.Skip(1).Take(8)).ToArray();
                var radius = Bends.MinimumRadiusWidths * rivers[i].Width[^1];
                for (var k = 1; k + 1 < xy.Length; k++)
                {
                    Point before = xy[k] - xy[k - 1], after = xy[k + 1] - xy[k];
                    var turn = Math.Acos(Math.Clamp(
                        (before.X * after.X + before.Y * after.Y) / (before.Length * after.Length), -1, 1));
                    Assert.True(turn * radius * .6 <= (before.Length + after.Length) / 2,
                        $"a corner of {turn * 180 / Math.PI:F0} degrees at ({xy[k].X:F0},{xy[k].Y:F0})");
                }
            }
        }
    }

    [Fact]
    public void Channels_never_cross()
    {
        static double Side(Point a, Point b, Point c) => (b.X - a.X) * (c.Y - a.Y) - (b.Y - a.Y) * (c.X - a.X);
        foreach (var map in Maps.Value)
        {
            var segments = map.Rivers.SelectMany((river, r) =>
                Enumerable.Range(0, river.Xy.Length - 1).Select(k => (A: river.Xy[k], B: river.Xy[k + 1], R: r, K: k)))
                .ToArray();
            var cells = Enumerable.Range(0, segments.Length)
                .ToLookup(i => ((int)(segments[i].A.X / 50), (int)(segments[i].A.Y / 50)));
            foreach (var (a, i) in segments.Select((s, i) => (s, i)))
                for (var dx = -1; dx <= 1; dx++)
                    for (var dy = -1; dy <= 1; dy++)
                        foreach (var j in cells[((int)(a.A.X / 50) + dx, (int)(a.A.Y / 50) + dy)])
                        {
                            var b = segments[j];
                            if (j <= i || (a.R == b.R && Math.Abs(a.K - b.K) <= 1)) continue;
                            Assert.False(
                                Side(a.A, a.B, b.A) * Side(a.A, a.B, b.B) < -1e-9 &&
                                Side(b.A, b.B, a.A) * Side(b.A, b.B, a.B) < -1e-9,
                                $"channels cross at ({a.A.X:F0},{a.A.Y:F0})");
                        }
        }
    }
}
