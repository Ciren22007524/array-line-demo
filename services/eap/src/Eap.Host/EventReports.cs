using Eap.Contracts;
using Secs4Net;
using static Secs4Net.Item;

namespace Eap.Host;

/// <summary>
/// EAP 端定義的事件報告（GEM 動態事件報告）。機台只認得 VID 與 CEID，報告內容由 EAP 連線後以
/// S2F33／S2F35 下載，因此新增欄位只需改這裡，不必改機台程式。
/// </summary>
public static class EventReports
{
    public const uint DataId = 1;

    /// <summary>RPTID → VID。每份報告第一個變數都是 Clock，作為 equipmentTime。</summary>
    public static readonly IReadOnlyDictionary<uint, uint[]> Reports = new Dictionary<uint, uint[]>
    {
        [10] = [Svid.Clock, Svid.LotId, Dvid.WaferId, Dvid.SensorId],
        [20] = [Svid.Clock, Svid.LotId, Svid.CurrentPpid],
        [21] = [Svid.Clock, Svid.LotId],
        [30] = [Svid.Clock, Svid.LotId, Dvid.WaferId, Dvid.MeasurementValue, Dvid.MeasurementUnit],
        [40] = [Svid.Clock, Svid.ProcessState],
        [50] = [Svid.Clock, Svid.LotId, Dvid.WaferId, Dvid.DefectCount, Dvid.DefectList],
    };

    /// <summary>CEID → RPTID。</summary>
    public static readonly IReadOnlyDictionary<uint, uint[]> Links = new Dictionary<uint, uint[]>
    {
        [Ceid.WaferArrived] = [10],
        [Ceid.WaferDeparted] = [10],
        [Ceid.ProcessStarted] = [20],
        [Ceid.ProcessCompleted] = [21],
        [Ceid.MeasurementCollected] = [30],
        [Ceid.ProcessStateChanged] = [40],
        [Ceid.InspectionCompleted] = [50],
    };

    public static SecsMessage DisableAllEvents() => new(2, 37, true) { Name = "EnableDisableEventReport", SecsItem = L(Boolean(false), L()) };
    public static SecsMessage EnableAllEvents() => new(2, 37, true) { Name = "EnableDisableEventReport", SecsItem = L(Boolean(true), L()) };
    public static SecsMessage DeleteAllReports() => new(2, 33, true) { Name = "DefineReport", SecsItem = L(U4(DataId), L()) };

    public static SecsMessage DefineReports() => new(2, 33, true)
    {
        Name = "DefineReport",
        SecsItem = L(U4(DataId), L(Reports.Select(r => L(U4(r.Key), L(r.Value.Select(vid => U4(vid))))))),
    };

    public static SecsMessage LinkEvents() => new(2, 35, true)
    {
        Name = "LinkEventReport",
        SecsItem = L(U4(DataId), L(Links.Select(l => L(U4(l.Key), L(l.Value.Select(rptid => U4(rptid))))))),
    };

    /// <summary>S5F3：ALED=0x80 啟用、ALID 零長度代表全部警報。</summary>
    public static SecsMessage EnableAllAlarms() => new(5, 3, true) { Name = "EnableDisableAlarmSend", SecsItem = L(B(0x80), U4()) };
}

/// <summary>把 S6F11／S5F1 轉成 <see cref="EapEvent"/>；格式不符時拋出 <see cref="FormatException"/>。</summary>
public sealed class EventTranslator(string equipmentId, EventSequencer sequencer)
{
    public EapEvent FromEventReport(SecsMessage s6f11, DateTimeOffset receivedAt)
    {
        if (s6f11.SecsItem is not { Format: SecsFormat.List, Count: 3 } body || body[2].Format != SecsFormat.List)
            throw new FormatException("S6F11 must be <L DATAID CEID <L reports>>");
        var ceid = body[1].FirstValue<uint>();
        var values = new Dictionary<uint, Item>();
        foreach (var report in body[2].Items)
        {
            var rptid = report[0].FirstValue<uint>();
            if (!EventReports.Reports.TryGetValue(rptid, out var vids) || report[1].Count != vids.Length)
                throw new FormatException($"S6F11 report {rptid} does not match the downloaded definition");
            for (var i = 0; i < vids.Length; i++)
                values[vids[i]] = report[1][i];
        }
        string? Text(uint vid) => values.TryGetValue(vid, out var item) && item.Format == SecsFormat.ASCII ? item.GetString() : null;
        var common = sequencer.Next(equipmentId, ceid switch
        {
            Ceid.WaferArrived or Ceid.WaferDeparted => EventKind.Sensor,
            Ceid.ProcessStarted => EventKind.ProcessStarted,
            Ceid.ProcessCompleted => EventKind.ProcessCompleted,
            Ceid.MeasurementCollected => EventKind.Measurement,
            Ceid.ProcessStateChanged => EventKind.ProcessState,
            Ceid.InspectionCompleted => EventKind.Inspection,
            _ => throw new FormatException($"Unknown CEID {ceid}"),
        }, receivedAt);
        return common with
        {
            EquipmentTime = ParseClock(Text(Svid.Clock)),
            LotId = Text(Svid.LotId),
            WaferId = Text(Dvid.WaferId),
            SensorId = Text(Dvid.SensorId),
            Edge = ceid switch { Ceid.WaferArrived => "ON", Ceid.WaferDeparted => "OFF", _ => null },
            Value = values.TryGetValue(Dvid.MeasurementValue, out var value) && value.Format == SecsFormat.F4
                ? Math.Round(value.FirstValue<float>(), 3) : null,
            Unit = Text(Dvid.MeasurementUnit),
            Ppid = Text(Svid.CurrentPpid),
            ProcessState = values.TryGetValue(Svid.ProcessState, out var state) && state.Format == SecsFormat.U1
                ? ((ProcessState)state.FirstValue<byte>()).ToString().ToUpperInvariant() : null,
            Defects = ceid == Ceid.InspectionCompleted ? ParseDefects(values) : null,
            Secs = new SecsRef(6, 11, ceid),
        };
    }

