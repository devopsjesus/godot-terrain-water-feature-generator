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
}
