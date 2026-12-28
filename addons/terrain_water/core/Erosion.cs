#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace TerrainWater;

/// <summary>
/// Hill country carved by running water from causes only: uplift, rock and outlets. Channels follow
/// stream-power erosion (implicit scheme of Braun and Willett, 2013), hillslopes slope-limited soil
/// creep (Roering et al., 1999), and valleys then fill with sediment up to a graded slope.
/// </summary>
public static class Erosion
{
    private const double MaxSlopeRatio = .9; // keeps the creep law finite near the critical slope

    public sealed record Start(Point[] Points, double[] Ground, double[] Rock);

    /// <summary>The random starting surface and rock strength, before any erosion.</summary>
    public static Start Prepare(IRandomSource random, Causes causes)
    {
        var points = Mesh.JitteredPoints(random.Stream("mesh"), causes);
        var side = Mesh.Side(causes);

        double[] Field(string stream, double patchM)
        {
            var values = Numeric.Gaussian(
                new Grid(side, side, random.Stream(stream).Normal(side * side)), patchM / causes.SpacingM);
            var mean = values.Data.Average();
            var spread = Math.Sqrt(values.Data.Sum(v => (v - mean) * (v - mean)) / values.Data.Length);
            for (var i = 0; i < values.Data.Length; i++) values.Data[i] = (values.Data[i] - mean) / spread;
            return points.Select(p => values.Sample(p.Y / causes.SpacingM, p.X / causes.SpacingM)).ToArray();
        }

        var coarse = Field("rock", causes.RockPatchM);
        var fine = Field("fine-rock", causes.RockPatchM / 4);
        var norm = Math.Sqrt(1 + causes.RockFineWeight * causes.RockFineWeight);
        var rock = coarse.Select((v, i) => causes.Erodibility *
            Math.Exp(causes.RockVariation * (v + causes.RockFineWeight * fine[i]) / norm)).ToArray();
        var relief = Field("relief", causes.InheritedPatchM);
        var surface = random.Stream("surface").Uniform(points.Length, 0, 1);
        var ground = points.Select((p, i) =>
            causes.Tilt * p.Y + causes.InheritedReliefM * relief[i] + surface[i]).ToArray();
        return new Start(points, ground, rock);
    }

    /// <summary>Returns the ground after <see cref="Causes.Years"/> and its drainage area.</summary>
    public static (double[] Ground, double[] Area) Evolve(
        Mesh mesh, double[] ground, double[] rock, Causes causes, CancellationToken cancel = default,
        IProgress<double>? progress = null)
    {
        var z = (double[])ground.Clone();
        var count = mesh.Count;
        for (var i = 0; i < count; i++) if (mesh.Outlet[i]) z[i] = 0;

        // Largest stable explicit creep step at the steepest permitted slope.
        var stable = double.PositiveInfinity;
        for (var i = 0; i < count; i++)
        {
            double sum = 0;
            for (var k = mesh.Start[i]; k < mesh.Start[i + 1]; k++) sum += mesh.FaceOverDistance[k];
            var conductance = sum * causes.DiffusivityM2PerYear / (1 - MaxSlopeRatio * MaxSlopeRatio);
            stable = Math.Min(stable, mesh.CellArea[i] / Math.Max(conductance, 1e-30));
        }
        var substeps = Math.Max(1, (int)Math.Ceiling(causes.StepYears / stable));
        var rate = new double[count];
        for (var i = 0; i < count; i++) rate[i] = rock[i] * causes.StepYears;

        var steps = (int)Math.Round(causes.Years / causes.StepYears);
        var router = new Router(mesh);
        var creep = new Creep(mesh, causes, substeps);
        for (var step = 0; step < steps; step++)
        {
            cancel.ThrowIfCancellationRequested();
            for (var i = 0; i < count; i++)
                if (!mesh.Outlet[i]) z[i] += causes.UpliftMPerYear * causes.StepYears;
            router.Route(z, rate, causes.AreaExponent);
            creep.Run(z);
            if (z.Any(v => !double.IsFinite(v))) throw new InvalidOperationException("Landscape evolution became nonfinite.");
            progress?.Report((step + 1.0) / steps);
        }
        return (z, router.Route(z, new double[count], 0).Area);
    }

