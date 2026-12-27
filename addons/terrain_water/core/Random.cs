#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace TerrainWater;

/// <summary>Independent random streams. Everything random in a map comes from one of these.</summary>
public interface IRandomSource
{
    /// <param name="stream">Which use this is, so that one does not disturb another.</param>
    IRandomStream Stream(string stream);
}

public interface IRandomStream
{
    double[] Normal(int count);
    double[] Uniform(int count, double low, double high);
}

/// <summary>
/// Seeded streams, so that a seed always makes the same map on a given platform. Elsewhere the last digits
/// of the maths library may differ, which erosion can amplify.
/// </summary>
public sealed class SeededRandom(int seed) : IRandomSource
{
    public IRandomStream Stream(string stream)
    {
        var state = 1469598103934665603UL;
        foreach (var c in stream) state = (state ^ c) * 1099511628211UL;
        return new Generator(state ^ ((ulong)(uint)seed * 0x9E3779B97F4A7C15UL));
    }

    private sealed class Generator(ulong state) : IRandomStream
    {
        private ulong Next()
        {
            // SplitMix64 (Steele, Lea and Flood, 2014).
            var z = state += 0x9E3779B97F4A7C15UL;
            z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9UL;
            z = (z ^ (z >> 27)) * 0x94D049BB133111EBUL;
            return z ^ (z >> 31);
        }

        private double Unit() => (Next() >> 11) * (1.0 / (1UL << 53));

        public double[] Uniform(int count, double low, double high)
        {
            var result = new double[count];
            for (var i = 0; i < count; i++) result[i] = low + (high - low) * Unit();
            return result;
        }

        public double[] Normal(int count)
        {
            var result = new double[count];
            for (var i = 0; i < count; i += 2)
            {
                var radius = Math.Sqrt(-2 * Math.Log(1 - Unit()));
                var angle = 2 * Math.PI * Unit();
                result[i] = radius * Math.Cos(angle);
                if (i + 1 < count) result[i + 1] = radius * Math.Sin(angle);
            }
            return result;
        }
    }
}
