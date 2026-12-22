using Eap.Contracts;
using Secs4Net;
using static Secs4Net.Item;

namespace Equipment.Simulator;

/// <summary>機台目前狀態；只描述機台自己知道的事，不包含 FDC 門檻或 MES 資訊。</summary>
public sealed class EquipmentState
{
    /// <summary>HSMS 收訊與加工 tick 在不同執行緒，修改狀態一律持有此鎖。</summary>
    public Lock Sync { get; } = new();

    /// <summary>GEM 通訊狀態：收到 S1F13 並回 COMMACK=0 後才為 true，斷線即重設。</summary>
    public bool Communicating { get; set; }
    public ControlState ControlState { get; set; } = ControlState.EquipmentOffline;
    public ProcessState ProcessState { get; set; } = ProcessState.Idle;
    public string CurrentPpid { get; set; } = "";
    public string LotId { get; set; } = "";
    /// <summary>展示用載台溫度（°C），不代表任何真實製程參數。</summary>
    public float StageTemperature { get; set; } = 23.5f;
    /// <summary>機台時鐘；測試可替換。</summary>
    public Func<DateTimeOffset> Clock { get; set; } = () => DateTimeOffset.UtcNow;

    /// <summary>Host 以 S2F33 定義的報告：RPTID → VID 清單。機台端不寫死任何報告。</summary>
    public Dictionary<uint, uint[]> Reports { get; } = [];
    /// <summary>Host 以 S2F35 連結的事件：CEID → RPTID 清單。</summary>
    public Dictionary<uint, uint[]> Links { get; } = [];
    /// <summary>Host 以 S2F37 啟用的事件。</summary>
    public HashSet<uint> EnabledEvents { get; } = [];
    /// <summary>Host 以 S5F3 啟用回報的警報。</summary>
    public HashSet<uint> EnabledAlarms { get; } = [];
    /// <summary>目前發生中的警報。</summary>
    public HashSet<uint> ActiveAlarms { get; } = [];
    /// <summary>暫存中的訊息數（SVID 1007），由 EquipmentServer 維護。</summary>
    public int SpoolActual { get; set; }
    /// <summary>這次暫存期間累計暫存數（SVID 1008），暫存清空後歸零。</summary>
    public int SpoolTotal { get; set; }
    /// <summary>正在補送暫存訊息；此時再收到 S6F23 回 RSDA=1。</summary>
    public bool SpoolTransmitting { get; set; }
    /// <summary>機台上保存的配方：PPID → 內容。</summary>
    public Dictionary<string, string> Recipes { get; } = Simulator.Recipes.Defaults();
}

/// <summary>S6F23 接受後要由 EquipmentServer 執行的暫存動作。</summary>
public enum SpoolAction { Transmit, Purge }

/// <summary>
/// 處理結果：Reply 為直接回覆的次要訊息；S9 為另外送出的 S9Fx 錯誤通知；After 為回覆後要送出的事件；
/// Spool 為回覆後要執行的暫存動作。
/// </summary>
public sealed record HandlerResult(SecsMessage? Reply, SecsMessage? S9, string Outcome, List<SecsMessage>? After = null,
    SpoolAction? Spool = null);

/// <summary>
/// 機台端的訊息處理，與 socket 分離以便單元測試。
/// 支援 S1F1／F3／F13／F17、S2F33／F35／F37、S5F3／F5、S6F23、S7F3／F5／F19；未建立通訊前除 S1F13 外一律回 SxF0；
/// 不認得的 stream 送 S9F3、不認得的 function 送 S9F5。
/// </summary>
public sealed class EquipmentHandler(EquipmentState state)
{
    private static readonly Dictionary<byte, byte[]> Supported = new()
    {
        [1] = [1, 3, 13, 17],
        [2] = [33, 35, 37, 41],
        [5] = [3, 5],
        [6] = [23],
        [7] = [3, 5, 19],
    };

