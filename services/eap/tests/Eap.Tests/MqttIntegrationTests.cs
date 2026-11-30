using System.Collections.Concurrent;
using System.Net;
using System.Net.Sockets;
using System.Text.Json;
using Eap.Contracts;
using Eap.Host;
using Equipment.Simulator;
using MQTTnet;
using MQTTnet.Server;

namespace Eap.Tests;

/// <summary>模擬機台 ⇄ HSMS ⇄ EAP → MQTT broker（同一 process 內的 MQTTnet server）→ 訂閱端。</summary>
public sealed class MqttIntegrationTests : IAsyncLifetime
{
    private static readonly TimeSpan Wait = TimeSpan.FromSeconds(20);
    private readonly int hsmsPort = FreePort();
    private readonly int mqttPort = FreePort();
    private readonly SecsLog eapLog = new("eap", TextWriter.Null, capture: true);
    private readonly SecsLog equipmentLog = new("equipment", TextWriter.Null);
    private readonly CancellationTokenSource stopping = new();
    private readonly ConcurrentQueue<(string Topic, string Payload, bool Retain)> received = new();
    private MqttServer broker = null!;
    private IMqttClient subscriber = null!;
    private EquipmentServer equipment = null!;
    private MqttEventSink sink = null!;
    private EventSequencer sequencer = null!;
    private Task running = Task.CompletedTask;

