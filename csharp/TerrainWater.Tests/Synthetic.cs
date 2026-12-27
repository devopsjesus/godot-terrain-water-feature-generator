using TerrainWater;

namespace TerrainWater.Tests;

/// <summary>Simple synthetic ground for the model's behavior tests.</summary>
internal static class Synthetic
{
    public static Grid Ground(int rows, int cols, double spacing, Func<double, double, double> height)
    {
        var grid = new Grid(rows, cols);
        for (var row = 0; row < rows; row++)
            for (var col = 0; col < cols; col++)
                grid[row, col] = height(col * spacing, row * spacing);
        return grid;
    }

    /// <summary>A straight channel from west to east, a point every few metres.</summary>
    public static List<Point> Line(double from, double to, double y, int count) =>
        Enumerable.Range(0, count).Select(i => new Point(from + (to - from) * i / (count - 1), y)).ToList();

    public static double Length(IReadOnlyList<Point> path) =>
        path.Zip(path.Skip(1), Point.Distance).Sum();

    public static double Sinuosity(IReadOnlyList<Point> path) => Length(path) / Point.Distance(path[0], path[^1]);
}