    /// <summary>機台認得的變數：狀態變數與事件資料變數。</summary>
    public static readonly HashSet<uint> KnownVariables =
        [.. Svid.All, Svid.Clock, Svid.SpoolCountActual, Svid.SpoolCountTotal, Dvid.WaferId, Dvid.SensorId, Dvid.MeasurementValue, Dvid.MeasurementUnit,
         Dvid.DefectCount, Dvid.DefectList];

    public EquipmentState State { get; } = state;

    /// <summary>S2F41 遠端指令由加工模組處理（需要改變加工狀態）。</summary>
    public Func<SecsMessage, HandlerResult>? HostCommand { get; set; }

    public HandlerResult Handle(SecsMessage primary, int systemBytes, ushort deviceId)
    {
        if (!Supported.TryGetValue(primary.S, out var functions))
            return new(null, S9(3, primary, systemBytes, deviceId), "S9F3 unrecognized stream");
        if (!functions.Contains(primary.F))
            return new(null, S9(5, primary, systemBytes, deviceId), "S9F5 unrecognized function");
        if (!State.Communicating && !(primary.S == 1 && primary.F == 13))
            return new(primary.ReplyExpected ? new SecsMessage(primary.S, 0, false) { Name = "Abort" } : null, null,
                "SxF0 communication not established");

        return (primary.S, primary.F) switch
        {
            (1, 1) => new(new SecsMessage(1, 2, false) { Name = "OnLineData", SecsItem = L(A(EquipmentInfo.ModelName), A(EquipmentInfo.SoftwareRevision)) }, null, "S1F2"),
            (1, 3) => new(StatusData(primary), null, "S1F4"),
            (1, 13) => EstablishCommunication(),
            (1, 17) => RequestOnline(),
            (2, 33) => DefineReports(primary),
            (2, 35) => LinkEvents(primary),
            (2, 37) => EnableEvents(primary),
            (2, 41) => HostCommand?.Invoke(primary) ?? Ack(2, 42, "HostCommandAcknowledge", HcAck.InvalidCommand, "S2F42 HCACK=1"),
            (5, 3) => EnableAlarms(primary),
            (5, 5) => ListAlarms(primary),
            (6, 23) => RequestSpooledData(primary, systemBytes, deviceId),
            (7, 3) => ReceiveProcessProgram(primary, systemBytes, deviceId),
            (7, 19) => new(new SecsMessage(7, 20, false)
            {
                Name = "CurrentEPPDData", SecsItem = L(State.Recipes.Keys.Order().Select(ppid => A(ppid))),
            }, null, $"S7F20 {State.Recipes.Count} recipes"),
            _ => ProcessProgram(primary),
        };
    }

    /// <summary>
    /// S6F23 &lt;U1 RSDC&gt;：0 補送、1 清除。RSDA：0 接受、1 正在補送稍後再試、2 沒有暫存資料。
    /// 格式錯誤送 S9F7。補送或清除在回覆 S6F24 之後由 EquipmentServer 執行。
    /// </summary>
    private HandlerResult RequestSpooledData(SecsMessage primary, int systemBytes, ushort deviceId)
    {
        if (primary.SecsItem is not { Format: SecsFormat.U1, Count: 1 } item || item.FirstValue<byte>() is not (Rsdc.Transmit or Rsdc.Purge))
            return new(null, S9(7, primary, systemBytes, deviceId), "S9F7 illegal RSDC");
        var rsdc = item.FirstValue<byte>();
        SecsMessage Reply(byte rsda) => new(6, 24, false) { Name = "RequestSpooledDataAcknowledge", SecsItem = B(rsda) };
        if (State.SpoolTransmitting)
            return new(Reply(Rsda.Busy), null, "S6F24 RSDA=1 transmitting");
        if (State.SpoolActual == 0)
            return new(Reply(Rsda.NoSpoolData), null, "S6F24 RSDA=2 no spooled data");
        var action = rsdc == Rsdc.Transmit ? SpoolAction.Transmit : SpoolAction.Purge;
        if (action == SpoolAction.Transmit)
            State.SpoolTransmitting = true;
        return new(Reply(Rsda.Ok), null, $"S6F24 RSDA=0 {action.ToString().ToLowerInvariant()} {State.SpoolActual}", Spool: action);
    }

