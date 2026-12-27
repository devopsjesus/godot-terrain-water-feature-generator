#nullable enable
using System;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace TerrainWater;

/// <summary>What shapes the land. The defaults and their sources are those of <c>landscape.py</c>.</summary>
public sealed record Causes
{
    public double DomainSizeM { get; init; } = 8000;
    public double SpacingM { get; init; } = 16;
    public double Years { get; init; } = 1_500_000;
    public double StepYears { get; init; } = 5_000;
    public double UpliftMPerYear { get; init; } = 2e-4;
    public double Erodibility { get; init; } = 2e-5;
    public double AreaExponent { get; init; } = .5;
    public double RockVariation { get; init; } = .8;
    public double RockPatchM { get; init; } = 450;
    public double RockFineWeight { get; init; } = .5;
    public double InheritedReliefM { get; init; } = 60;
    public double InheritedPatchM { get; init; } = 800;
    public double DiffusivityM2PerYear { get; init; } = .045;
    public double CriticalSlope { get; init; } = .7;
    public double Tilt { get; init; } = .002;
    public double SedimentGrade { get; init; } = .009;
    public double SedimentRiverAreaM2 { get; init; } = 200_000;
    public double ValleySideSlope { get; init; } = .012;
    public double FloodRunoffM3PerSPerKm2 { get; init; } = .5;
    public double StreamAreaM2 { get; init; } = 1_000_000;
    public double MeanderWidths { get; init; } = 10;
    public double ChannelRoughness { get; init; } = .035;
    public double LandslideDamHeightM { get; init; } = 15;

    /// <summary>
    /// For generating while a player waits: a mesh twice as coarse, about seven times faster to erode.
    /// As many maps pass the realism checks; hills are a little gentler.
    /// </summary>
    public static Causes Quick { get; } = new() { SpacingM = 32 };

    private static readonly JsonSerializerOptions Json = new()
    {
        PropertyNamingPolicy = new LandscapeNames(),
        UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow,
    };

    /// <summary>
    /// Settings from a JSON object, named as in <c>landscape.py</c>. Anything left out keeps the value it has
    /// in <paramref name="baseline"/>.
    /// </summary>
    public static Causes FromJson(string json, Causes baseline)
    {
        var merged = JsonSerializer.SerializeToNode(baseline, Json)!.AsObject();
        var given = JsonNode.Parse(json) as JsonObject ?? throw new ArgumentException("Causes must be a JSON object.");
        foreach (var (name, value) in given)
        {
            if (!merged.ContainsKey(name)) throw new ArgumentException($"Unknown cause: {name}");
            merged[name] = value?.DeepClone();
        }
        var causes = merged.Deserialize<Causes>(Json)!;
        causes.Validate();
        return causes;
    }

    /// <summary>The same limits as <c>landscape.py</c>, so that a mistyped setting fails at once.</summary>
    private void Validate()
    {
        var values = JsonSerializer.SerializeToNode(this, Json)!.AsObject();
        foreach (var (name, value) in values)
            if (value!.GetValue<double>() is var number && !(double.IsFinite(number) && number >= 0))
                throw new ArgumentException($"{name} must be a finite nonnegative number.");
        foreach (var name in new[] { "spacing_m", "step_years", "erodibility", "critical_slope", "rock_patch_m",
                     "inherited_patch_m", "sediment_river_area_m2", "flood_runoff_m3_per_s_per_km2", "stream_area_m2",
                     "channel_roughness" })
            if (values[name]!.GetValue<double>() == 0) throw new ArgumentException($"{name} must be positive.");
        if (DomainSizeM < Landscape.MapSizeM + 8 * SpacingM)
            throw new ArgumentException("domain_size_m must exceed the map by 8 mesh spacings.");
    }

    private sealed class LandscapeNames : JsonNamingPolicy
    {
        public override string ConvertName(string name) => name switch
        {
            nameof(FloodRunoffM3PerSPerKm2) => "flood_runoff_m3_per_s_per_km2",
            nameof(DiffusivityM2PerYear) => "diffusivity_m2_per_year",
            _ => SnakeCaseLower.ConvertName(name),
        };
    }
}
