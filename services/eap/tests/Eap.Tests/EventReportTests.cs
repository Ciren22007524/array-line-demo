using Eap.Contracts;
using Eap.Host;
using Equipment.Simulator;
using Secs4Net;
using static Secs4Net.Item;

namespace Eap.Tests;

/// <summary>GEM 動態事件報告、警報設定、加工事件與 EAP 端轉換（不經 socket）。</summary>
public class EventReportTests
{
    private static readonly DateTimeOffset Clock = new(2026, 11, 30, 1, 2, 3, 450, TimeSpan.Zero);

    private static byte Ack(HandlerResult result) => result.Reply!.SecsItem!.FirstValue<byte>();

    /// <summary>依 EAP 實際送出的順序設定機台。</summary>
    private static EquipmentHandler Configured()
    {
        var handler = new EquipmentHandler(new EquipmentState { Communicating = true, Clock = () => Clock });
        foreach (var message in new[]
        {
            EventReports.DisableAllEvents(), EventReports.DeleteAllReports(), EventReports.DefineReports(),
            EventReports.LinkEvents(), EventReports.EnableAllEvents(), EventReports.EnableAllAlarms(),
        })
            Assert.Equal(Eap.Contracts.Ack.Accepted, Ack(handler.Handle(message, 1, 0)));
        return handler;
    }

    [Fact]
    public void Eap_plan_is_accepted_and_stored_on_the_equipment()
    {
        var state = Configured().State;
        Assert.Equal(EventReports.Reports.Keys.Order(), state.Reports.Keys.Order());
        Assert.Equal(Ceid.All.Order(), state.EnabledEvents.Order());
        Assert.Equal(Alid.Text.Keys.Order(), state.EnabledAlarms.Order());
        Assert.Equal([10u], state.Links[Ceid.WaferArrived]);
    }

    [Fact]
    public void Report_definition_errors_use_E5_codes()
    {
        var handler = Configured();
        Assert.Equal(3, Ack(handler.Handle(new SecsMessage(2, 33, true) { SecsItem = L(U4(1), L(L(U4(10), L(U4(Svid.LotId))))) }, 2, 0)));
        Assert.Equal(4, Ack(handler.Handle(new SecsMessage(2, 33, true) { SecsItem = L(U4(1), L(L(U4(99), L(U4(9999))))) }, 3, 0)));
        Assert.Equal(2, Ack(handler.Handle(new SecsMessage(2, 33, true) { SecsItem = U4(1) }, 4, 0)));
        Assert.Equal(4, Ack(handler.Handle(new SecsMessage(2, 35, true) { SecsItem = L(U4(1), L(L(U4(999), L(U4(10))))) }, 5, 0)));
        Assert.Equal(3, Ack(handler.Handle(new SecsMessage(2, 35, true) { SecsItem = L(U4(1), L(L(U4(Ceid.WaferArrived), L(U4(10))))) }, 6, 0)));
        Assert.Equal(1, Ack(handler.Handle(new SecsMessage(2, 37, true) { SecsItem = L(Boolean(true), L(U4(999))) }, 7, 0)));

        // 刪除全部報告也會清除連結與啟用，事件就不再送出。
        Assert.Equal(0, Ack(handler.Handle(EventReports.DeleteAllReports(), 8, 0)));
        Assert.Empty(handler.State.Links);
        Assert.Null(handler.EventReport(Ceid.ProcessStarted));
        Assert.Equal(5, Ack(handler.Handle(EventReports.LinkEvents(), 9, 0)));
    }

    [Fact]
    public void Disabled_event_or_alarm_is_not_sent()
    {
        var handler = Configured();
        Assert.NotNull(handler.EventReport(Ceid.ProcessStarted));
        handler.Handle(new SecsMessage(2, 37, true) { SecsItem = L(Boolean(false), L(U4(Ceid.ProcessStarted))) }, 2, 0);
        Assert.Null(handler.EventReport(Ceid.ProcessStarted));
        Assert.NotNull(handler.EventReport(Ceid.ProcessCompleted));

        handler.Handle(new SecsMessage(5, 3, true) { SecsItem = L(B(0x00), U4(Alid.WaferJam)) }, 3, 0);
        Assert.Null(handler.AlarmReport(Alid.WaferJam, true));
        Assert.NotNull(handler.AlarmReport(Alid.StageTempSensorFail, true));
    }