    private HandlerResult EstablishCommunication()
    {
        State.Communicating = true;
        return new(new SecsMessage(1, 14, false)
        {
            Name = "EstablishCommunicationsRequestAcknowledge",
            SecsItem = L(B(CommAck.Accepted), L(A(EquipmentInfo.ModelName), A(EquipmentInfo.SoftwareRevision))),
        }, null, "S1F14 COMMACK=0");
    }

    private HandlerResult RequestOnline()
    {
        var ack = State.ControlState == ControlState.OnlineRemote ? OnlineAck.AlreadyOnline : OnlineAck.Accepted;
        State.ControlState = ControlState.OnlineRemote;
        return new(new SecsMessage(1, 18, false) { Name = "OnLineAcknowledge", SecsItem = B(ack) }, null, $"S1F18 ONLACK={ack}");
    }

    /// <summary>S1F3：空清單代表全部 SVID；不認得的 SVID 依 GEM 回零長度項目。</summary>
    private SecsMessage StatusData(SecsMessage request)
    {
        var requested = request.SecsItem is { Format: SecsFormat.List, Count: > 0 } list
            ? list.Items.Select(item => item.FirstValue<uint>()).ToArray()
            : Svid.All;
        return new SecsMessage(1, 4, false) { Name = "SelectedEquipmentStatusData", SecsItem = L(requested.Select(id => Value(id))) };
    }

    /// <summary>變數目前的值；事件資料變數由呼叫端在事件發生時提供。</summary>
    public Item Value(uint vid, IReadOnlyDictionary<uint, Item>? data = null) => vid switch
    {
        Svid.ControlState => U1((byte)State.ControlState),
        Svid.ProcessState => U1((byte)State.ProcessState),
        Svid.CurrentPpid => A(State.CurrentPpid),
        Svid.StageTemperature => F4(State.StageTemperature),
        Svid.LotId => A(State.LotId),
        Svid.Clock => A(State.Clock().ToString("yyyyMMddHHmmssff")),
        Svid.SpoolCountActual => U4((uint)State.SpoolActual),
        Svid.SpoolCountTotal => U4((uint)State.SpoolTotal),
        _ when data is not null && data.TryGetValue(vid, out var item) => item,
        _ => L(),
    };

