using Eap.Contracts;
using Secs4Net;
using static Secs4Net.Item;

namespace Equipment.Simulator;

/// <summary>
/// 機台加工：開始一批後每個 tick 依 <see cref="LineRun"/> 移動片子，並依 GEM 設定產生要送出的 S6F11／S5F1。
/// 機台只回報 sensor、量測值與自己的警報（卡片），不判斷量測是否超限，那是 FDC 的工作。
/// </summary>
public sealed class EquipmentProcess(EquipmentHandler handler)
{
    private string? fault;
    private Lock gate => handler.State.Sync;

    public LineRun? Run { get; private set; }
    private EquipmentState State => handler.State;

    /// <summary>展示用故障：jam（片子卡在 S03）、measurement（S04 回報 38.0）、particle（S05 檢查到集中微粒）、null 清除。</summary>
    public string? Fault
    {
        get { lock (gate) return fault; }
        set { lock (gate) fault = value; }
    }

    public EquipmentProcess(EquipmentHandler handler, Func<double> clock) : this(handler)
    {
        handler.HostCommand = message => HostCommand(message, clock());
    }

    /// <summary>
    /// S2F41 <L <A RCMD> <L <L <A CPNAME> CPVAL>...>>，回 S2F42 <L <B HCACK> <L <L <A CPNAME> <B CPACK>>...>>。
    /// 狀態機：START 只在 IDLE；EXECUTING 收到 START 回 5、PAUSED／ALARM 回 2。
    /// PAUSE 只在 EXECUTING（已 PAUSED 回 5）；RESUME 只在 PAUSED（已 EXECUTING 回 5）。
    /// </summary>
    public HandlerResult HostCommand(SecsMessage message, double now)
    {
        lock (gate)
        {
            if (message.SecsItem is not { Format: SecsFormat.List, Count: 2 } body || body[0].Format != SecsFormat.ASCII
                || body[1].Format != SecsFormat.List)
                return Reply(HcAck.InvalidParameter, [], "invalid format");
            var rcmd = body[0].GetString();
            var parameters = body[1].Items.Where(p => p is { Format: SecsFormat.List, Count: 2 } && p[0].Format == SecsFormat.ASCII)
                .ToDictionary(p => p[0].GetString(), p => p[1]);
            switch (rcmd)
            {
                case Rcmd.Start:
                    var errors = new List<(string, byte)>();
                    string? Text(string name)
                    {
                        if (!parameters.TryGetValue(name, out var value)) { errors.Add((name, CpAck.NameDoesNotExist)); return null; }
                        if (value.Format != SecsFormat.ASCII || value.GetString().Length is 0 or > 64) { errors.Add((name, CpAck.IllegalValue)); return null; }
                        return value.GetString();
                    }
                    var lotId = Text("LOTID");
                    var ppid = Text("PPID");
                    string[]? waferIds = null;
                    if (!parameters.TryGetValue("WAFERIDS", out var wafers)) errors.Add(("WAFERIDS", CpAck.NameDoesNotExist));
                    else if (wafers.Format != SecsFormat.List || wafers.Count != 3 || wafers.Items.Any(w => w.Format != SecsFormat.ASCII))
                        errors.Add(("WAFERIDS", CpAck.IllegalFormat));
                    else waferIds = wafers.Items.Select(w => w.GetString()).ToArray();
                    if (errors.Count > 0)
                        return Reply(HcAck.InvalidParameter, errors, "invalid START parameters");
                    if (State.ProcessState == ProcessState.Executing)
                        return Reply(HcAck.AlreadyInState, [], "already executing");
                    if (State.ProcessState is ProcessState.Paused or ProcessState.Alarm)
                        return Reply(HcAck.CannotPerformNow, [], $"cannot start while {State.ProcessState}");
                    if (!State.Recipes.ContainsKey(ppid!))
                        return Reply(HcAck.NoSuchObject, [("PPID", CpAck.IllegalValue)], $"recipe {ppid} not found");
                    return Reply(HcAck.Ok, [], $"START {lotId}", StartLot(lotId!, ppid!, now, waferIds));
                case Rcmd.Pause:
                    if (State.ProcessState == ProcessState.Paused)
                        return Reply(HcAck.AlreadyInState, [], "already paused");
                    if (State.ProcessState != ProcessState.Executing)
                        return Reply(HcAck.CannotPerformNow, [], $"cannot pause while {State.ProcessState}");
                    return Reply(HcAck.Ok, [], "PAUSE", Sent(ChangeState(ProcessState.Paused)));
                case Rcmd.Resume:
                    if (State.ProcessState == ProcessState.Executing)
                        return Reply(HcAck.AlreadyInState, [], "already executing");
                    if (State.ProcessState != ProcessState.Paused)
                        return Reply(HcAck.CannotPerformNow, [], $"cannot resume while {State.ProcessState}");
                    return Reply(HcAck.Ok, [], "RESUME", Sent(ChangeState(ProcessState.Executing)));
                default:
                    return Reply(HcAck.InvalidCommand, [], $"unknown RCMD {rcmd}");
            }
        }
    }

