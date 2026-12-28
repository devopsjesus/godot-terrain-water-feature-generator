#nullable enable
using System;
using System.Threading;
using System.Threading.Tasks;
using Godot;
using TerrainWater;

/// <summary>
/// A square of hill country with water, generated from a seed. Positions are metres from this node, x east and
/// y along Godot's z. Use the preview as it is, or take the heights and water mesh for your own renderer.
/// </summary>
[Tool, GlobalClass]
public partial class TerrainWaterMap : Node3D
{
    [Signal] public delegate void ProgressedEventHandler(float fraction);
    [Signal] public delegate void GeneratedEventHandler();
    [Signal] public delegate void FailedEventHandler(string message);

    [Export] public int Seed { get; set; } = 1;
    /// <summary>What the square is framed around. Not every seed has a usable lake or junction.</summary>
    [Export] public Feature Feature { get; set; } = Feature.River;
    /// <summary>Metres along each edge, a multiple of 32. Lakes look best at 416.</summary>
    [Export(PropertyHint.Range, "128,1024,32")] public int Size { get; set; } = 320;
    [Export] public TerrainWaterCauses? Settings { get; set; }
    [Export] public bool GenerateOnReady { get; set; } = true;
    /// <summary>Show plain terrain and water meshes, one vertex a metre.</summary>
    [Export] public bool BuildPreview { get; set; } = true;
    [Export] public bool BuildCollision { get; set; } = true;
    [ExportToolButton("Generate")] public Callable GenerateButton => Callable.From(Generate);

    /// <summary>For C#: refuse squares your game cannot use. Called from a background thread.</summary>
    public Func<GameWindow, bool>? Accept { get; set; }
    /// <summary>The map's data, once generated.</summary>
    public GameWindow? Window { get; private set; }

    private float[] _levels = [];
    private Node3D? _built;
    private CancellationTokenSource? _running;

    public override void _Ready()
    {
        if (GenerateOnReady && !Engine.IsEditorHint()) Generate();
    }

    public override void _ExitTree() => _running?.Cancel();

    /// <summary>Generates in the background and then emits <c>Generated</c> or <c>Failed</c>.</summary>
    public async void Generate()
    {
        if (!IsInsideTree())
        {
            GD.PushWarning("Terrain Water: add the node to the scene tree before calling Generate.");
            return;
        }
        _running?.Cancel();
        var cancel = (_running = new CancellationTokenSource()).Token;
        var (seed, size, feature, accept) = (Seed, Size, Feature, Accept);
        var causes = Settings?.ToCauses() ?? Causes.Quick;
        var progress = new Fraction();
        var work = Task.Run(() =>
        {
            var random = new SeededRandom(seed);
            var map = Landscape.Generate(random, causes, cancel, progress);
            return GameWindow.Cut(map, random, size, feature, accept: accept);
        });
        while (!work.IsCompleted)
        {
            EmitSignal(SignalName.Progressed, progress.Done);
            await ToSignal(GetTree(), SceneTree.SignalName.ProcessFrame);
            if (cancel.IsCancellationRequested || !IsInsideTree()) return;
        }
        try
        {
            var window = await work;
            if (cancel.IsCancellationRequested) return;
            Show(window);
        }
        catch (OperationCanceledException)
        {
            return;
        }
        catch (Exception error)
        {
            GD.PushError($"Terrain Water: {error.Message}");
            EmitSignal(SignalName.Failed, error.Message);
            return;
        }
        EmitSignal(SignalName.Generated);
    }

    /// <summary>Ground height in metres; zero before a map exists.</summary>
    public float HeightAt(Vector2 at)
    {
        if (Window is not { } window) return 0;
        var side = 2 * window.SizeM + 1;
        var x = Mathf.Clamp(at.X * 2, 0, side - 1.001f);
        var z = Mathf.Clamp(at.Y * 2, 0, side - 1.001f);
        int left = (int)x, top = (int)z;
        var near = Mathf.Lerp(window.Heights[top * side + left], window.Heights[top * side + left + 1], x - left);
        var far = Mathf.Lerp(window.Heights[(top + 1) * side + left], window.Heights[(top + 1) * side + left + 1], x - left);
        return Mathf.Lerp(near, far, z - top);
    }

