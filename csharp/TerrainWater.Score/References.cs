// Choosing real reference terrain and measuring it, the yardstick for generated maps.
// Data: USGS 3DEP elevation and NHDPlus HR hydrography (public domain).
// Downloads are cached under generated/references.

using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace TerrainWater.Score;

internal static class References
{
    public const double SizeM = 4000;
    public static readonly int Nodes = (int)(SizeM / Metrics.SpacingM) + 1;

    public static readonly string Root = FindRoot();
    public static readonly string RangesPath = Path.Combine(Root, "references", "hills-measured.json");
    private static readonly string SitesPath = Path.Combine(Root, "references", "hills-sites.json");
    private static readonly string Cache = Path.Combine(Root, "generated", "references");

    // Meander wavelength is about 11 channel widths in published river surveys
    // (Leopold and Wolman, 1960). Widths cannot be read from these tiles.
    private static readonly double[] WavelengthWidths = [7, 15];

    private const string Elevation =
        "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/exportImage";
    private const string Hydro = "https://hydro.nationalmap.gov/arcgis/rest/services/NHDPlus_HR/MapServer";
    private const int Albers = 5070;
    private const int PerRegion = 4;

    // Hill country with natural lakes, spread over unrelated geology (lon/lat boxes).
    private static readonly (string Name, double[] Bounds)[] Regions =
    [
        ("vermont_piedmont", [-72.60, 43.80, -72.05, 44.70]),
        ("pennsylvania_new_york", [-76.60, 41.50, -75.40, 42.20]),
        ("western_maine", [-70.90, 44.20, -69.90, 45.00]),
        ("okanogan_highlands", [-119.20, 48.40, -117.60, 48.98]),
        ("oregon_coast_range", [-124.00, 43.40, -123.30, 45.20]),
        ("california_coast_range", [-123.70, 39.00, -122.50, 41.00]),
    ];

    private static readonly HttpClient Http = new() { Timeout = TimeSpan.FromSeconds(120) };
    private static readonly JsonSerializerOptions Indented = new() { WriteIndented = true };

    private static string FindRoot()
    {
        for (var folder = new DirectoryInfo(AppContext.BaseDirectory); folder is not null; folder = folder.Parent)
            if (Directory.Exists(Path.Combine(folder.FullName, "references"))) return folder.FullName;
        throw new DirectoryNotFoundException("Cannot find the repository's references folder");
    }

    private static string Text(double value)
    {
        var text = value.ToString(CultureInfo.InvariantCulture);
        return text.Contains('.') || text.Contains('E') ? text : text + ".0";
    }

    private static string Join(IEnumerable<double> values) => string.Join(",", values.Select(Text));

