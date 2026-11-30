using System.Text.Json;
using Equipment.Simulator;

namespace Eap.Tests;

/// <summary>C# 模擬機台與 simulator/equipment.py 逐 tick 對照（fixture 由 scripts/export_equipment_trace.py 產生）。</summary>
public class LineRunParityTests
{
    public static TheoryData<string> Scenarios()
    {
        using var fixture = Load();
        var data = new TheoryData<string>();
        foreach (var scenario in fixture.RootElement.GetProperty("scenarios").EnumerateObject())
            data.Add(scenario.Name);
        return data;
    }

    private static JsonDocument Load() =>
        JsonDocument.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "fixtures", "equipment-trace.json")));

    [Theory]
    [MemberData(nameof(Scenarios))]
    public void Matches_python_simulator_tick_by_tick(string name)
    {
        using var fixture = Load();
        var scenario = fixture.RootElement.GetProperty("scenarios").GetProperty(name);
        var faults = scenario.GetProperty("faults").EnumerateObject().ToDictionary(p => int.Parse(p.Name), p => p.Value.GetString());
        var run = LineRun.Create(fixture.RootElement.GetProperty("lotId").GetString()!, 0);
        var ticks = scenario.GetProperty("ticks").EnumerateArray().ToArray();
        Assert.NotEmpty(ticks);
        foreach (var expected in ticks)
        {
            var tick = expected.GetProperty("tick").GetInt32();
            if (faults.TryGetValue(tick, out var fault))
                run.Fault = fault;
            var transitions = run.Advance(tick * 2.0);
            Assert.Equal(tick, run.Tick);
            Assert.Equal(expected.GetProperty("transitions").EnumerateArray()
                    .Select(t => new Transition(t.GetProperty("waferId").GetString()!, t.GetProperty("sensorId").GetString()!, t.GetProperty("edge").GetString()!)),
                transitions);
            Assert.Equal(expected.GetProperty("positions").EnumerateArray().Select(p => p.GetInt32()), run.Wafers.Select(w => w.Position));
            Assert.Equal(expected.GetProperty("completed").EnumerateArray().Select(p => p.GetBoolean()), run.Wafers.Select(w => w.Completed));
        }
        Assert.True(run.AllCompleted);
    }

    [Fact]
    public void At_most_one_wafer_per_position()
    {
        var run = LineRun.Create("SIM-UNIT", 0);
        for (var tick = 1; tick <= 40 && !run.AllCompleted; tick++)
        {
            run.Advance(tick);
            var occupied = run.Wafers.Where(w => !w.Completed && w.Position >= 0).Select(w => w.Position).ToArray();
            Assert.Equal(occupied.Length, occupied.Distinct().Count());
        }
        Assert.True(run.AllCompleted);
    }
}
