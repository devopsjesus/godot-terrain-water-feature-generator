using System.Collections.Generic;

#nullable disable

namespace TerrainWater.Delaunay
{
    public interface ITriangle
    {
        IEnumerable<IPoint> Points { get; }
        int Index { get; }
    }
}
