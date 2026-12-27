using System.Collections.Generic;

#nullable disable

namespace TerrainWater.Delaunay
{
    public interface IVoronoiCell
    {
        IPoint[] Points { get; }
        int Index { get; }
    }
}
