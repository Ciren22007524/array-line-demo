using Eap.Contracts;
using Microsoft.Extensions.Options;
using Secs4Net;

namespace Equipment.Simulator;

/// <summary>
/// HSMS Passive 端：在指定位址等待 EAP 連線，把收到的主要訊息交給 <see cref="EquipmentHandler"/>，
/// 並每個 tick 推進 <see cref="EquipmentProcess"/>，送出產生的 S6F11／S5F1。
/// HSMS 中斷或事件未啟用期間產生的事件先暫存（spool），持續暫存到 EAP 以 S6F23 要求補送或清除。
/// </summary>
public sealed class EquipmentServer : IAsyncDisposable
{
    private const int SpoolLimit = 500;
    private readonly SecsLog log;
    private readonly IOptions<SecsGemOptions> options;
    private readonly EquipmentHandler handler;
    private readonly CancellationTokenSource stopping = new();
    private readonly TimeSpan tick;
    private readonly bool autoRun;
    private readonly Lock sessionGate = new();
    private readonly Queue<SecsMessage> spool = new();
    private readonly SemaphoreSlim sending = new(1, 1);
    private Session? session;
    private Task? ticking;
    private int autoLots;
    private int disposed;
    private DateTimeOffset reconnectAt;

    /// <summary>一次 HSMS 監聽：連線物件與訊息處理迴圈，斷線注入時整組丟棄重建。</summary>
    private sealed class Session(HsmsConnection connection, SecsGem gem, CancellationTokenSource stop)
    {
        public HsmsConnection Connection { get; } = connection;
        public SecsGem Gem { get; } = gem;
        public CancellationTokenSource Stop { get; } = stop;
        public Task Messages { get; set; } = Task.CompletedTask;
    }

    /// <param name="tick">機台動作週期，預設 2 秒（與 Python 模擬器相同）。</param>
    /// <param name="autoRun">展示用：EAP 完成事件設定後自動開始一批，完成後再開下一批。</param>
    public EquipmentServer(int port, SecsLog log, string bindAddress = "0.0.0.0", EquipmentState? state = null,
        TimeSpan? tick = null, bool autoRun = false)
    {
        this.log = log;
        this.tick = tick ?? TimeSpan.FromSeconds(2);
        this.autoRun = autoRun;
        options = Options.Create(new SecsGemOptions
        {
            DeviceId = EquipmentInfo.DeviceId, IsActive = false, IpAddress = bindAddress, Port = port,
        });
        handler = new EquipmentHandler(state ?? new EquipmentState());
        Process = new EquipmentProcess(handler, Now);
    }

    public EquipmentState State => handler.State;
    public EquipmentProcess Process { get; }
    public ConnectionState ConnectionState { get { lock (sessionGate) return session?.Connection.State ?? ConnectionState.Retry; } }
    public int SpooledCount { get { lock (spool) return spool.Count; } }

    public void Start()
    {
        log.Event("equipment.start", new() { ["equipmentId"] = EquipmentInfo.EquipmentId, ["port"] = options.Value.Port });
        OpenSession();
        ticking = Task.Run(() => TickAsync(stopping.Token));
    }

    private void OpenSession()
    {
        var connection = new HsmsConnection(options, log);
        var gem = new SecsGem(options, connection, log);
        var created = new Session(connection, gem, CancellationTokenSource.CreateLinkedTokenSource(stopping.Token));
        connection.ConnectionChanged += (_, value) =>
        {
            // 連線中斷就回到「未建立通訊」，EAP 重連後必須重新送 S1F13。
            if (value != ConnectionState.Selected)
                lock (State.Sync)
                    State.Communicating = false;
            log.Event("hsms.state", new() { ["state"] = value.ToString(), ["role"] = "passive" });
        };
        connection.Start(created.Stop.Token);
        created.Messages = Task.Run(() => HandleMessagesAsync(created, created.Stop.Token));
        lock (sessionGate)
            session = created;
    }

