using System.Text.Json;
using System.Collections.Concurrent;
using System.Net;
using System.Net.Http.Json;
using System.Net.Sockets;
using Eap.Contracts;
using Eap.Host;
using Equipment.Simulator;
using Secs4Net;
using static Secs4Net.Item;

namespace Eap.Tests;

/// <summary>S2F41 狀態機與 HCACK（不經 socket）。</summary>
public class HostCommandTests
{
    private static (EquipmentProcess Process, EquipmentHandler Handler) Create()
    {
        var handler = new EquipmentHandler(new EquipmentState { Communicating = true });
        return (new EquipmentProcess(handler, () => 0), handler);
    }

    private static SecsMessage Command(string rcmd, Item? parameters = null) =>
        new(2, 41, true) { SecsItem = L(A(rcmd), parameters ?? L()) };

    private static SecsMessage Start(string lotId = "SIM-CMD", string ppid = "PH-DEMO-A") => Command(Rcmd.Start, L(
        L(A("LOTID"), A(lotId)), L(A("PPID"), A(ppid)), L(A("WAFERIDS"), L(A($"{lotId}-01"), A($"{lotId}-02"), A($"{lotId}-03")))));

    private static byte Hcack(HandlerResult result) => result.Reply!.SecsItem![0].FirstValue<byte>();

    [Fact]
    public void State_machine_returns_hcack_codes()
    {
        var (process, handler) = Create();
        Assert.Equal(HcAck.CannotPerformNow, Hcack(handler.Handle(Command(Rcmd.Pause), 1, 0)));
        Assert.Equal(HcAck.CannotPerformNow, Hcack(handler.Handle(Command(Rcmd.Resume), 2, 0)));
        var started = handler.Handle(Start(), 3, 0);
        Assert.Equal(HcAck.Ok, Hcack(started));
        Assert.NotNull(started.After); // 未啟用事件時沒有要送的 S6F11
        Assert.Equal(["SIM-CMD-01", "SIM-CMD-02", "SIM-CMD-03"], process.Run!.Wafers.Select(w => w.Id));
        Assert.Equal(HcAck.AlreadyInState, Hcack(handler.Handle(Start(), 4, 0)));
        Assert.Equal(HcAck.Ok, Hcack(handler.Handle(Command(Rcmd.Pause), 5, 0)));
        Assert.Equal(ProcessState.Paused, handler.State.ProcessState);
        Assert.Equal(HcAck.AlreadyInState, Hcack(handler.Handle(Command(Rcmd.Pause), 6, 0)));
        Assert.Equal(HcAck.CannotPerformNow, Hcack(handler.Handle(Start(), 7, 0)));
        // 暫停中不移動。
        var positions = process.Run.Wafers.Select(w => w.Position).ToArray();
        process.Tick(1);
        Assert.Equal(positions, process.Run.Wafers.Select(w => w.Position));
        Assert.Equal(HcAck.Ok, Hcack(handler.Handle(Command(Rcmd.Resume), 8, 0)));
        Assert.Equal(HcAck.AlreadyInState, Hcack(handler.Handle(Command(Rcmd.Resume), 9, 0)));
        Assert.Equal(HcAck.InvalidCommand, Hcack(handler.Handle(Command("STOP"), 10, 0)));
    }

    [Fact]
    public void Start_rejected_in_alarm_with_bad_parameters_or_unknown_recipe()
    {
        var (process, handler) = Create();
        var missing = handler.Handle(Command(Rcmd.Start, L(L(A("LOTID"), A("SIM-X")))), 1, 0);
        Assert.Equal(HcAck.InvalidParameter, Hcack(missing));
        var cpacks = missing.Reply!.SecsItem![1].Items.ToDictionary(p => p[0].GetString(), p => p[1].FirstValue<byte>());
        Assert.Equal(CpAck.NameDoesNotExist, cpacks["PPID"]);
        Assert.Equal(CpAck.NameDoesNotExist, cpacks["WAFERIDS"]);
        Assert.Equal(HcAck.NoSuchObject, Hcack(handler.Handle(Start(ppid: "PH-UNKNOWN"), 2, 0)));

        handler.State.ProcessState = ProcessState.Alarm;
        Assert.Equal(HcAck.CannotPerformNow, Hcack(handler.Handle(Start(), 3, 0)));
        Assert.Null(process.Run);
    }