    private static HandlerResult Reply(byte hcack, List<(string Name, byte Code)> errors, string outcome, List<SecsMessage>? after = null) =>
        new(new SecsMessage(2, 42, false)
        {
            Name = "HostCommandAcknowledge",
            SecsItem = L(B(hcack), L(errors.Select(e => L(A(e.Name), B(e.Code))))),
        }, null, $"S2F42 HCACK={hcack} {outcome}", after);

    /// <summary>開始一批；正在加工或警報中時拒絕。回傳要送出的訊息。</summary>
    public List<SecsMessage> StartLot(string lotId, string ppid, double now, IReadOnlyList<string>? waferIds = null)
    {
        lock (gate)
        {
            if (State.ProcessState is ProcessState.Executing or ProcessState.Paused or ProcessState.Alarm)
                throw new InvalidOperationException($"Cannot start while {State.ProcessState}");
            Run = LineRun.Create(lotId, now, waferIds);
            State.LotId = lotId;
            State.CurrentPpid = ppid;
            var messages = new List<SecsMessage?> { handler.EventReport(Ceid.ProcessStarted) };
            messages.AddRange(ChangeState(ProcessState.Executing));
            return Sent(messages);
        }
    }

    /// <summary>每個 tick 的機台動作；只有 Executing／Alarm 狀態才移動。</summary>
    public List<SecsMessage> Tick(double now)
    {
        lock (gate)
        {
            var messages = new List<SecsMessage?>();
            if (Run is null || State.ProcessState is not (ProcessState.Executing or ProcessState.Alarm))
                return [];
            Run.Fault = fault == "jam" ? "jam" : null;
            UpdateJamAlarm(messages);
            foreach (var transition in Run.Advance(now))
            {
                var data = new Dictionary<uint, Item> { [Dvid.WaferId] = A(transition.WaferId), [Dvid.SensorId] = A(transition.SensorId) };
                messages.Add(handler.EventReport(transition.Edge == "ON" ? Ceid.WaferArrived : Ceid.WaferDeparted, data));
                if (transition is { SensorId: "S04", Edge: "ON" })
                {
                    // 與 simulator/equipment.py 搭配 services/fdc/monitor.py 的展示量測值相同。
                    var value = fault == "measurement" ? 38.0f : 24.0f + Run.Tick % 5 * 0.4f;
                    messages.Add(handler.EventReport(Ceid.MeasurementCollected, new Dictionary<uint, Item>
                    {
                        [Dvid.WaferId] = A(transition.WaferId), [Dvid.MeasurementValue] = F4(value), [Dvid.MeasurementUnit] = A("°C"),
                    }));
                }
                if (transition is { SensorId: "S05", Edge: "ON" })
                {
                    // 與 simulator/inspection.py 相同的展示缺陷；particle 故障時加上一群集中的微粒。
                    var defects = Inspection.Inspect(transition.WaferId, fault == "particle");
                    messages.Add(handler.EventReport(Ceid.InspectionCompleted, new Dictionary<uint, Item>
                    {
                        [Dvid.WaferId] = A(transition.WaferId),
                        [Dvid.DefectCount] = U2((ushort)defects.Count),
                        [Dvid.DefectList] = L(defects.Select(d => L(U2((ushort)d.X), U2((ushort)d.Y), A(d.Type), U2((ushort)d.SizeUm)))),
                    }));
                }
            }
            UpdateJamAlarm(messages);
            if (Run.AllCompleted)
            {
                messages.Add(handler.EventReport(Ceid.ProcessCompleted));
                messages.AddRange(ChangeState(ProcessState.Idle));
                State.LotId = "";
                Run = null;
            }
            return Sent(messages);
        }
    }

    /// <summary>有片子停在 S03 且故障為 jam 時發出 WAFER_JAM；故障解除後清除並回到 Executing。</summary>
    private void UpdateJamAlarm(List<SecsMessage?> messages)
    {
        var jammed = Run is not null && fault == "jam" && Run.Wafers.Any(w => !w.Completed && w.Position == 4);
        var active = State.ActiveAlarms.Contains(Alid.WaferJam);
        if (jammed && !active)
        {
            State.ActiveAlarms.Add(Alid.WaferJam);
            messages.Add(handler.AlarmReport(Alid.WaferJam, set: true));
            messages.AddRange(ChangeState(ProcessState.Alarm));
        }
        else if (!jammed && active)
        {
            State.ActiveAlarms.Remove(Alid.WaferJam);
            messages.Add(handler.AlarmReport(Alid.WaferJam, set: false));
            messages.AddRange(ChangeState(ProcessState.Executing));
        }
    }

    private List<SecsMessage?> ChangeState(ProcessState next)
    {
        if (State.ProcessState == next)
            return [];
        State.ProcessState = next;
        return [handler.EventReport(Ceid.ProcessStateChanged)];
    }

    private static List<SecsMessage> Sent(List<SecsMessage?> messages) => messages.OfType<SecsMessage>().ToList();
}