    /// <summary>
    /// S2F33 <L DATAID <L <L RPTID <L VID...>>...>>。
    /// 報告清單為空時刪除全部報告與連結；某個 RPTID 的 VID 清單為空時刪除該報告。
    /// DRACK：0 接受、2 格式錯誤、3 RPTID 已定義、4 VID 不存在。整筆檢查通過才套用。
    /// </summary>
    private HandlerResult DefineReports(SecsMessage message)
    {
        if (message.SecsItem is not { Format: SecsFormat.List, Count: 2 } body || body[1].Format != SecsFormat.List)
            return Ack(2, 34, "DefineReportAcknowledge", 2, "S2F34 DRACK=2 invalid format");
        var reports = body[1].Items;
        if (reports.Length == 0)
        {
            State.Reports.Clear();
            State.Links.Clear();
            State.EnabledEvents.Clear();
            return Ack(2, 34, "DefineReportAcknowledge", global::Eap.Contracts.Ack.Accepted, "S2F34 DRACK=0 deleted all reports");
        }
        var parsed = new List<(uint Rptid, uint[] Vids)>();
        foreach (var report in reports)
        {
            if (report is not { Format: SecsFormat.List, Count: 2 })
                return Ack(2, 34, "DefineReportAcknowledge", 2, "S2F34 DRACK=2 invalid format");
            var rptid = report[0].FirstValue<uint>();
            var vids = report[1].Items.Select(item => item.FirstValue<uint>()).ToArray();
            if (vids.Length > 0 && State.Reports.ContainsKey(rptid))
                return Ack(2, 34, "DefineReportAcknowledge", 3, $"S2F34 DRACK=3 RPTID {rptid} already defined");
            if (vids.FirstOrDefault(vid => !KnownVariables.Contains(vid)) is var unknown and not 0)
                return Ack(2, 34, "DefineReportAcknowledge", 4, $"S2F34 DRACK=4 unknown VID {unknown}");
            parsed.Add((rptid, vids));
        }
        foreach (var (rptid, vids) in parsed)
        {
            if (vids.Length == 0)
            {
                State.Reports.Remove(rptid);
                foreach (var ceid in State.Links.Keys.ToArray())
                    State.Links[ceid] = State.Links[ceid].Where(id => id != rptid).ToArray();
            }
            else
            {
                State.Reports[rptid] = vids;
            }
        }
        return Ack(2, 34, "DefineReportAcknowledge", global::Eap.Contracts.Ack.Accepted, $"S2F34 DRACK=0 reports {string.Join(',', parsed.Select(p => p.Rptid))}");
    }

    /// <summary>
    /// S2F35 <L DATAID <L <L CEID <L RPTID...>>...>>。
    /// LRACK：0 接受、2 格式錯誤、3 CEID 已連結、4 CEID 不存在、5 RPTID 未定義。RPTID 清單為空時解除該事件的連結。
    /// </summary>
    private HandlerResult LinkEvents(SecsMessage message)
    {
        if (message.SecsItem is not { Format: SecsFormat.List, Count: 2 } body || body[1].Format != SecsFormat.List)
            return Ack(2, 36, "LinkEventReportAcknowledge", 2, "S2F36 LRACK=2 invalid format");
        var parsed = new List<(uint Ceid, uint[] Rptids)>();
        foreach (var link in body[1].Items)
        {
            if (link is not { Format: SecsFormat.List, Count: 2 })
                return Ack(2, 36, "LinkEventReportAcknowledge", 2, "S2F36 LRACK=2 invalid format");
            var ceid = link[0].FirstValue<uint>();
            var rptids = link[1].Items.Select(item => item.FirstValue<uint>()).ToArray();
            if (!Ceid.All.Contains(ceid))
                return Ack(2, 36, "LinkEventReportAcknowledge", 4, $"S2F36 LRACK=4 unknown CEID {ceid}");
            if (rptids.Length > 0 && State.Links.TryGetValue(ceid, out var existing) && existing.Length > 0)
                return Ack(2, 36, "LinkEventReportAcknowledge", 3, $"S2F36 LRACK=3 CEID {ceid} already linked");
            if (rptids.FirstOrDefault(id => !State.Reports.ContainsKey(id)) is var missing and not 0)
                return Ack(2, 36, "LinkEventReportAcknowledge", 5, $"S2F36 LRACK=5 RPTID {missing} not defined");
            parsed.Add((ceid, rptids));
        }
        foreach (var (ceid, rptids) in parsed)
            State.Links[ceid] = rptids;
        return Ack(2, 36, "LinkEventReportAcknowledge", global::Eap.Contracts.Ack.Accepted, $"S2F36 LRACK=0 events {string.Join(',', parsed.Select(p => p.Ceid))}");
    }