    [Fact]
    public void Golden_checksums_match_the_untampered_recipes()
    {
        foreach (var (ppid, body) in Recipes.Defaults())
            Assert.Equal(RecipeStore.Baseline[ppid], body);
        Assert.Equal("4ce374b20c9244406b887d79e0b04e2e996bd4b080d80c69461c55ad3ea6f99a", RecipeStore.Hash(RecipeStore.Baseline["PH-DEMO-A"]));
        Assert.NotEqual(RecipeStore.Hash(RecipeStore.Baseline["PH-DEMO-A"]), RecipeStore.Hash(Recipes.Tampered(Recipes.Defaults()["PH-DEMO-A"])));
    }
}

public sealed class MemorySink : IEventSink
{
    public ConcurrentQueue<EapEvent> Events { get; } = new();
    public void Publish(EapEvent value) => Events.Enqueue(value);
    public ValueTask DisposeAsync() => ValueTask.CompletedTask;
}

/// <summary>EAP 指令路徑（真實 HSMS 與 HTTP）：RMS、HCACK、斷線、spool 補送、token 驗證。</summary>
public sealed class CommandIntegrationTests : IAsyncLifetime
{
    private static readonly TimeSpan Wait = TimeSpan.FromSeconds(20);
    private const string Token = "test-eap-service-token-at-least-32-characters";
    private readonly int hsmsPort = FreePort();
    private readonly int httpPort = FreePort();
    private readonly SecsLog log = new("test", TextWriter.Null);
    private readonly CancellationTokenSource stopping = new();
    private readonly MemorySink sink = new();
    private EquipmentServer equipment = null!;
    private EquipmentLink link = null!;
    private CommandService commands = null!;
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
        equipment = new EquipmentServer(hsmsPort, log, "127.0.0.1", tick: TimeSpan.FromMilliseconds(50));
        equipment.Start();
        var sequencer = new EventSequencer();
        link = new EquipmentLink(new EapOptions
        {
            EquipmentHost = "127.0.0.1", EquipmentPort = hsmsPort, HeartbeatInterval = TimeSpan.FromMilliseconds(200),
            ReconnectInitial = TimeSpan.FromMilliseconds(100), ReconnectMax = TimeSpan.FromMilliseconds(400),
        }, log, sink, sequencer);
        commands = new CommandService(link, sink, sequencer, log, new RecipeStore());
        running = Task.Run(() => link.RunAsync(stopping.Token));
        await link.WaitOnlineAsync().WaitAsync(Wait);
    }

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

    private static LotPlan Lot(string id, string ppid = "PH-DEMO-A") => new(id, ppid, [$"{id}-01", $"{id}-02", $"{id}-03"]);

    [Fact]
    public async Task Start_passes_rms_then_runs_the_lot_and_rejects_duplicate_start()
    {
        Assert.Equal(200, commands.RegisterLot(Lot("SIM-OK")).Status);
        var result = await commands.ExecuteAsync(Rcmd.Start, "SIM-OK", default);
        Assert.Equal((200, HcAck.Ok), (result.Status, result.Hcack!.Value));
        var rms = Assert.Single(sink.Events, e => e.Kind == EventKind.RmsCheck);
        Assert.True(rms.Ok);

        var again = await commands.ExecuteAsync(Rcmd.Start, "SIM-OK", default);
        Assert.Equal((409, "equipment_rejected", HcAck.AlreadyInState), (again.Status, again.Error, again.Hcack!.Value));
        Assert.Equal(200, (await commands.ExecuteAsync(Rcmd.Pause, "SIM-OK", default)).Status);
        Assert.Equal(200, (await commands.ExecuteAsync(Rcmd.Resume, "SIM-OK", default)).Status);
        await Until(() => sink.Events.Any(e => e is { Kind: EventKind.ProcessCompleted, LotId: "SIM-OK" }), "lot completed");
        Assert.Equal(36, sink.Events.Count(e => e is { Kind: EventKind.Sensor, LotId: "SIM-OK" }));
        Assert.Equal(404, (await commands.ExecuteAsync(Rcmd.Start, "SIM-UNKNOWN", default)).Status);
    }

    [Fact]
    public async Task Rms_blocks_start_for_tampered_or_missing_recipe()
    {
        lock (equipment.State.Sync)
            equipment.State.Recipes["PH-DEMO-A"] = Recipes.Tampered(equipment.State.Recipes["PH-DEMO-A"]);
        commands.RegisterLot(Lot("SIM-TAMPER"));
        var tampered = await commands.ExecuteAsync(Rcmd.Start, "SIM-TAMPER", default);
        Assert.Equal((409, "rms_failed"), (tampered.Status, tampered.Error));
        Assert.Contains("checksum mismatch", tampered.Reason);
        Assert.Equal(ProcessState.Idle, equipment.State.ProcessState);

        lock (equipment.State.Sync)
            equipment.State.Recipes.Remove("PH-DEMO-B");
        commands.RegisterLot(Lot("SIM-MISSING", "PH-DEMO-B"));
        var missing = await commands.ExecuteAsync(Rcmd.Start, "SIM-MISSING", default);
        Assert.Equal(409, missing.Status);
        Assert.Contains("not on the equipment", missing.Reason);

        var checks = sink.Events.Where(e => e.Kind == EventKind.RmsCheck).ToArray();
        Assert.Equal(2, checks.Length);
        Assert.All(checks, c => Assert.False(c.Ok));
    }

    [Fact]
    public async Task Start_in_alarm_is_rejected_and_disconnect_returns_503()
    {
        commands.RegisterLot(Lot("SIM-JAM"));
        Assert.Equal(200, (await commands.ExecuteAsync(Rcmd.Start, "SIM-JAM", default)).Status);
        equipment.Process.Fault = "jam";
        await Until(() => equipment.State.ProcessState == ProcessState.Alarm, "alarm");
        commands.RegisterLot(Lot("SIM-NEXT"));
        var rejected = await commands.ExecuteAsync(Rcmd.Start, "SIM-NEXT", default);
        Assert.Equal((409, HcAck.CannotPerformNow), (rejected.Status, rejected.Hcack!.Value));

        await equipment.DisconnectForAsync(TimeSpan.FromSeconds(1));
        await Until(() => !link.IsOnline, "offline");
        Assert.Equal(503, (await commands.ExecuteAsync(Rcmd.Resume, "SIM-JAM", default)).Status);
    }

    [Fact]
    public async Task Rms_restores_a_tampered_recipe_with_S7F3_and_keeps_the_upload_as_a_draft()
    {
        lock (equipment.State.Sync)
            equipment.State.Recipes["PH-DEMO-A"] = Recipes.Tampered(equipment.State.Recipes["PH-DEMO-A"]);
        var before = (await commands.RecipesAsync(default)).Single(r => r.Ppid == "PH-DEMO-A");
        Assert.Equal((true, false, (int?)null), (before.OnEquipment, before.MatchesGolden, before.EquipmentVersion));

        var (draft, created) = await commands.UploadAsync("PH-DEMO-A", "usr_engineer", default);
        Assert.Equal((2, RecipeStatus.Draft, true), (draft.Version, draft.Status, created));
        Assert.False((await commands.UploadAsync("PH-DEMO-A", "usr_engineer", default)).Created);

        var golden = await commands.DownloadAsync("PH-DEMO-A", "usr_engineer", default);
        Assert.Equal(1, golden.Version);
        lock (equipment.State.Sync)
            Assert.Equal(RecipeStore.Baseline["PH-DEMO-A"], equipment.State.Recipes["PH-DEMO-A"]);
        var after = (await commands.RecipesAsync(default)).Single(r => r.Ppid == "PH-DEMO-A");
        Assert.Equal((true, (int?)1), (after.MatchesGolden, after.EquipmentVersion));

        commands.RegisterLot(Lot("SIM-RESTORED"));
        Assert.Equal(200, (await commands.ExecuteAsync(Rcmd.Start, "SIM-RESTORED", default)).Status);
        await Until(() => equipment.State.ProcessState == ProcessState.Executing, "executing");
        var busy = await Assert.ThrowsAsync<RecipeException>(() => commands.DownloadAsync("PH-DEMO-A", "usr_engineer", default));
        Assert.Equal((409, "equipment_rejected"), (busy.Status, busy.Error));
        Assert.Contains("ACKC7=1", busy.Message);

        var actions = sink.Events.Where(e => e.Kind == EventKind.Recipe).Select(e => (e.Action, e.RecipeVersion, e.Actor)).ToArray();
        Assert.Equal([("UPLOADED", 2, "usr_engineer"), ("UPLOADED", 2, "usr_engineer"), ("DOWNLOADED", 1, "usr_engineer")], actions);
    }

    [Fact]
    public async Task Approving_an_uploaded_recipe_makes_it_the_golden_checked_before_start()
    {
        lock (equipment.State.Sync)
            equipment.State.Recipes["PH-DEMO-B"] = Recipes.Tampered(equipment.State.Recipes["PH-DEMO-B"]).Replace("36", "38");
        var (draft, _) = await commands.UploadAsync("PH-DEMO-B", "usr_engineer", default);
        commands.RegisterLot(Lot("SIM-NEW-B", "PH-DEMO-B"));
        Assert.Equal(409, (await commands.ExecuteAsync(Rcmd.Start, "SIM-NEW-B", default)).Status);

        var approved = commands.Approve("PH-DEMO-B", draft.Version, "usr_approver");
        Assert.Equal((RecipeStatus.Approved, "usr_approver"), (approved.Status, approved.ApprovedBy));
        var view = (await commands.RecipesAsync(default)).Single(r => r.Ppid == "PH-DEMO-B");
        Assert.Equal([RecipeStatus.Superseded, RecipeStatus.Approved], view.Versions.Select(v => v.Status));
        Assert.True(view.MatchesGolden);
        Assert.Equal(200, (await commands.ExecuteAsync(Rcmd.Start, "SIM-NEW-B", default)).Status);

        Assert.Equal("not_draft", Assert.Throws<RecipeException>(() => commands.Approve("PH-DEMO-B", draft.Version, "u")).Error);
        Assert.Equal("unknown_recipe", (await Assert.ThrowsAsync<RecipeException>(() => commands.UploadAsync("PH-NOPE", "u", default))).Error);
        Assert.Equal("invalid_actor", (await Assert.ThrowsAsync<RecipeException>(() => commands.DownloadAsync("PH-DEMO-B", "", default))).Error);
    }

    [Fact]
    public async Task Recipe_http_routes_map_errors_to_status_codes()
    {
        await using var api = CommandApi.Create(commands, link, $"http://127.0.0.1:{httpPort}", Token);
        await api.StartAsync();
        using var http = new HttpClient { BaseAddress = new Uri($"http://127.0.0.1:{httpPort}") };
        http.DefaultRequestHeaders.Authorization = new("Bearer", Token);
        var list = await http.GetFromJsonAsync<JsonElement>("/recipes");
        Assert.Equal(2, list.GetProperty("recipes").GetArrayLength());
        Assert.True(list.GetProperty("recipes")[0].GetProperty("matchesGolden").GetBoolean());
        Assert.Equal(HttpStatusCode.OK, (await http.PostAsJsonAsync("/recipes/PH-DEMO-A/upload", new { actor = "u" })).StatusCode);
        Assert.Equal(HttpStatusCode.NotFound, (await http.PostAsJsonAsync("/recipes/PH-NOPE/download", new { actor = "u" })).StatusCode);
        Assert.Equal(HttpStatusCode.Conflict, (await http.PostAsJsonAsync("/recipes/PH-DEMO-A/versions/1/approve", new { actor = "u" })).StatusCode);
        Assert.Equal(HttpStatusCode.BadRequest, (await http.PostAsJsonAsync("/recipes/PH-DEMO-A/download", new { })).StatusCode);
        Assert.Equal(HttpStatusCode.OK, (await http.PostAsJsonAsync("/recipes/PH-DEMO-A/download", new { actor = "u" })).StatusCode);
    }

    [Fact]
    public async Task Events_during_disconnect_are_spooled_and_replayed_after_S6F23()
    {
        commands.RegisterLot(Lot("SIM-SPOOL"));
        Assert.Equal(200, (await commands.ExecuteAsync(Rcmd.Start, "SIM-SPOOL", default)).Status);
        await equipment.DisconnectForAsync(TimeSpan.FromMilliseconds(600));
        await Until(() => equipment.SpooledCount > 0, "events spooled while disconnected");
        Assert.True(equipment.State.SpoolTotal >= equipment.State.SpoolActual && equipment.State.SpoolActual > 0);
        await Until(() => sink.Events.Any(e => e is { Kind: EventKind.ProcessCompleted, LotId: "SIM-SPOOL" }), "lot completed after reconnect");
        var events = sink.Events.ToArray();
        var sensors = events.Where(e => e is { Kind: EventKind.Sensor, LotId: "SIM-SPOOL" }).ToArray();
        Assert.Equal(36, sensors.Length);
        Assert.Equal((0, 0, 0), (equipment.SpooledCount, equipment.State.SpoolActual, equipment.State.SpoolTotal));
        Assert.True(link.OnlineCount >= 2);
        // 連線恢復事件一定排在補送事件之前：EAP 發布連線後才送 S6F23。
        var reconnected = Array.FindLastIndex(events, e => e is { Kind: EventKind.Connection, Connected: true });
        var lastOffline = Array.FindLastIndex(events, e => e is { Kind: EventKind.Connection, Connected: false });
        Assert.True(lastOffline < reconnected);
        Assert.Contains(events.Skip(reconnected + 1), e => e is { Kind: EventKind.Sensor, LotId: "SIM-SPOOL" });
        Assert.DoesNotContain(events.Skip(lastOffline + 1).Take(reconnected - lastOffline - 1), e => e.Kind == EventKind.Sensor);
    }

    [Fact]
    public async Task Http_api_requires_the_service_token()
    {
        await using var api = CommandApi.Create(commands, link, $"http://127.0.0.1:{httpPort}", Token);
        await api.StartAsync();
        using var http = new HttpClient { BaseAddress = new Uri($"http://127.0.0.1:{httpPort}") };
        Assert.Equal(HttpStatusCode.OK, (await http.GetAsync("/health")).StatusCode);
        var body = new { lotId = "SIM-HTTP", waferIds = new[] { "SIM-HTTP-01", "SIM-HTTP-02", "SIM-HTTP-03" }, ppid = "PH-DEMO-A" };
        Assert.Equal(HttpStatusCode.Unauthorized, (await http.PostAsJsonAsync("/lots", body)).StatusCode);
        http.DefaultRequestHeaders.Authorization = new("Bearer", "wrong-token");
        Assert.Equal(HttpStatusCode.Unauthorized, (await http.PostAsJsonAsync("/lots", body)).StatusCode);
        http.DefaultRequestHeaders.Authorization = new("Bearer", Token);
        Assert.Equal(HttpStatusCode.OK, (await http.PostAsJsonAsync("/lots", body)).StatusCode);
        var started = await http.PostAsJsonAsync("/commands/start", new { lotId = "SIM-HTTP" });
        Assert.Equal(HttpStatusCode.OK, started.StatusCode);
        var again = await http.PostAsJsonAsync("/commands/start", new { lotId = "SIM-HTTP" });
        Assert.Equal(HttpStatusCode.Conflict, again.StatusCode);
        var reply = await again.Content.ReadFromJsonAsync<System.Text.Json.JsonElement>();
        Assert.Equal(HcAck.AlreadyInState, reply.GetProperty("hcack").GetByte());
        Assert.Equal(HttpStatusCode.NotFound, (await http.PostAsJsonAsync("/commands/stop", new { lotId = "SIM-HTTP" })).StatusCode);
        await api.StopAsync();
    }

    public async Task DisposeAsync()
    {
        await stopping.CancelAsync();
        await running.WaitAsync(Wait);
        await equipment.DisposeAsync();
        stopping.Dispose();
    }
}
