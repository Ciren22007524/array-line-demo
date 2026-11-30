using Eap.Contracts;
using Microsoft.Extensions.Options;
using Secs4Net;

namespace Equipment.Simulator;

/// <summary>
/// HSMS Passive 端：在指定位址等待 EAP 連線，把收到的主要訊息交給 <see cref="EquipmentHandler"/>，
/// 並每個 tick 推進 <see cref="EquipmentProcess"/>，送出產生的 S6F11／S5F1。
/// </summary>
public sealed class EquipmentServer : IAsyncDisposable
{
    private readonly SecsLog log;
    private readonly HsmsConnection connection;
    private readonly SecsGem gem;
    private readonly EquipmentHandler handler;
    private readonly CancellationTokenSource stopping = new();
    private Task? messages;
    private Task? ticking;
    private readonly TimeSpan tick;
    private readonly bool autoRun;
    private int autoLots;
    private int disposed;

    /// <param name="tick">機台動作週期，預設 2 秒（與 Python 模擬器相同）。</param>
    /// <param name="autoRun">展示用：EAP 完成事件設定後自動開始一批，完成後再開下一批。</param>
    public EquipmentServer(int port, SecsLog log, string bindAddress = "0.0.0.0", EquipmentState? state = null,
        TimeSpan? tick = null, bool autoRun = false)
    {
        this.tick = tick ?? TimeSpan.FromSeconds(2);
        this.autoRun = autoRun;
        this.log = log;
        var options = Options.Create(new SecsGemOptions
        {
            DeviceId = EquipmentInfo.DeviceId, IsActive = false, IpAddress = bindAddress, Port = port,
        });
        connection = new HsmsConnection(options, log);
        gem = new SecsGem(options, connection, log);
        handler = new EquipmentHandler(state ?? new EquipmentState());
        Process = new EquipmentProcess(handler);
        connection.ConnectionChanged += (_, value) =>
        {
            // 連線中斷就回到「未建立通訊」，EAP 重連後必須重新送 S1F13。
            if (value != ConnectionState.Selected)
                handler.State.Communicating = false;
            log.Event("hsms.state", new() { ["state"] = value.ToString(), ["role"] = "passive" });
        };
    }

    public EquipmentState State => handler.State;
    public EquipmentProcess Process { get; }
    private readonly Lock sending = new();
    public ConnectionState ConnectionState => connection.State;

    public void Start()
    {
        log.Event("equipment.start", new() { ["equipmentId"] = EquipmentInfo.EquipmentId, ["port"] = connection.Port });
        connection.Start(stopping.Token);
        messages = Task.Run(() => HandleMessagesAsync(stopping.Token));
        ticking = Task.Run(() => TickAsync(stopping.Token));
    }

    /// <summary>開始一批並立即送出 ProcessStarted 等事件（Phase 3 由 S2F41 START 觸發）。</summary>
    public Task StartLotAsync(string lotId, string ppid) =>
        SendAllAsync(Process.StartLot(lotId, ppid, Now()), stopping.Token);

    private static double Now() => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;

    private async Task TickAsync(CancellationToken cancellation)
    {
        using var timer = new PeriodicTimer(tick);
        var idleTicks = 0;
        try
        {
            while (await timer.WaitForNextTickAsync(cancellation))
            {
                await SendAllAsync(Process.Tick(Now()), cancellation);
                if (!autoRun || Process.Run is not null || !State.Communicating || State.EnabledEvents.Count == 0)
                {
                    idleTicks = 0;
                    continue;
                }
                if (++idleTicks >= 2)
                {
                    idleTicks = 0;
                    await StartLotAsync($"SIM-AUTO-{++autoLots:0000}", "PH-DEMO-A");
                }
            }
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested)
        {
        }
    }

    /// <summary>依序送出並等待 S6F12／S5F2；未建立通訊時不送（本模擬機台不做事件暫存）。</summary>
    private async Task SendAllAsync(List<SecsMessage> pending, CancellationToken cancellation)
    {
        foreach (var message in pending)
        {
            using (message)
            {
                if (connection.State != ConnectionState.Selected || !State.Communicating)
                {
                    log.Event("equipment.event_dropped", new() { ["sxfy"] = SecsLog.Name(message), ["reason"] = "not communicating" });
                    continue;
                }
                try
                {
                    using var ack = await gem.SendAsync(message, cancellation);
                    var code = ack?.SecsItem?.FirstValue<byte>();
                    if (code != Ack.Accepted)
                        log.Event("equipment.event_nak", new() { ["sxfy"] = SecsLog.Name(message), ["ack"] = code });
                }
                catch (SecsException error)
                {
                    log.Event("equipment.event_failed", new() { ["sxfy"] = SecsLog.Name(message), ["reason"] = error.Message });
                }
            }
        }
    }

    private async Task HandleMessagesAsync(CancellationToken cancellation)
    {
        try
        {
            await foreach (var wrapper in gem.GetPrimaryMessageAsync(cancellation))
            {
                using var primary = wrapper.PrimaryMessage;
                HandlerResult result;
                lock (handler.State.Sync)
                    result = handler.Handle(primary, wrapper.Id, EquipmentInfo.DeviceId);
                log.Event("equipment.handled", new() { ["sxfy"] = SecsLog.Name(primary), ["systemBytes"] = wrapper.Id, ["outcome"] = result.Outcome });
                if (result.Reply is { } reply)
                    using (reply)
                        await wrapper.TryReplyAsync(reply, cancellation);
                if (result.S9 is { } s9)
                    using (s9)
                        await gem.SendAsync(s9, cancellation);
            }
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested)
        {
        }
    }

    public async ValueTask DisposeAsync()
    {
        if (Interlocked.Exchange(ref disposed, 1) == 1)
            return;
        await stopping.CancelAsync();
        if (messages is not null)
            await messages.ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing);
        if (ticking is not null)
            await ticking.ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing);
        gem.Dispose();
        await connection.DisposeAsync();
        stopping.Dispose();
        log.Event("equipment.stop");
    }
}
