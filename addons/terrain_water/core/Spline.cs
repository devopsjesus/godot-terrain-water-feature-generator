#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace TerrainWater;

/// <summary>Cubic spline through points at increasing parameters.</summary>
internal static class Spline
{
    /// <param name="natural">Zero curvature at the ends; otherwise the not-a-knot condition.</param>
    public static double[] Evaluate(double[] x, double[] y, double[] at, bool natural)
    {
        var n = x.Length;
        var m = new double[n]; // second derivatives
        var h = new double[n - 1];
        for (var i = 0; i < n - 1; i++) h[i] = x[i + 1] - x[i];
        if (n == 3 && !natural)
        {
            var curvature = 2 * ((y[2] - y[1]) / h[1] - (y[1] - y[0]) / h[0]) / (h[0] + h[1]);
            Array.Fill(m, curvature);
        }
        else if (n > 2)
        {
            var size = n - 2;
            double[] lower = new double[size], diagonal = new double[size], upper = new double[size], rhs = new double[size];
            for (var i = 0; i < size; i++)
            {
                lower[i] = h[i];
                diagonal[i] = 2 * (h[i] + h[i + 1]);
                upper[i] = h[i + 1];
                rhs[i] = 6 * ((y[i + 2] - y[i + 1]) / h[i + 1] - (y[i + 1] - y[i]) / h[i]);
            }
            if (!natural)
            {
                diagonal[0] += h[0] * (h[0] + h[1]) / h[1];
                upper[0] -= h[0] * h[0] / h[1];
                double last = h[n - 2], before = h[n - 3];
                diagonal[size - 1] += last * (last + before) / before;
                lower[size - 1] -= last * last / before;
            }
            for (var i = 1; i < size; i++)
            {
                var factor = lower[i] / diagonal[i - 1];
                diagonal[i] -= factor * upper[i - 1];
                rhs[i] -= factor * rhs[i - 1];
            }
            m[size] = rhs[size - 1] / diagonal[size - 1];
            for (var i = size - 2; i >= 0; i--) m[i + 1] = (rhs[i] - upper[i] * m[i + 2]) / diagonal[i];
            if (!natural)
            {
                m[0] = ((h[0] + h[1]) * m[1] - h[0] * m[2]) / h[1];
                m[n - 1] = ((h[n - 2] + h[n - 3]) * m[n - 2] - h[n - 2] * m[n - 3]) / h[n - 3];
            }
        }

        var result = new double[at.Length];
        var k = 0;
        for (var i = 0; i < at.Length; i++)
        {
            if (at[i] < x[k]) k = 0;
            while (k < n - 2 && at[i] > x[k + 1]) k++;
            double a = (x[k + 1] - at[i]) / h[k], b = 1 - a;
            result[i] = a * y[k] + b * y[k + 1] + ((a * a * a - a) * m[k] + (b * b * b - b) * m[k + 1]) * h[k] * h[k] / 6;
        }
        return result;
    }
}