    /// <summary>Where each node drains and how much land drains through it.</summary>
    public static (int[] Receiver, double[] Area) Drainage(Mesh mesh, double[] ground)
    {
        var router = new Router(mesh);
        return router.Route((double[])ground.Clone(), new double[mesh.Count], 1);
    }

    /// <summary>The ground after valleys fill with sediment, and its drainage area.</summary>
    public static (double[] Ground, double[] Area) Deposit(Mesh mesh, double[] bedrock, double[] area, Causes causes)
    {
        if (causes.SedimentGrade == 0) return ((double[])bedrock.Clone(), area);
        var filled = (double[])bedrock.Clone();
        var seen = (bool[])mesh.Outlet.Clone();
        var queue = new PriorityQueue<int, (double, int)>();
        for (var i = 0; i < mesh.Count; i++)
            if (mesh.Outlet[i]) queue.Enqueue(i, (filled[i], i));
        while (queue.TryDequeue(out var node, out var key))
        {
            var level = key.Item1;
            for (var k = mesh.Start[node]; k < mesh.Start[node + 1]; k++)
            {
                var other = mesh.Neighbor[k];
                if (seen[other]) continue;
                seen[other] = true;
                var slope = area[other] >= causes.SedimentRiverAreaM2
                    ? causes.SedimentGrade * Math.Pow(area[other] / 1e6, -.5)
                    : causes.ValleySideSlope;
                filled[other] = Math.Max(bedrock[other], level + Math.Max(slope * mesh.Distance[k], 1e-9));
                queue.Enqueue(other, (filled[other], other));
            }
        }
        return (filled, Drainage(mesh, filled).Area);
    }

    /// <summary>Fills hollows, routes water downhill and erodes channels.</summary>
    private sealed class Router(Mesh mesh)
    {
        private readonly double[] _filled = new double[mesh.Count];
        private readonly bool[] _seen = new bool[mesh.Count];
        private readonly int[] _order = new int[mesh.Count];
        private readonly int[] _receiver = new int[mesh.Count];
        private readonly double[] _reach = new double[mesh.Count];
        private readonly Heap _open = new(mesh.Count);
        private readonly int[] _raised = new int[mesh.Count];

        public (int[] Receiver, double[] Area) Route(double[] z, double[] rate, double exponent)
        {
            var count = mesh.Count;
            Array.Copy(z, _filled, count);
            Array.Copy(mesh.Outlet, _seen, count);
            var ordered = 0;
            for (var i = 0; i < count; i++)
                if (mesh.Outlet[i]) _open.Push(_filled[i], i);

            // Priority flood. Nodes raised out of a hollow are found in level order, so they can wait in a
            // plain queue instead of the heap (Barnes, Lehman and Mulla, 2014).
            int head = 0, tail = 0;
            while (_open.Count > 0 || head < tail)
            {
                int node;
                if (head < tail && (_open.Count == 0 || _filled[_raised[head]] < _open.TopKey)) node = _raised[head++];
                else node = _open.Pop();
                var level = _filled[node];
                _order[ordered++] = node;
                for (var k = mesh.Start[node]; k < mesh.Start[node + 1]; k++)
                {
                    var other = mesh.Neighbor[k];
                    if (_seen[other]) continue;
                    _seen[other] = true;
                    // A nanometre keeps every computed slope above zero.
                    if (_filled[other] <= level + 1e-9)
                    {
                        _filled[other] = level + 1e-9;
                        _raised[tail++] = other;
                    }
                    else _open.Push(_filled[other], other);
                }
            }

            var size = Math.Max(2000, count / (8 * Environment.ProcessorCount));
            var chunks = (count + size - 1) / size;
            void Receivers(int first, int end)
            {
                for (var node = first; node < end; node++)
                {
                    _receiver[node] = node;
                    _reach[node] = 1;
                    if (mesh.Outlet[node]) continue;
                    double steepest = 0;
                    for (var k = mesh.Start[node]; k < mesh.Start[node + 1]; k++)
                    {
                        var other = mesh.Neighbor[k];
                        var slope = (_filled[node] - _filled[other]) / mesh.Distance[k];
                        if (slope <= steepest) continue;
                        steepest = slope;
                        _receiver[node] = other;
                        _reach[node] = mesh.Distance[k];
                    }
                }
            }
            if (chunks <= 1 || Environment.ProcessorCount == 1) Receivers(0, count);
            else Parallel.For(0, chunks, chunk => Receivers(chunk * size, Math.Min((chunk + 1) * size, count)));

            var area = (double[])mesh.CellArea.Clone();
            for (var i = ordered - 1; i >= 0; i--)
            {
                var node = _order[i];
                if (_receiver[node] != node) area[_receiver[node]] += area[node];
            }
            for (var i = 0; i < ordered; i++)
            {
                var node = _order[i];
                var below = _receiver[node];
                if (below == node || z[below] >= z[node] || rate[node] == 0) continue;
                var drained = exponent == .5 ? Math.Sqrt(area[node]) : Math.Pow(area[node], exponent);
                var factor = rate[node] * drained / _reach[node];
                z[node] = (z[node] + factor * z[below]) / (1 + factor);
            }
            return (_receiver, area);
        }
    }