    /// <summary>Metres of water standing here; zero on dry ground.</summary>
    public float WaterDepthAt(Vector2 at)
    {
        if (Window is not { } window || at.X < 0 || at.Y < 0 || at.X > window.SizeM || at.Y > window.SizeM) return 0;
        var level = _levels[Mathf.RoundToInt(at.Y) * (window.SizeM + 1) + Mathf.RoundToInt(at.X)];
        return float.IsNaN(level) ? 0 : Mathf.Max(0, level - HeightAt(at));
    }

    /// <summary>Heights every half metre, row by row along z, <c>2 * Size + 1</c> a side.</summary>
    public float[] GetHeights() => Window?.Heights ?? [];

    /// <summary>The heights as a one-channel float image, for terrain plugins.</summary>
    public Image? GetHeightImage()
    {
        if (Window is not { } window) return null;
        var bytes = new byte[window.Heights.Length * sizeof(float)];
        Buffer.BlockCopy(window.Heights, 0, bytes, 0, bytes.Length);
        var side = 2 * window.SizeM + 1;
        return Image.CreateFromData(side, side, false, Image.Format.Rf, bytes);
    }

    /// <summary>The water surface. Vertex colour red and green hold the flow direction, from -1..1 as 0..1.</summary>
    public ArrayMesh? GetWaterMesh() => Window is { } window ? WaterMesh(window) : null;

    /// <summary>A window's water sheet as <see cref="GetWaterMesh"/> gives it, for a game without this node.</summary>
    public static ArrayMesh WaterMesh(GameWindow window)
    {
        var values = window.WaterVertices;
        var count = values.Length / 5;
        var vertices = new Vector3[count];
        var normals = new Vector3[count];
        var colors = new Color[count];
        var uvs = new Vector2[count];
        var tangents = new float[count * 4];
        for (var i = 0; i < count; i++)
        {
            vertices[i] = new(values[5 * i], values[5 * i + 1], values[5 * i + 2]);
            normals[i] = Vector3.Up;
            colors[i] = new(values[5 * i + 3] * .5f + .5f, values[5 * i + 4] * .5f + .5f, 0);
            uvs[i] = new(vertices[i].X * .125f, vertices[i].Z * .125f);
            tangents[4 * i] = 1; // for normal-mapped water shaders
            tangents[4 * i + 3] = -1;
        }
        return Surface(vertices, normals, colors, uvs, window.WaterIndices, tangents);
    }

    private void Show(GameWindow window)
    {
        Window = window;
        var side = window.SizeM + 1;
        _levels = new float[side * side];
        Array.Fill(_levels, float.NaN);
        for (var i = 0; i < window.WaterVertices.Length; i += 5)
            _levels[(int)window.WaterVertices[i + 2] * side + (int)window.WaterVertices[i]] = window.WaterVertices[i + 1];

        _built?.QueueFree();
        // Without an owner these are never saved into the scene; they are made again from the seed.
        AddChild(_built = new Node3D { Name = "Generated" });
        if (BuildPreview)
        {
            _built.AddChild(new MeshInstance3D
            {
                Name = "Ground",
                Mesh = Ground(),
                MaterialOverride = new StandardMaterial3D { VertexColorUseAsAlbedo = true, VertexColorIsSrgb = true, Roughness = 1 },
            });
            _built.AddChild(new MeshInstance3D
            {
                Name = "Water",
                Mesh = GetWaterMesh(),
                MaterialOverride = new ShaderMaterial { Shader = GD.Load<Shader>("res://addons/terrain_water/water.gdshader") },
                CastShadow = GeometryInstance3D.ShadowCastingSetting.Off,
            });
        }
        if (BuildCollision) _built.AddChild(Collision());
    }