    /// <summary>S2F37 <L CEED <L CEID...>>；CEID 清單為空代表全部事件。ERACK：0 接受、1 有 CEID 不存在。</summary>
    private HandlerResult EnableEvents(SecsMessage message)
    {
        if (message.SecsItem is not { Format: SecsFormat.List, Count: 2 } body || body[0].Format != SecsFormat.Boolean)
            return Ack(2, 38, "EnableDisableEventReportAcknowledge", 1, "S2F38 ERACK=1 invalid format");
        var enable = body[0].FirstValue<bool>();
        var ceids = body[1].Count == 0 ? Ceid.All : body[1].Items.Select(item => item.FirstValue<uint>()).ToArray();
        if (ceids.FirstOrDefault(id => !Ceid.All.Contains(id)) is var unknown and not 0)
            return Ack(2, 38, "EnableDisableEventReportAcknowledge", 1, $"S2F38 ERACK=1 unknown CEID {unknown}");
        foreach (var ceid in ceids)
            if (enable) State.EnabledEvents.Add(ceid); else State.EnabledEvents.Remove(ceid);
        return Ack(2, 38, "EnableDisableEventReportAcknowledge", global::Eap.Contracts.Ack.Accepted, $"S2F38 ERACK=0 {(enable ? "enabled" : "disabled")} {ceids.Length}");
    }

    /// <summary>S5F3 <L ALED ALID>；ALED bit 8 為 1 表示啟用，ALID 為零長度代表全部警報。</summary>
    private HandlerResult EnableAlarms(SecsMessage message)
    {
        if (message.SecsItem is not { Format: SecsFormat.List, Count: 2 } body)
            return Ack(5, 4, "EnableDisableAlarmAcknowledge", 1, "S5F4 ACKC5=1 invalid format");
        var enable = (body[0].FirstValue<byte>() & 0x80) != 0;
        var alids = body[1].Count == 0 ? Alid.Text.Keys.ToArray() : [body[1].FirstValue<uint>()];
        if (alids.Any(id => !Alid.Text.ContainsKey(id)))
            return Ack(5, 4, "EnableDisableAlarmAcknowledge", 1, "S5F4 ACKC5=1 unknown ALID");
        foreach (var alid in alids)
            if (enable) State.EnabledAlarms.Add(alid); else State.EnabledAlarms.Remove(alid);
        return Ack(5, 4, "EnableDisableAlarmAcknowledge", global::Eap.Contracts.Ack.Accepted, $"S5F4 ACKC5=0 {(enable ? "enabled" : "disabled")} {alids.Length}");
    }

    /// <summary>S5F5 <U4 ALID...>；零長度代表全部。S5F6 每筆回 <L ALCD ALID ALTX>。</summary>
    private HandlerResult ListAlarms(SecsMessage message)
    {
        var alids = message.SecsItem is { Count: > 0 } item && item.Format == SecsFormat.U4
            ? item.GetMemory<uint>().ToArray()
            : Alid.Text.Keys.ToArray();
        var rows = alids.Where(Alid.Text.ContainsKey)
            .Select(alid => L(B(AlarmCode(alid, State.ActiveAlarms.Contains(alid))), U4(alid), A(Alid.Text[alid])));
        return new(new SecsMessage(5, 6, false) { Name = "ListAlarmData", SecsItem = L(rows) }, null, "S5F6");
    }

    /// <summary>S7F5 <A PPID> → S7F6 <L <A PPID> <A PPBODY>>；配方不存在時回零長度清單。</summary>
    /// <summary>
    /// S7F3 &lt;L PPID PPBODY&gt;：覆寫機台上既有的配方。ACKC7：0 接受、1 該配方正在加工（不允許覆寫）、
    /// 2 內容長度不合（1–4096 字元）、4 PPID 不存在（機台不接受新增配方）。格式錯誤送 S9F7。
    /// </summary>
    private HandlerResult ReceiveProcessProgram(SecsMessage message, int systemBytes, ushort deviceId)
    {
        if (message.SecsItem is not { Format: SecsFormat.List, Count: 2 } body
            || body[0].Format != SecsFormat.ASCII || body[1].Format != SecsFormat.ASCII)
            return new(null, S9(7, message, systemBytes, deviceId), "S9F7 illegal process program");
        var (ppid, program) = (body[0].GetString(), body[1].GetString());
        byte ackc7 = !State.Recipes.ContainsKey(ppid) ? AckC7.PpidNotFound
            : program.Length is 0 or > 4096 ? AckC7.LengthError
            : State.CurrentPpid == ppid && State.ProcessState is ProcessState.Executing or ProcessState.Paused ? AckC7.PermissionNotGranted
            : global::Eap.Contracts.Ack.Accepted;
        if (ackc7 == global::Eap.Contracts.Ack.Accepted)
            State.Recipes[ppid] = program;
        return Ack(7, 4, "ProcessProgramAcknowledge", ackc7, $"S7F4 ACKC7={ackc7} {ppid}");
    }