    [Fact]
    public void S5F5_lists_alarms_with_current_state()
    {
        var handler = Configured();
        handler.State.ActiveAlarms.Add(Alid.WaferJam);
        var rows = handler.Handle(new SecsMessage(5, 5, true) { SecsItem = U4() }, 2, 0).Reply!.SecsItem!.Items;
        Assert.Equal(2, rows.Length);
        Assert.Equal(0x84, rows[0][0].FirstValue<byte>());
        Assert.Equal(Alid.WaferJam, rows[0][1].FirstValue<uint>());
        Assert.Equal("WAFER_JAM", rows[0][2].GetString());
        Assert.Equal(0x04, rows[1][0].FirstValue<byte>());
    }

    [Fact]
    public void Lot_produces_events_that_the_eap_translates()
    {
        var handler = Configured();
        var process = new EquipmentProcess(handler);
        var translator = new EventTranslator(EquipmentInfo.EquipmentId, new EventSequencer("test-epoch"));
        var events = new List<EapEvent>();
        void Take(List<SecsMessage> messages)
        {
            foreach (var message in messages)
                events.Add(message.S == 6 ? translator.FromEventReport(message, Clock) : translator.FromAlarm(message, Clock));
        }

        Take(process.StartLot("SIM-UNIT", "PH-DEMO-A", 0));
        Assert.Throws<InvalidOperationException>(() => process.StartLot("SIM-OTHER", "PH-DEMO-A", 0));
        for (var tick = 1; tick <= 40 && process.Run is not null; tick++)
            Take(process.Tick(tick * 2));

        Assert.Equal([EventKind.ProcessStarted, EventKind.ProcessState], events.Take(2).Select(e => e.Kind));
        Assert.Equal("PH-DEMO-A", events[0].Ppid);
        Assert.Equal("EXECUTING", events[1].ProcessState);
        Assert.Equal([EventKind.ProcessCompleted, EventKind.ProcessState], events.TakeLast(2).Select(e => e.Kind));
        Assert.Equal("IDLE", events[^1].ProcessState);
        Assert.Equal(Enumerable.Range(1, events.Count).Select(i => (long)i), events.Select(e => e.Seq));
        Assert.All(events, e => Assert.Equal("2026-11-30T01:02:03.45Z", e.EquipmentTime));

        var sensors = events.Where(e => e.Kind == EventKind.Sensor).ToArray();
        Assert.Equal(36, sensors.Length); // 3 片 × 6 站 × ON／OFF
        Assert.Equal(("SIM-UNIT-01", "S01", "ON"), (sensors[0].WaferId, sensors[0].SensorId, sensors[0].Edge));
        var measurements = events.Where(e => e.Kind == EventKind.Measurement).ToArray();
        Assert.Equal(3, measurements.Length);
        Assert.All(measurements, m => Assert.InRange(m.Value!.Value, 24.0, 25.6));
        Assert.All(measurements, m => Assert.Equal("°C", m.Unit));
        // 量測緊接在該片 S04 ON 之後。
        var s04 = events.FindIndex(e => e is { Kind: EventKind.Sensor, SensorId: "S04", Edge: "ON" });
        Assert.Equal(EventKind.Measurement, events[s04 + 1].Kind);
        Assert.Equal(events[s04].WaferId, events[s04 + 1].WaferId);
    }

    [Fact]
    public void Measurement_fault_reports_value_without_alarm()
    {
        var process = new EquipmentProcess(Configured());
        var translator = new EventTranslator(EquipmentInfo.EquipmentId, new EventSequencer("e"));
        process.StartLot("SIM-UNIT", "PH-DEMO-A", 0);
        process.Fault = "measurement";
        var messages = new List<SecsMessage>();
        for (var tick = 1; tick <= 40 && process.Run is not null; tick++)
            messages.AddRange(process.Tick(tick));
        var values = messages.Where(m => m is { S: 6 } && m.SecsItem![1].FirstValue<uint>() == Ceid.MeasurementCollected)
            .Select(m => translator.FromEventReport(m, Clock).Value).ToArray();
        Assert.Equal([38.0, 38.0, 38.0], values);
        // 超限是 FDC 的判斷：機台不送警報。
        Assert.DoesNotContain(messages, m => m.S == 5);
    }

