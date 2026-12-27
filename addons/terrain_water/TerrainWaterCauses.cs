#nullable enable
using Godot;
using TerrainWater;

/// <summary>
/// The settings worth changing, for the inspector. Each matches the cause of the same name in
/// <see cref="Causes"/>, which holds the rest and their sources. Each starts at the generator's own default,
/// so a resource left untouched changes nothing.
/// </summary>
[Tool, GlobalClass]
public partial class TerrainWaterCauses : Resource
{
    /// <summary>Raises river width and depth; rivers then bend less tightly.</summary>
    [Export(PropertyHint.Range, "0.05,3,0.05,or_greater")]
    public double FloodRunoff { get; set; } = Causes.Quick.FloodRunoffM3PerSPerKm2;
    /// <summary>The catchment, m2, a stream needs to show. Higher means fewer streams.</summary>
    [Export(PropertyHint.Range, "100000,4000000,50000,or_greater")]
    public double StreamArea { get; set; } = Causes.Quick.StreamAreaM2;
    /// <summary>How far bends travel, in channel widths. 0 leaves rivers nearly straight.</summary>
    [Export(PropertyHint.Range, "0,30,1,or_greater")]
    public double MeanderWidths { get; set; } = Causes.Quick.MeanderWidths;
    /// <summary>The tallest landslide that may dam a river to make the lake. 0 means no lake.</summary>
    [Export(PropertyHint.Range, "0,30,1,or_greater")]
    public double DamHeight { get; set; } = Causes.Quick.LandslideDamHeightM;
    /// <summary>Metres a year. Higher means higher hills.</summary>
    [Export(PropertyHint.Range, "0.00005,0.001,0.00005,or_greater")]
    public double Uplift { get; set; } = Causes.Quick.UpliftMPerYear;
    /// <summary>Higher means lower, flatter hills.</summary>
    [Export(PropertyHint.Range, "0.000005,0.0001,0.000001,or_greater")]
    public double Erodibility { get; set; } = Causes.Quick.Erodibility;
    /// <summary>Higher means more flat valley floor. 0 means none.</summary>
    [Export(PropertyHint.Range, "0,0.03,0.001,or_greater")]
    public double SedimentGrade { get; set; } = Causes.Quick.SedimentGrade;
    /// <summary>Erosion mesh spacing, m. 16 is finer and about seven times slower than 32.</summary>
    [Export(PropertyHint.Range, "16,32,8")]
    public double MeshSpacing { get; set; } = Causes.Quick.SpacingM;

    public Causes ToCauses() => Causes.Quick with
    {
        FloodRunoffM3PerSPerKm2 = FloodRunoff,
        StreamAreaM2 = StreamArea,
        MeanderWidths = MeanderWidths,
        LandslideDamHeightM = DamHeight,
        UpliftMPerYear = Uplift,
        Erodibility = Erodibility,
        SedimentGrade = SedimentGrade,
        SpacingM = MeshSpacing,
    };
}
