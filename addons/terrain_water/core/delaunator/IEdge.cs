#nullable disable

namespace TerrainWater.Delaunay
{
    public interface IEdge
    {
        IPoint P { get; }
        IPoint Q { get; }
        int Index { get; }
    }
}
