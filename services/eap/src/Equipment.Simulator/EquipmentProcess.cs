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

    /// <summary>展示用故障：jam（片子卡在 S03）、measurement（S04 回報 38.0）、null 清除。</summary>
    public string? Fault
    {
        get { lock (gate) return fault; }
        set { lock (gate) fault = value; }
    }

    /// <summary>開始一批；正在加工或警報中時拒絕。回傳要送出的訊息。</summary>
    public List<SecsMessage> StartLot(string lotId, string ppid, double now)
    {
        lock (gate)
        {
            if (State.ProcessState is ProcessState.Executing or ProcessState.Paused or ProcessState.Alarm)
                throw new InvalidOperationException($"Cannot start while {State.ProcessState}");
            Run = LineRun.Create(lotId, now);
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