    private HandlerResult ProcessProgram(SecsMessage message)
    {
        var ppid = message.SecsItem is { Format: SecsFormat.ASCII } item ? item.GetString() : "";
        return State.Recipes.TryGetValue(ppid, out var body)
            ? new(new SecsMessage(7, 6, false) { Name = "ProcessProgramData", SecsItem = L(A(ppid), A(body)) }, null, $"S7F6 {ppid}")
            : new(new SecsMessage(7, 6, false) { Name = "ProcessProgramData", SecsItem = L() }, null, $"S7F6 {ppid} not found");
    }

    /// <summary>ALCD：bit 8 為 1 表示警報發生；低位元為類別，這裡固定 4（Equipment safety 以外的一般警示）。</summary>
    public static byte AlarmCode(uint alid, bool set) => (byte)((set ? 0x80 : 0) | 0x04);

    /// <summary>事件已啟用且有連結報告時產生 S6F11；否則回 null（不送）。</summary>
    public SecsMessage? EventReport(uint ceid, IReadOnlyDictionary<uint, Item>? data = null)
    {
        if (!State.EnabledEvents.Contains(ceid) || !State.Links.TryGetValue(ceid, out var rptids))
            return null;
        return new SecsMessage(6, 11, true)
        {
            Name = "EventReportSend",
            SecsItem = L(U4(0), U4(ceid), L(rptids.Where(State.Reports.ContainsKey)
                .Select(rptid => L(U4(rptid), L(State.Reports[rptid].Select(vid => Value(vid, data))))))),
        };
    }

    /// <summary>警報已啟用回報時產生 S5F1 <L ALCD ALID ALTX>；否則回 null。</summary>
    public SecsMessage? AlarmReport(uint alid, bool set)
    {
        if (!State.EnabledAlarms.Contains(alid))
            return null;
        return new SecsMessage(5, 1, true)
        {
            Name = "AlarmReportSend",
            SecsItem = L(B(AlarmCode(alid, set)), U4(alid), A(Alid.Text[alid])),
        };
    }

    private static HandlerResult Ack(byte stream, byte function, string name, byte code, string outcome) =>
        new(new SecsMessage(stream, function, false) { Name = name, SecsItem = B(code) }, null, outcome);

    /// <summary>S9Fx 帶回原訊息的 10 bytes 標頭（MHEAD），host 依其中的 SystemBytes 對應原交易。</summary>
    public static SecsMessage S9(byte function, SecsMessage primary, int systemBytes, ushort deviceId)
    {
        var header = new byte[10];
        header[0] = (byte)(deviceId >> 8);
        header[1] = (byte)deviceId;
        header[2] = (byte)(primary.S | (primary.ReplyExpected ? 0x80 : 0));
        header[3] = primary.F;
        header[6] = (byte)(systemBytes >> 24);
        header[7] = (byte)(systemBytes >> 16);
        header[8] = (byte)(systemBytes >> 8);
        header[9] = (byte)systemBytes;
        return new SecsMessage(9, function, false)
        {
            Name = function == 3 ? "UnrecognizedStreamType" : "UnrecognizedFunctionType",
            SecsItem = B(header),
        };
    }
}