    /// <summary>A binary min-heap of nodes by height.</summary>
    private sealed class Heap(int capacity)
    {
        private readonly double[] _keys = new double[capacity];
        private readonly int[] _nodes = new int[capacity];

        public int Count { get; private set; }
        public double TopKey => _keys[0];

        // Heap operations dominate priority flooding.
        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.AggressiveInlining)]
        public void Push(double key, int node)
        {
            var i = Count++;
            while (i > 0)
            {
                var parent = (i - 1) / 2;
                if (_keys[parent] <= key) break;
                (_keys[i], _nodes[i]) = (_keys[parent], _nodes[parent]);
                i = parent;
            }
            (_keys[i], _nodes[i]) = (key, node);
        }

        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.AggressiveInlining)]
        public int Pop()
        {
            var top = _nodes[0];
            var key = _keys[--Count];
            var node = _nodes[Count];
            var i = 0;
            while (2 * i + 1 < Count)
            {
                var child = 2 * i + 1;
                if (child + 1 < Count && _keys[child + 1] < _keys[child]) child++;
                if (_keys[child] >= key) break;
                (_keys[i], _nodes[i]) = (_keys[child], _nodes[child]);
                i = child;
            }
            (_keys[i], _nodes[i]) = (key, node);
            return top;
        }
    }

    /// <summary>Soil creep, the costliest step, spread over the processor's cores.</summary>
    private sealed class Creep
    {
        private readonly Mesh _mesh;
        private readonly int _substeps;
        private readonly double[] _next, _conductance, _inverseRun, _gain;

        public Creep(Mesh mesh, Causes causes, int substeps)
        {
            _mesh = mesh;
            _substeps = substeps;
            _next = new double[mesh.Count];
            _conductance = mesh.FaceOverDistance.Select(f => causes.DiffusivityM2PerYear * f).ToArray();
            _inverseRun = mesh.Distance.Select(d => 1 / (d * causes.CriticalSlope)).ToArray();
            var step = causes.StepYears / substeps;
            _gain = mesh.CellArea.Select((a, i) => mesh.Outlet[i] ? 0 : step / a).ToArray();
        }

        public void Run(double[] z)
        {
            var count = _mesh.Count;
            // Many small chunks, so that fast cores are not left waiting for slow ones.
            var size = Math.Max(2000, count / (8 * Environment.ProcessorCount));
            var chunks = (count + size - 1) / size;
            double[] from = z, to = _next;
            for (var sub = 0; sub < _substeps; sub++)
            {
                double[] read = from, write = to;
                Parallel.For(0, chunks, chunk =>
                {
                    int[] start = _mesh.Start, neighbor = _mesh.Neighbor;
                    for (int node = chunk * size, end = Math.Min(node + size, count); node < end; node++)
                    {
                        double change = 0, here = read[node];
                        for (var k = start[node]; k < start[node + 1]; k++)
                        {
                            var difference = read[neighbor[k]] - here;
                            var ratio = difference * _inverseRun[k];
                            var steep = Math.Min(ratio * ratio, MaxSlopeRatio * MaxSlopeRatio);
                            change += _conductance[k] * difference / (1 - steep);
                        }
                        write[node] = here + _gain[node] * change;
                    }
                });
                (from, to) = (to, from);
            }
            if (!ReferenceEquals(from, z)) Array.Copy(from, z, count);
        }
    }
}