    private ArrayMesh Ground()
    {
        var window = Window!;
        var side = window.SizeM + 1;
        var vertices = new Vector3[side * side];
        var normals = new Vector3[side * side];
        var colors = new Color[side * side];
        var indices = new int[window.SizeM * window.SizeM * 6];
        Color grass = new(.33f, .42f, .18f), upland = new(.58f, .57f, .3f), earth = new(.47f, .39f, .27f),
            rock = new(.46f, .44f, .4f);
        for (var z = 0; z < side; z++)
            for (var x = 0; x < side; x++)
            {
                var i = z * side + x;
                var at = new Vector2(x, z);
                var height = HeightAt(at);
                vertices[i] = new(x, height, z);
                var normal = new Vector3(HeightAt(at - Vector2.Right) - HeightAt(at + Vector2.Right), 2,
                    HeightAt(at - Vector2.Down) - HeightAt(at + Vector2.Down)).Normalized();
                normals[i] = normal;
                var shore = !float.IsNaN(_levels[i]) && height < _levels[i] + .25f;
                // Higher ground is paler, so that hills read from above.
                var turf = grass.Lerp(upland, Mathf.SmoothStep(0, 27, height - window.FloodplainHeight));
                colors[i] = shore ? earth : turf.Lerp(rock, Mathf.SmoothStep(.2f, .45f, 1 - normal.Y));
            }
        var next = 0;
        for (var z = 0; z < window.SizeM; z++)
            for (var x = 0; x < window.SizeM; x++)
            {
                var i = z * side + x;
                // Clockwise seen from above, which Godot draws.
                foreach (var corner in (ReadOnlySpan<int>)[i, i + 1, i + side + 1, i, i + side + 1, i + side])
                    indices[next++] = corner;
            }
        return Surface(vertices, normals, colors, null, indices);
    }

    private StaticBody3D Collision()
    {
        var window = Window!;
        var side = window.SizeM + 1;
        var heights = new float[side * side];
        for (var z = 0; z < side; z++)
            for (var x = 0; x < side; x++)
                heights[z * side + x] = window.Heights[2 * z * (2 * window.SizeM + 1) + 2 * x];
        var body = new StaticBody3D { Name = "Collision" };
        body.AddChild(new CollisionShape3D
        {
            // The shape is centred on its node, with one metre between heights.
            Position = new(window.SizeM * .5f, 0, window.SizeM * .5f),
            Shape = new HeightMapShape3D { MapWidth = side, MapDepth = side, MapData = heights },
        });
        return body;
    }

    private static ArrayMesh Surface(Vector3[] vertices, Vector3[] normals, Color[] colors, Vector2[]? uvs, int[] indices,
        float[]? tangents = null)
    {
        using var arrays = new Godot.Collections.Array();
        arrays.Resize((int)Godot.Mesh.ArrayType.Max);
        arrays[(int)Godot.Mesh.ArrayType.Vertex] = vertices;
        arrays[(int)Godot.Mesh.ArrayType.Normal] = normals;
        arrays[(int)Godot.Mesh.ArrayType.Color] = colors;
        if (uvs != null) arrays[(int)Godot.Mesh.ArrayType.TexUV] = uvs;
        if (tangents != null) arrays[(int)Godot.Mesh.ArrayType.Tangent] = tangents;
        arrays[(int)Godot.Mesh.ArrayType.Index] = indices;
        var mesh = new ArrayMesh();
        mesh.AddSurfaceFromArrays(Godot.Mesh.PrimitiveType.Triangles, arrays);
        return mesh;
    }

    private sealed class Fraction : IProgress<double>
    {
        private float _done;
        public float Done => Volatile.Read(ref _done);
        public void Report(double value) => Volatile.Write(ref _done, (float)value);
    }
}