    private async Task CloseSessionAsync()
    {
        Session? closing;
        lock (sessionGate)
            (closing, session) = (session, null);
        if (closing is null)
            return;
        lock (State.Sync)
            State.Communicating = false;
        await closing.Stop.CancelAsync();
        await closing.Messages.ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing);
        closing.Gem.Dispose();
        await closing.Connection.DisposeAsync();
        closing.Stop.Dispose();
    }

    /// <summary>展示故障 disconnect：主動斷開 HSMS 並在指定秒數內不接受連線。</summary>
    public async Task DisconnectForAsync(TimeSpan duration)
    {
        log.Event("equipment.disconnect", new() { ["seconds"] = duration.TotalSeconds });
        reconnectAt = DateTimeOffset.UtcNow + duration;
        await CloseSessionAsync();
    }

    /// <summary>開始一批並立即送出 ProcessStarted 等事件（測試與 --auto-run 使用；正式流程由 S2F41 START 觸發）。</summary>
    public Task StartLotAsync(string lotId, string ppid) =>
        SendAllAsync(Process.StartLot(lotId, ppid, Now()), stopping.Token);

    private static double Now() => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;

    private async Task HandleMessagesAsync(Session current, CancellationToken cancellation)
    {
        try
        {
            await foreach (var wrapper in current.Gem.GetPrimaryMessageAsync(cancellation))
            {
                using var primary = wrapper.PrimaryMessage;
                HandlerResult result;
                lock (State.Sync)
                    result = handler.Handle(primary, wrapper.Id, EquipmentInfo.DeviceId);
                log.Event("equipment.handled", new() { ["sxfy"] = SecsLog.Name(primary), ["systemBytes"] = wrapper.Id, ["outcome"] = result.Outcome });
                if (result.Reply is { } reply)
                    using (reply)
                        await wrapper.TryReplyAsync(reply, cancellation);
                if (result.S9 is { } s9)
                    using (s9)
                        await current.Gem.SendAsync(s9, cancellation);
                if (result.After is { Count: > 0 } after)
                    await SendAllAsync(after, cancellation);
                if (result.Spool == SpoolAction.Transmit)
                    _ = Task.Run(() => FlushSpoolAsync(cancellation), cancellation);
                else if (result.Spool == SpoolAction.Purge)
                    PurgeSpool();
            }
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested)
        {
        }
    }

    private async Task TickAsync(CancellationToken cancellation)
    {
        using var timer = new PeriodicTimer(tick);
        var idleTicks = 0;
        try
        {
            while (await timer.WaitForNextTickAsync(cancellation))
            {
                bool closed;
                lock (sessionGate)
                    closed = session is null;
                if (closed && DateTimeOffset.UtcNow >= reconnectAt)
                {
                    log.Event("equipment.accepting");
                    OpenSession();
                }
                await SendAllAsync(Process.Tick(Now()), cancellation);
                bool ready;
                lock (State.Sync)
                    ready = State.Communicating && State.EnabledEvents.Count > 0;
                if (!autoRun || Process.Run is not null || !ready)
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

    /// <summary>依序送出並等待 S6F12／S5F2；未建立通訊時改放進 spool。</summary>
    private async Task SendAllAsync(List<SecsMessage> pending, CancellationToken cancellation)
    {
        if (pending.Count == 0)
            return;
        await sending.WaitAsync(cancellation);
        try
        {
            foreach (var message in pending)
                await SendOrSpoolAsync(message, cancellation);
        }
        finally
        {
            sending.Release();
        }
    }

    private async Task FlushSpoolAsync(CancellationToken cancellation)
    {
        try
        {
            await sending.WaitAsync(cancellation);
        }
        catch (OperationCanceledException)
        {
            lock (State.Sync)
                State.SpoolTransmitting = false;
            throw;
        }
        try
        {
            var count = 0;
            while (true)
            {
                SecsMessage? next;
                lock (spool)
                    if (!spool.TryDequeue(out next))
                        break;
                if (!await SendOrSpoolAsync(next, cancellation, requeue: true))
                    break;
                count++;
                UpdateSpoolCounts(0);
            }
            if (count > 0)
                log.Event("equipment.spool_flushed", new() { ["count"] = count, ["remaining"] = SpooledCount });
        }
        finally
        {
            lock (State.Sync)
                State.SpoolTransmitting = false;
            UpdateSpoolCounts(0);
            sending.Release();
        }
    }

    /// <summary>S6F23 RSDC=1：丟棄全部暫存訊息。</summary>
    private void PurgeSpool()
    {
        int count;
        lock (spool)
        {
            count = spool.Count;
            while (spool.TryDequeue(out var message))
                message.Dispose();
        }
        UpdateSpoolCounts(0);
        log.Event("equipment.spool_purged", new() { ["count"] = count });
    }

    /// <summary>同步 SVID 1007／1008：added 為新暫存的筆數；暫存清空時累計數歸零。</summary>
    private void UpdateSpoolCounts(int added)
    {
        var actual = SpooledCount;
        lock (State.Sync)
        {
            State.SpoolActual = actual;
            State.SpoolTotal = actual == 0 ? 0 : State.SpoolTotal + added;
        }
    }

    /// <summary>回傳是否已送出；未送出時訊息已放回 spool。</summary>
    private async Task<bool> SendOrSpoolAsync(SecsMessage message, CancellationToken cancellation, bool requeue = false)
    {
        SecsGem? gem;
        lock (sessionGate)
            gem = session is { Connection.State: ConnectionState.Selected } current ? current.Gem : null;
        bool communicating;
        lock (State.Sync)
            communicating = State.Communicating && State.EnabledEvents.Count > 0;
        if (gem is null || !communicating || (!requeue && SpooledCount > 0))
        {
            Spool(message, requeue);
            return false;
        }
        try
        {
            using var ack = await gem.SendAsync(message, cancellation);
            var code = ack?.SecsItem?.FirstValue<byte>();
            if (code != Ack.Accepted)
                log.Event("equipment.event_nak", new() { ["sxfy"] = SecsLog.Name(message), ["ack"] = code });
            message.Dispose();
            return true;
        }
        catch (SecsException error)
        {
            log.Event("equipment.event_failed", new() { ["sxfy"] = SecsLog.Name(message), ["reason"] = error.Message });
            Spool(message, requeue);
            return false;
        }
    }

    private void Spool(SecsMessage message, bool front)
    {
        lock (spool)
        {
            if (front)
            {
                // 放回最前面，維持事件順序。
                var rest = spool.ToArray();
                spool.Clear();
                spool.Enqueue(message);
                foreach (var item in rest)
                    spool.Enqueue(item);
            }
            else
            {
                spool.Enqueue(message);
            }
            while (spool.Count > SpoolLimit)
                spool.Dequeue().Dispose();
        }
        UpdateSpoolCounts(front ? 0 : 1);
        if (!front)
            log.Event("equipment.event_spooled", new() { ["sxfy"] = SecsLog.Name(message), ["spooled"] = SpooledCount });
    }

    public async ValueTask DisposeAsync()
    {
        if (Interlocked.Exchange(ref disposed, 1) == 1)
            return;
        await stopping.CancelAsync();
        if (ticking is not null)
            await ticking.ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing);
        await CloseSessionAsync();
        stopping.Dispose();
        lock (spool)
            while (spool.TryDequeue(out var message))
                message.Dispose();
        log.Event("equipment.stop");
    }
}