    private static int FreePort()
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var value = ((IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        return value;
    }

    public async Task InitializeAsync()
    {
        broker = new MqttServerFactory().CreateMqttServer(new MqttServerOptionsBuilder()
            .WithDefaultEndpoint().WithDefaultEndpointBoundIPAddress(IPAddress.Loopback).WithDefaultEndpointBoundIPV6Address(IPAddress.None).WithDefaultEndpointPort(mqttPort).Build());
        await broker.StartAsync();
        subscriber = new MqttClientFactory().CreateMqttClient();
        subscriber.ApplicationMessageReceivedAsync += e =>
        {
            received.Enqueue((e.ApplicationMessage.Topic, e.ApplicationMessage.ConvertPayloadToString(), e.ApplicationMessage.Retain));
            return Task.CompletedTask;
        };
        await subscriber.ConnectAsync(new MqttClientOptionsBuilder().WithTcpServer("127.0.0.1", mqttPort).WithClientId("test-subscriber").Build());
        await subscriber.SubscribeAsync(new MqttClientSubscribeOptionsBuilder().WithTopicFilter("array/#").Build());

        equipment = new EquipmentServer(hsmsPort, equipmentLog, "127.0.0.1", tick: TimeSpan.FromMilliseconds(50));
        equipment.Start();
        sequencer = new EventSequencer();
        sink = new MqttEventSink("127.0.0.1", mqttPort, EquipmentInfo.EquipmentId, sequencer.Epoch, eapLog);
        var link = new EquipmentLink(new EapOptions
        {
            EquipmentHost = "127.0.0.1", EquipmentPort = hsmsPort, HeartbeatInterval = TimeSpan.FromMilliseconds(200),
            ReconnectInitial = TimeSpan.FromMilliseconds(100), ReconnectMax = TimeSpan.FromMilliseconds(400),
        }, eapLog, sink, sequencer);
        running = Task.Run(() => link.RunAsync(stopping.Token));
        await link.WaitOnlineAsync().WaitAsync(Wait);
    }

    private JsonElement[] Events() => received.Where(m => m.Topic == $"array/{EquipmentInfo.EquipmentId}/events")
        .Select(m => JsonDocument.Parse(m.Payload).RootElement).ToArray();

    private static async Task Until(Func<bool> condition, string what)
    {
        var deadline = DateTime.UtcNow + Wait;
        while (!condition())
        {
            if (DateTime.UtcNow > deadline)
                throw new TimeoutException(what);
            await Task.Delay(50);
        }
    }

    [Fact]
    public async Task Lot_events_arrive_on_mqtt_in_order_with_epoch_and_seq()
    {
        await Until(() => received.Any(m => m.Topic.EndsWith("/status")), "status published");
        var status = JsonDocument.Parse(received.First(m => m.Topic.EndsWith("/status")).Payload).RootElement;
        Assert.Equal("ONLINE", status.GetProperty("state").GetString());
        Assert.Equal(sequencer.Epoch, status.GetProperty("epoch").GetString());

        await equipment.StartLotAsync("SIM-MQTT", "PH-DEMO-A");
        await Until(() => Events().Any(e => e.GetProperty("kind").GetString() == EventKind.ProcessCompleted), "lot completed");

        var events = Events();
        Assert.Equal(EventKind.Connection, events[0].GetProperty("kind").GetString());
        Assert.True(events[0].GetProperty("connected").GetBoolean());
        var seqs = events.Select(e => e.GetProperty("seq").GetInt64()).ToArray();
        Assert.Equal(seqs.Order(), seqs);
        Assert.Equal(seqs.Length, seqs.Distinct().Count());
        Assert.All(events, e => Assert.Equal(sequencer.Epoch, e.GetProperty("epoch").GetString()));
        Assert.Equal(events.Length, events.Select(e => e.GetProperty("eventId").GetString()).Distinct().Count());

        var lot = events.Where(e => e.TryGetProperty("lotId", out var id) && id.GetString() == "SIM-MQTT").ToArray();
        Assert.Equal(EventKind.ProcessStarted, lot[0].GetProperty("kind").GetString());
        Assert.Equal(36, lot.Count(e => e.GetProperty("kind").GetString() == EventKind.Sensor));
        Assert.Equal(3, lot.Count(e => e.GetProperty("kind").GetString() == EventKind.Measurement));
        var sensor = lot.First(e => e.GetProperty("kind").GetString() == EventKind.Sensor);
        Assert.Equal(6, sensor.GetProperty("secs").GetProperty("stream").GetInt32());
        Assert.Equal(Ceid.WaferArrived, sensor.GetProperty("secs").GetProperty("ceid").GetUInt32());
        Assert.True(sensor.TryGetProperty("equipmentTime", out _));
        Assert.Contains(events, e => e.GetProperty("kind").GetString() == EventKind.Heartbeat);
    }

    [Fact]
    public async Task Jam_alarm_and_graceful_offline()
    {
        await equipment.StartLotAsync("SIM-JAM", "PH-DEMO-A");
        equipment.Process.Fault = "jam";
        await Until(() => Events().Any(e => e.GetProperty("kind").GetString() == EventKind.AlarmSet), "alarm set");
        var alarm = Events().First(e => e.GetProperty("kind").GetString() == EventKind.AlarmSet);
        Assert.Equal("WAFER_JAM", alarm.GetProperty("alarmText").GetString());
        Assert.Equal(5, alarm.GetProperty("secs").GetProperty("stream").GetInt32());
        equipment.Process.Fault = null;
        await Until(() => Events().Any(e => e.GetProperty("kind").GetString() == EventKind.AlarmClear), "alarm clear");

        await stopping.CancelAsync();
        await running.WaitAsync(Wait);
        await sink.DisposeAsync();
        await Until(() => received.Any(m => m.Topic.EndsWith("/status") && m.Payload.Contains("OFFLINE")), "OFFLINE status");
        // 停止前的 CONNECTION 斷線事件也有送出。
        Assert.Contains(Events(), e => e.GetProperty("kind").GetString() == EventKind.Connection && !e.GetProperty("connected").GetBoolean());
    }

    public async Task DisposeAsync()
    {
        await stopping.CancelAsync();
        await running.WaitAsync(Wait);
        await sink.DisposeAsync();
        await equipment.DisposeAsync();
        await subscriber.DisconnectAsync();
        subscriber.Dispose();
        await broker.StopAsync();
        broker.Dispose();
        stopping.Dispose();
    }
}