    [Fact]
    public void Jam_sets_and_clears_WAFER_JAM_and_process_state()
    {
        var handler = Configured();
        var process = new EquipmentProcess(handler);
        var translator = new EventTranslator(EquipmentInfo.EquipmentId, new EventSequencer("e"));
        process.StartLot("SIM-UNIT", "PH-DEMO-A", 0);
        process.Fault = "jam";
        var events = new List<EapEvent>();
        for (var tick = 1; tick <= 12; tick++)
            events.AddRange(process.Tick(tick).Select(m => m.S == 6 ? translator.FromEventReport(m, Clock) : translator.FromAlarm(m, Clock)));
        var set = Assert.Single(events, e => e.Kind == EventKind.AlarmSet);
        Assert.Equal((Alid.WaferJam, "WAFER_JAM"), (set.Alid!.Value, set.AlarmText));
        Assert.Equal(ProcessState.Alarm, handler.State.ProcessState);
        Assert.Contains(events, e => e is { Kind: EventKind.ProcessState, ProcessState: "ALARM" });
        Assert.Equal(4, process.Run!.Wafers[0].Position);

        process.Fault = null;
        var cleared = process.Tick(13).Select(m => m.S == 6 ? translator.FromEventReport(m, Clock) : translator.FromAlarm(m, Clock)).ToArray();
        Assert.Equal(EventKind.AlarmClear, cleared[0].Kind);
        Assert.Contains(cleared, e => e is { Kind: EventKind.ProcessState, ProcessState: "EXECUTING" });
        Assert.Equal(ProcessState.Executing, handler.State.ProcessState);
    }

    [Fact]
    public void Translator_rejects_reports_that_do_not_match_the_definition()
    {
        var translator = new EventTranslator(EquipmentInfo.EquipmentId, new EventSequencer("e"));
        Assert.Throws<FormatException>(() => translator.FromEventReport(new SecsMessage(6, 11, true)
        {
            SecsItem = L(U4(0), U4(Ceid.ProcessStarted), L(L(U4(20), L(A("only one value"))))),
        }, Clock));
        Assert.Throws<FormatException>(() => translator.FromEventReport(new SecsMessage(6, 11, true) { SecsItem = L(U4(0)) }, Clock));
        Assert.Null(EventTranslator.ParseClock("bad"));
        Assert.Equal("2026-11-30T01:02:03.45Z", EventTranslator.ParseClock("2026113001020345"));
    }

    [Fact]
    public void Inspection_report_carries_the_defect_list_to_the_eap_event()
    {
        var handler = Configured();
        handler.State.LotId = "SIM-TRACE";
        var defects = Inspection.Inspect("SIM-TRACE-02", particle: true);
        var report = handler.EventReport(Ceid.InspectionCompleted, new Dictionary<uint, Item>
        {
            [Dvid.WaferId] = A("SIM-TRACE-02"),
            [Dvid.DefectCount] = U2((ushort)defects.Count),
            [Dvid.DefectList] = L(defects.Select(d => L(U2((ushort)d.X), U2((ushort)d.Y), A(d.Type), U2((ushort)d.SizeUm)))),
        })!;
        var translated = new EventTranslator("ARRAY-DEMO-01", new EventSequencer("e")).FromEventReport(report, Clock);
        Assert.Equal(EventKind.Inspection, translated.Kind);
        Assert.Equal("SIM-TRACE-02", translated.WaferId);
        Assert.Equal(defects, translated.Defects);
        Assert.Contains("\"defects\":[{\"x\":", translated.ToJson());
    }

    [Fact]
    public void Inspection_report_with_a_wrong_defect_count_is_rejected()
    {
        var handler = Configured();
        var report = handler.EventReport(Ceid.InspectionCompleted, new Dictionary<uint, Item>
        {
            [Dvid.WaferId] = A("W1"), [Dvid.DefectCount] = U2(2), [Dvid.DefectList] = L(L(U2(1), U2(2), A("OPEN"), U2(10))),
        })!;
        Assert.Throws<FormatException>(() => new EventTranslator("ARRAY-DEMO-01", new EventSequencer("e")).FromEventReport(report, Clock));
    }
}