    /// <summary>POST with retries, caching successful responses so interrupted runs resume.</summary>
    private static byte[] Request(string url, params (string Name, object Value)[] parameters)
    {
        static string Escape(object value) =>
            Uri.EscapeDataString(Convert.ToString(value, CultureInfo.InvariantCulture)!).Replace("%20", "+");

        var data = string.Join("&", parameters.Select(p => $"{Escape(p.Name)}={Escape(p.Value)}"));
        var key = Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(url + data)));
        var cached = Path.Combine(Cache, "http", key);
        if (File.Exists(cached)) return File.ReadAllBytes(cached);
        for (var attempt = 1; ; attempt++)
        {
            try
            {
                using var content = new StringContent(data, Encoding.UTF8, "application/x-www-form-urlencoded");
                using var response = Http.PostAsync(url, content).GetAwaiter().GetResult().EnsureSuccessStatusCode();
                var payload = response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult();
                if (payload.AsSpan().StartsWith("{\"error\":"u8))
                    throw new HttpRequestException(Encoding.UTF8.GetString(payload.AsSpan(0, Math.Min(200, payload.Length))));
                Directory.CreateDirectory(Path.GetDirectoryName(cached)!);
                File.WriteAllBytes(cached, payload);
                return payload;
            }
            catch (Exception error) when (error is HttpRequestException or TaskCanceledException && attempt < 7)
            {
                Thread.Sleep(TimeSpan.FromSeconds(5 * attempt));
            }
        }
    }

    private sealed record Feature(JsonObject Attributes, JsonObject Geometry)
    {
        public string? Name(string key) => (string?)Attributes[key];
        public double? Number(string key) => (double?)Attributes[key];

        public IEnumerable<Point[]> Lines(string key) => Geometry[key]!.AsArray().Select(line =>
            line!.AsArray().Select(p => new Point((double)p![0]!, (double)p[1]!)).ToArray());
    }

    private static List<Feature> Query(int layer, string where, double[] bounds, string fields, int inSr = Albers)
    {
        var result = JsonNode.Parse(Request($"{Hydro}/{layer}/query",
            ("f", "json"), ("where", where), ("geometry", Join(bounds)),
            ("geometryType", "esriGeometryEnvelope"), ("inSR", inSr), ("outSR", Albers),
            ("spatialRel", "esriSpatialRelIntersects"), ("outFields", fields)))!;
        if (result["error"] is { } error) throw new HttpRequestException($"Layer {layer}: {error.ToJsonString()}");
        return result["features"]!.AsArray().Select(feature => new Feature(
            new JsonObject(feature!["attributes"]!.AsObject()
                .Select(a => KeyValuePair.Create(a.Key.ToLowerInvariant(), a.Value?.DeepClone()))),
            feature["geometry"]!.AsObject())).ToList();
    }

    private static double[] Box(Point origin) => [origin.X, origin.Y, origin.X + SizeM, origin.Y + SizeM];

    /// <summary>Read the one layout the elevation service returns: uncompressed, tiled 32-bit floats.</summary>
    private static Grid ReadTiff(byte[] data)
    {
        int Short(int at) => BitConverter.ToUInt16(data, at);
        int Long(int at) => BitConverter.ToInt32(data, at);

        var tags = new Dictionary<int, int[]>();
        var directory = data is [0x49, 0x49, 42, 0, ..] ? Long(4) : throw new InvalidDataException("Not a TIFF");
        for (var i = 0; i < Short(directory); i++)
        {
            var entry = directory + 2 + 12 * i;
            int type = Short(entry + 2), count = Long(entry + 4), size = type == 3 ? 2 : 4;
            if (type is not (3 or 4)) continue;
            var start = count * size <= 4 ? entry + 8 : Long(entry + 8);
            tags[Short(entry)] = Enumerable.Range(0, count)
                .Select(n => type == 3 ? Short(start + n * size) : Long(start + n * size)).ToArray();
        }
        if (tags[258][0] != 32 || tags[259][0] != 1 || tags[339][0] != 3 || !tags.ContainsKey(324))
            throw new InvalidDataException("Unexpected elevation tile layout");
        int cols = tags[256][0], rows = tags[257][0], wide = tags[322][0], high = tags[323][0];
        var across = (cols + wide - 1) / wide;
        var grid = new Grid(rows, cols);
        for (var row = 0; row < rows; row++)
            for (var col = 0; col < cols; col++)
            {
                var offset = tags[324][row / high * across + col / wide];
                grid[row, col] = BitConverter.ToSingle(data, offset + 4 * (row % high * wide + col % wide));
            }
        return grid;
    }

    private static Grid Heights(Point origin)
    {
        const double half = Metrics.SpacingM / 2;
        var image = ReadTiff(Request(Elevation,
            ("f", "image"), ("format", "tiff"), ("pixelType", "F32"), ("bboxSR", Albers),
            ("imageSR", Albers), ("size", $"{Nodes},{Nodes}"),
            ("interpolation", "RSP_BilinearInterpolation"),
            ("bbox", Join([origin.X - half, origin.Y - half, origin.X + SizeM + half, origin.Y + SizeM + half]))));
        if (image.Rows != Nodes || image.Cols != Nodes || image.Data.Any(z => !double.IsFinite(z) || z < -500))
            throw new InvalidDataException("Elevation tile is incomplete");
        var flipped = new Grid(Nodes, Nodes);
        for (var row = 0; row < Nodes; row++)
            Array.Copy(image.Data, (Nodes - 1 - row) * Nodes, flipped.Data, row * Nodes, Nodes);
        return flipped;
    }

    private static double SignedArea(Point[] ring) =>
        ring.Zip(ring.Skip(1)).Sum(e => e.First.X * e.Second.Y - e.Second.X * e.First.Y) / 2;

    /// <summary>The cells on or inside the rings. Esri outer rings are clockwise; the others are islands.</summary>
    private static bool[] LakeMask(IEnumerable<Point[]> rings, Point origin)
    {
        var mask = new bool[Nodes * Nodes];
        foreach (var ring in rings.OrderBy(SignedArea))
        {
            var wet = SignedArea(ring) < 0;
            var corners = ring.Select(p => (
                X: (int)((p.X - origin.X) / Metrics.SpacingM), Y: (int)((p.Y - origin.Y) / Metrics.SpacingM))).ToArray();
            var top = corners.Max(c => c.Y);

            void Span(int row, int from, int to)
            {
                if (row < 0 || row >= Nodes) return;
                for (var col = Math.Max(from, 0); col <= Math.Min(to, Nodes - 1); col++) mask[row * Nodes + col] = wet;
            }

            // A scanline fill with the same rounding as the rasteriser that first measured the sites.
            for (var row = corners.Min(c => c.Y); row <= top; row++)
            {
                var crossings = new List<double>();
                for (var i = 0; i < corners.Length; i++)
                {
                    var (a, b) = (corners[i], corners[(i + 1) % corners.Length]);
                    int low = Math.Min(a.Y, b.Y), high = Math.Max(a.Y, b.Y);
                    if (row < low || row > high) continue;
                    if (low == high)
                    {
                        Span(row, Math.Min(a.X, b.X), Math.Max(a.X, b.X));
                        continue;
                    }
                    var x = a.X + (double)(row - a.Y) * (b.X - a.X) / (b.Y - a.Y);
                    crossings.Add(x);
                    // A corner between two edges counts twice, so that crossings still pair up.
                    if (row == high && row < top) crossings.Add(x);
                }
                crossings.Sort();
                for (var i = 0; i + 1 < crossings.Count; i += 2)
                    Span(row, (int)Math.Floor(crossings[i] + .5), (int)Math.Ceiling(crossings[i + 1] - .5));
            }
        }
        return mask;
    }

    private static IEnumerable<Point[]> Clip(Point[] line, Point origin)
    {
        var piece = new List<Point>();
        foreach (var p in line)
        {
            if (p.X >= origin.X && p.Y >= origin.Y && p.X <= origin.X + SizeM && p.Y <= origin.Y + SizeM)
            {
                piece.Add(p);
                continue;
            }
            if (piece.Count > 1) yield return [.. piece];
            piece.Clear();
        }
        if (piece.Count > 1) yield return [.. piece];
    }

    /// <summary>
    /// Channel pieces of the largest river in the box, excluding lake crossings, with its drainage area
    /// and NHDPlus level path.
    /// </summary>
    private static (List<Point[]> Pieces, double DrainedKm2, double? LevelPath) MainRiver(Point origin)
    {
        var lakes = Query(9, "ftype=390 AND areasqkm>0.01", Box(origin), "permanent_identifier")
            .Select(f => f.Name("permanent_identifier")).ToHashSet();
        var flows = Query(3, "ftype IN (460,558)", Box(origin),
                "levelpathi,hydroseq,totdasqkm,wbarea_permanent_identifier")
            .Where(f => f.Number("levelpathi") is not null).ToList();
        if (flows.Count == 0) return ([], 0, null);
        var largest = flows.MaxBy(f => f.Number("totdasqkm") ?? 0)!;
        var chosen = flows
            .Where(f => f.Number("levelpathi") == largest.Number("levelpathi")
                        && !lakes.Contains(f.Name("wbarea_permanent_identifier")))
            .OrderByDescending(f => f.Number("hydroseq"));
        var merged = new List<List<Point>>();
        foreach (var line in chosen.SelectMany(f => f.Lines("paths")))
        {
            if (merged.Count > 0 && Point.Distance(merged[^1][^1], line[0]) < 1) merged[^1].AddRange(line.Skip(1));
            else merged.Add([.. line]);
        }
        var pieces = merged.SelectMany(line => Clip([.. line], origin))
            .Select(piece => piece.Select(p => p - origin).ToArray()).ToList();
        return (pieces, largest.Number("totdasqkm") ?? 0, largest.Number("levelpathi"));
    }

    private sealed record Site(string Id, string? LakeName, long LakeId, Point Origin);

    private static (Grid Z, bool[] Lake, List<Point[]> River) Fetch(Site site)
    {
        var lake = Query(9, $"nhdplusid={site.LakeId}", Box(site.Origin), "nhdplusid");
        if (lake.Count != 1) throw new InvalidDataException($"{site.Id}: reference lake not found");
        return (Heights(site.Origin), LakeMask(lake[0].Lines("rings"), site.Origin), MainRiver(site.Origin).Pieces);
    }

    private static OrderedDictionary<string, double?> MeasureSite(Grid z, bool[] lake, List<Point[]> river)
    {
        var level = z.Copy();
        if (lake.Any(wet => wet))
        {
            var surface = Numeric.Median(z.Data.Where((_, i) => lake[i]).ToArray());
            for (var i = 0; i < lake.Length; i++)
                if (lake[i]) level.Data[i] = surface;
        }
        var result = Metrics.Terrain(level, lake);
        foreach (var (name, value) in Metrics.Lake(lake, z.Rows, z.Cols)) result[name] = value;
        result["sinuosity"] = Metrics.Sinuosity(river);
        return result;
    }

    /// <summary>Measure the committed sites and write their ranges.</summary>
    public static void Measure()
    {
        var sites = JsonNode.Parse(File.ReadAllText(SitesPath))!["sites"]!.AsArray()
            .Where(s => s!["excluded"] is null)
            .Select(s => new Site((string)s!["id"]!, (string?)s["lake_name"], (long)s["lake_nhdplusid"]!,
                new Point((double)s["origin_albers_m"]![0]!, (double)s["origin_albers_m"]![1]!)))
            .ToList();
        var results = new OrderedDictionary<string, OrderedDictionary<string, double?>>();
        var sheet = new StringBuilder("<!doctype html><title>Reference sites</title>\n");
        foreach (var site in sites)
        {
            var (z, lake, river) = Fetch(site);
            results[site.Id] = MeasureSite(z, lake, river);
            sheet.Append(CultureInfo.InvariantCulture,
                $"<figure style=\"display:inline-block\"><img src=\"data:image/png;base64,{Convert.ToBase64String(Picture(z, lake, river))}\">")
                .Append($"<figcaption>{site.Id}: {site.LakeName ?? "unnamed lake"}</figcaption></figure>\n");
        }
        Directory.CreateDirectory(Cache);
        File.WriteAllText(Path.Combine(Cache, "sites.html"), sheet.ToString());
        var (allowed, misses) = Verdict.AllowedMisses(results.Values.ToList());
        File.WriteAllText(RangesPath,
            JsonSerializer.Serialize(new Ranges(allowed, misses, WavelengthWidths, results), Indented) + "\n");
        Console.WriteLine($"{results.Count} sites; leave-one-out misses {string.Join(" ", misses)}; allowed {allowed}");
        foreach (var name in results.GetAt(0).Value.Keys)
        {
            var known = results.Values.Select(r => r[name]).OfType<double>().ToArray();
            Console.WriteLine(string.Create(CultureInfo.InvariantCulture,
                $"{name,-26} {known.Min(),9:F3} {Numeric.Median(known),9:F3} {known.Max(),9:F3}  n={known.Length}"));
        }
    }

    /// <summary>Pick sites by rule. Writes the committed site list; rejects are not recorded.</summary>
    public static void Select()
    {
        var sites = new JsonArray();
        var origins = new List<Point>();
        foreach (var (region, bounds) in Regions)
        {
            var lakes = Query(9, "ftype=390 AND areasqkm>=0.03 AND areasqkm<=0.8", bounds,
                "nhdplusid,areasqkm,gnis_name,permanent_identifier", inSr: 4326);
            var keys = new SeededRandom(101).Stream(region).Uniform(lakes.Count, 0, 1);
            int found = 0, tried = 0;
            foreach (var i in Enumerable.Range(0, lakes.Count).OrderBy(i => keys[i]))
            {
                if (found == PerRegion || tried == 200) break;
                tried++;
                var lake = lakes[i];
                var name = lake.Name("gnis_name") ?? "";
                if (name.Contains("Reservoir") || name.Contains("Log Pond")) continue;
                var points = lake.Lines("rings").SelectMany(r => r).ToArray();
                Point low = new(points.Min(p => p.X), points.Min(p => p.Y));
                Point high = new(points.Max(p => p.X), points.Max(p => p.Y));
                var centre = (low + high) * .5;
                Point origin = new(Math.Round(centre.X - SizeM / 2), Math.Round(centre.Y - SizeM / 2));
                double[] near = [low.X - 150, low.Y - 150, high.X + 150, high.Y + 150];
                var through = Query(3, $"wbarea_permanent_identifier='{lake.Name("permanent_identifier")}'",
                    near, "levelpathi,totdasqkm");
                if (through.Count == 0) continue;
                var crossing = through.MaxBy(f => f.Number("totdasqkm") ?? 0)!;
                if ((crossing.Number("totdasqkm") ?? 0) is < 5 or > 500) continue;
                if (Query(2, "ftype=343", near, "ftype").Count > 0 || Query(7, "ftype=343", near, "ftype").Count > 0)
                    continue;
                if (origins.Any(o => Point.Distance(origin, o) < SizeM)) continue;
                var (river, drained, path) = MainRiver(origin);
                if (path != crossing.Number("levelpathi") || drained > 500
                    || river.Sum(piece => Numeric.ArcLength(piece)[^1]) < 1500) continue;
                Grid z;
                try { z = Heights(origin); }
                catch (InvalidDataException) { continue; }
                var relief = Numeric.Percentile(z.Data, 95) - Numeric.Percentile(z.Data, 5);
                if (relief is < 50 or > 300) continue;
                found++;
                origins.Add(origin);
                sites.Add((JsonNode)new JsonObject
                {
                    ["id"] = $"{region}_{found}",
                    ["region"] = region,
                    ["origin_albers_m"] = new JsonArray(origin.X, origin.Y),
                    ["lake_nhdplusid"] = (long)lake.Number("nhdplusid")!.Value,
                    ["lake_name"] = lake.Name("gnis_name"),
                    ["main_river_drainage_km2"] = Math.Round(drained, 1),
                });
                Console.WriteLine($"{region}_{found}: {name} relief={relief:F0} m");
            }
            Console.WriteLine($"{region}: {found} of {tried} candidates, {lakes.Count} lakes");
        }
        var document = new JsonObject { ["size_m"] = SizeM, ["crs"] = "EPSG:5070", ["sites"] = sites };
        File.WriteAllText(SitesPath, document.ToJsonString(Indented) + "\n");
    }

    /// <summary>A hillshaded PNG of a site, with its lake and river, north up.</summary>
    private static byte[] Picture(Grid z, bool[] lake, List<Point[]> river)
    {
        var pixels = new byte[Nodes * Nodes * 3];
        void Paint(int row, int col, byte red, byte green, byte blue)
        {
            if (row < 0 || col < 0 || row >= Nodes || col >= Nodes) return;
            var at = ((Nodes - 1 - row) * Nodes + col) * 3;
            (pixels[at], pixels[at + 1], pixels[at + 2]) = (red, green, blue);
        }

        // Light from the north-west, 40 degrees up, with heights doubled.
        double flat = Math.Cos(40 * Math.PI / 180) * Math.Sqrt(.5), up = Math.Sin(40 * Math.PI / 180);
        for (var row = 0; row < Nodes; row++)
            for (var col = 0; col < Nodes; col++)
            {
                var east = (z[row, Math.Min(col + 1, Nodes - 1)] - z[row, Math.Max(col - 1, 0)]) / Metrics.SpacingM;
                var north = (z[Math.Min(row + 1, Nodes - 1), col] - z[Math.Max(row - 1, 0), col]) / Metrics.SpacingM;
                var light = (flat * east - flat * north + up) / Math.Sqrt(east * east + north * north + 1);
                var grey = (byte)(255 * Math.Clamp(light, 0, 1));
                if (lake[row * Nodes + col]) Paint(row, col, 0, 90, 220);
                else Paint(row, col, grey, grey, grey);
            }
        foreach (var piece in river)
            foreach (var (a, b) in piece.Zip(piece.Skip(1)))
                for (var t = 0.0; t <= 1; t += 1 / Math.Max(Point.Distance(a, b) / Metrics.SpacingM * 2, 1))
                {
                    var p = a + (b - a) * t;
                    Paint((int)(p.Y / Metrics.SpacingM), (int)(p.X / Metrics.SpacingM), 0, 190, 255);
                }
        return Png.Encode(pixels, Nodes, Nodes);
    }
}
