namespace Equipment.Simulator;

public sealed record Transition(string WaferId, string SensorId, string Edge);

public sealed class Wafer
{
    public required string Id { get; init; }
    public required int Slot { get; init; }
    /// <summary>-1 尚未進料；偶數 0..10 為 sensor S01..S06 ON；奇數為站間搬送；12 為出料。</summary>
    public int Position { get; set; } = -1;
    public double Since { get; set; }
    public bool Completed { get; set; }
}

/// <summary>
/// 片子移動規則，逐行對應 simulator/equipment.py 的 new_run／advance，
/// 由 fixtures/equipment-trace.json 對照測試確保兩邊行為一致。
/// </summary>
public sealed class LineRun
{
    public static readonly string[] Sensors = ["S01", "S02", "S03", "S04", "S05", "S06"];
    public const int Unloaded = 12;

    public required string LotId { get; init; }
    public required IReadOnlyList<Wafer> Wafers { get; init; }
    public int Tick { get; private set; }
    /// <summary>目前只有 "jam"（片子卡在 S03 不動）；null 表示正常。</summary>
    public string? Fault { get; set; }
    public double LastSeen { get; private set; }

    /// <param name="waferIds">Host 以 S2F41 WAFERIDS 指定的三個片號；未指定時依 Python 模擬器規則 {lotId}-01..03。</param>
    public static LineRun Create(string lotId, double now, IReadOnlyList<string>? waferIds = null) => new()
    {
        LotId = lotId,
        LastSeen = now,
        Wafers = Enumerable.Range(1, 3)
            .Select(n => new Wafer { Id = waferIds?[n - 1] ?? $"{lotId}-{n:00}", Slot = n, Since = now })
            .ToArray(),
    };

    public bool AllCompleted => Wafers.All(w => w.Completed);

    /// <summary>每個 tick 依出料方向（後面的片子先動）各前進一格；每站最多一片。</summary>
    public List<Transition> Advance(double now)
    {
        Tick++;
        var transitions = new List<Transition>();
        foreach (var wafer in Wafers.Reverse())
        {
            if (wafer.Completed)
                continue;
            var old = wafer.Position;
            // 依槽位錯開進料：第 n 片在 tick 3n-2 之後才進入 S01。
            if (old == -1 && Tick < wafer.Slot * 3 - 2)
                continue;
            // 卡片時，實際占用 S03 的片子保持 ON，不推測移動。
            if (Fault == "jam" && old == 4)
                continue;
            var target = old + 1;
            if (target < Unloaded && Wafers.Any(w => !ReferenceEquals(w, wafer) && !w.Completed && w.Position == target))
                continue;
            wafer.Position = target;
            wafer.Since = now;
            wafer.Completed = target >= Unloaded;
            if (old >= 0 && old % 2 == 0)
                transitions.Add(new(wafer.Id, Sensors[old / 2], "OFF"));
            if (target < Unloaded && target % 2 == 0)
                transitions.Add(new(wafer.Id, Sensors[target / 2], "ON"));
        }
        LastSeen = now;
        return transitions;
    }
}
