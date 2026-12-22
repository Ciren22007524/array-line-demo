using System.Text.Json;
using Equipment.Simulator;

namespace Eap.Tests;

/// <summary>C# 檢查結果與 simulator/inspection.py 對照（fixture 由 scripts/export_equipment_trace.py 產生）。</summary>
public class InspectionParityTests
{
    [Fact]
    public void Matches_python_inspection_for_every_fixture_case()
    {
        using var fixture = JsonDocument.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "fixtures", "inspection-defects.json")));
        var cases = fixture.RootElement.GetProperty("cases").EnumerateArray().ToArray();
        Assert.NotEmpty(cases);
        foreach (var item in cases)
        {
            var waferId = item.GetProperty("waferId").GetString()!;
            var particle = item.GetProperty("particle").GetBoolean();
            var expected = item.GetProperty("defects").EnumerateArray()
                .Select(d => (d.GetProperty("x").GetInt32(), d.GetProperty("y").GetInt32(), d.GetProperty("type").GetString()!, d.GetProperty("sizeUm").GetInt32()))
                .ToArray();
            var actual = Inspection.Inspect(waferId, particle).Select(d => (d.X, d.Y, d.Type, d.SizeUm)).ToArray();
            Assert.Equal(expected, actual);
        }
    }

    [Fact]
    public void Particle_fault_adds_a_cluster_inside_the_substrate()
    {
        var normal = Inspection.Inspect("SIM-TRACE-01");
        var burst = Inspection.Inspect("SIM-TRACE-01", particle: true);
        Assert.Equal(normal.Count + Inspection.Burst, burst.Count);
        Assert.All(burst, d => Assert.InRange(d.X, 0, Inspection.Width));
        Assert.All(burst, d => Assert.InRange(d.Y, 0, Inspection.Height));
    }
}