    /// <summary>DefectCount 必須等於清單長度；每筆為 &lt;L[4] U2 U2 A U2&gt;。</summary>
    private static List<Defect> ParseDefects(Dictionary<uint, Item> values)
    {
        if (!values.TryGetValue(Dvid.DefectCount, out var count) || count.Format != SecsFormat.U2
            || !values.TryGetValue(Dvid.DefectList, out var list) || list.Format != SecsFormat.List
            || count.FirstValue<ushort>() != list.Count)
            throw new FormatException("InspectionCompleted requires DefectCount (U2) matching DefectList");
        return list.Items.Select(d =>
        {
            if (d is not { Format: SecsFormat.List, Count: 4 } || d[0].Format != SecsFormat.U2 || d[1].Format != SecsFormat.U2
                || d[2].Format != SecsFormat.ASCII || d[3].Format != SecsFormat.U2)
                throw new FormatException("Defect must be <L[4] <U2 x> <U2 y> <A type> <U2 size>>");
            return new Defect(d[0].FirstValue<ushort>(), d[1].FirstValue<ushort>(), d[2].GetString(), d[3].FirstValue<ushort>());
        }).ToList();
    }

    public EapEvent FromAlarm(SecsMessage s5f1, DateTimeOffset receivedAt)
    {
        if (s5f1.SecsItem is not { Format: SecsFormat.List, Count: 3 } body)
            throw new FormatException("S5F1 must be <L ALCD ALID ALTX>");
        var set = (body[0].FirstValue<byte>() & 0x80) != 0;
        return sequencer.Next(equipmentId, set ? EventKind.AlarmSet : EventKind.AlarmClear, receivedAt) with
        {
            Alid = body[1].FirstValue<uint>(),
            AlarmText = body[2].GetString(),
            Secs = new SecsRef(5, 1),
        };
    }

    /// <summary>GEM Clock 16 字元 YYYYMMDDhhmmsscc（UTC）轉 ISO-8601。</summary>
    public static string? ParseClock(string? clock) =>
        clock is { Length: 16 } && DateTime.TryParseExact(clock[..14], "yyyyMMddHHmmss", null,
            System.Globalization.DateTimeStyles.AssumeUniversal | System.Globalization.DateTimeStyles.AdjustToUniversal, out var time)
            ? new DateTimeOffset(time.AddMilliseconds(int.Parse(clock[14..]) * 10), TimeSpan.Zero).ToString("yyyy-MM-ddTHH:mm:ss.ffZ")
            : null;
}

/// <summary>
/// 事件序號：每次 EAP 啟動產生新的 epoch，seq 從 1 開始遞增。monitor 以 (epoch, seq) 判斷重複與倒退，
/// epoch 改變即代表 EAP 重新啟動。選擇 epoch 而非持久化 seq：不需磁碟狀態，也能明確辨識重啟。
/// </summary>
public sealed class EventSequencer(string? epoch = null)
{
    private long seq;
    public string Epoch { get; } = epoch ?? $"{DateTimeOffset.UtcNow:yyyyMMddTHHmmssfffZ}-{Guid.NewGuid():N}"[..27];

    public EapEvent Next(string equipmentId, string kind, DateTimeOffset receivedAt) => new()
    {
        EventId = Guid.NewGuid().ToString(),
        Epoch = Epoch,
        Seq = Interlocked.Increment(ref seq),
        EquipmentId = equipmentId,
        Kind = kind,
        ReceivedAt = receivedAt.ToString("yyyy-MM-ddTHH:mm:ss.fffZ"),
    };
}
