using Eap.Contracts;
using Microsoft.Extensions.Options;
using Secs4Net;
using static Secs4Net.Item;

namespace Eap.Host;

public sealed record EapOptions
{
    public string EquipmentHost { get; init; } = "127.0.0.1";
    public int EquipmentPort { get; init; } = EquipmentInfo.HsmsPort;
    public ushort DeviceId { get; init; } = EquipmentInfo.DeviceId;
    /// <summary>應用層心跳（S1F1）間隔。</summary>
    public TimeSpan HeartbeatInterval { get; init; } = TimeSpan.FromSeconds(2);
    /// <summary>連續幾次心跳失敗就視為斷線並重連。</summary>
    public int HeartbeatFailureLimit { get; init; } = 3;
    /// <summary>HSMS Linktest 間隔（連線層心跳）。</summary>
    public TimeSpan LinkTestInterval { get; init; } = TimeSpan.FromSeconds(10);
    /// <summary>重連等待時間：從 Initial 開始每次加倍，最多 Max。</summary>
    public TimeSpan ReconnectInitial { get; init; } = TimeSpan.FromSeconds(1);
    public TimeSpan ReconnectMax { get; init; } = TimeSpan.FromSeconds(30);
    /// <summary>單次連線從開始到 HSMS Selected 的上限，逾時視為這次連線失敗。</summary>
    public TimeSpan ConnectTimeout { get; init; } = TimeSpan.FromSeconds(5);
    /// <summary>T3：等待回覆的逾時。</summary>
    public TimeSpan T3 { get; init; } = TimeSpan.FromSeconds(5);
}

/// <summary>EAP 透過 S1F3 讀到的機台狀態。</summary>
public sealed record EquipmentStatus(ControlState ControlState, ProcessState ProcessState, string CurrentPpid,
    float StageTemperature, string LotId);

/// <summary>EAP 回覆格式不符或機台拒絕時的例外。</summary>
public sealed class HandshakeException(string message) : Exception(message);

/// <summary>
/// EAP 與單一機台的連線（HSMS Active）。
/// 連上後依序 S1F13 建立通訊 → S1F17 要求 Online → S1F3 讀取全部 SVID，之後定期送 S1F1 心跳。
/// 連線中斷、心跳連續失敗或交握失敗時，丟棄整個 HSMS 連線，依指數退避等待後重建並重新交握。
/// </summary>
public sealed class EquipmentLink(EapOptions options, SecsLog log)
{
    private readonly Lock gate = new();
    private SecsGem? current;
    private TaskCompletionSource<EquipmentStatus> online = NewOnline();

    public EquipmentStatus? Status { get; private set; }
    public int OnlineCount { get; private set; }
    public int ConnectAttempts { get; private set; }
    public bool IsOnline => Status is not null && current is not null;

    private static TaskCompletionSource<EquipmentStatus> NewOnline() => new(TaskCreationOptions.RunContinuationsAsynchronously);

    /// <summary>等待下一次（或目前已完成的）交握結果。</summary>
    public Task<EquipmentStatus> WaitOnlineAsync(CancellationToken cancellation = default)
    {
        lock (gate) return online.Task.WaitAsync(cancellation);
    }

    public async Task RunAsync(CancellationToken cancellation)
    {
        var delay = options.ReconnectInitial;
        while (!cancellation.IsCancellationRequested)
        {
            ConnectAttempts++;
            var reached = await ConnectOnceAsync(cancellation);
            if (cancellation.IsCancellationRequested)
                break;
            if (reached)
                delay = options.ReconnectInitial;
            log.Event("eap.reconnect_wait", new() { ["delayMs"] = (int)delay.TotalMilliseconds, ["attempt"] = ConnectAttempts });
            try
            {
                await Task.Delay(delay, cancellation);
            }
            catch (OperationCanceledException)
            {
                break;
            }
            delay = TimeSpan.FromTicks(Math.Min(delay.Ticks * 2, options.ReconnectMax.Ticks));
        }
    }

    /// <summary>建立一次 HSMS 連線並維持到中斷為止；回傳是否曾完成交握（用來重設退避時間）。</summary>
    private async Task<bool> ConnectOnceAsync(CancellationToken cancellation)
    {
        var secs = Options.Create(new SecsGemOptions
        {
            DeviceId = options.DeviceId, IsActive = true, IpAddress = options.EquipmentHost, Port = options.EquipmentPort,
            T3 = (int)options.T3.TotalMilliseconds, LinkTestInterval = (int)options.LinkTestInterval.TotalMilliseconds,
            // 重連時間由本類別控制；函式庫內建的 T5 重試設很長，連線失敗時直接丟棄重建。
            T5 = (int)TimeSpan.FromMinutes(10).TotalMilliseconds,
        });
        var selected = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var lost = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        // secs4net 連線失敗時只透過 logger 回報錯誤並自行等待 T5，不會改變狀態；
        // 因此在 select 完成前收到的 HSMS 錯誤視為這次連線失敗。
        var attemptLog = new AttemptLogger(log, () => { if (!selected.Task.IsCompleted) lost.TrySetResult(); });
        await using var connection = new HsmsConnection(secs, attemptLog);
        using var gem = new SecsGem(secs, connection, attemptLog);
        connection.ConnectionChanged += (_, state) =>
        {
            log.Event("hsms.state", new() { ["state"] = state.ToString(), ["role"] = "active" });
            if (state == ConnectionState.Selected)
                selected.TrySetResult();
            else if (state == ConnectionState.Retry)
                lost.TrySetResult();
        };
        connection.LinkTestEnabled = true;
        using var stop = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        connection.Start(stop.Token);
        var drain = Task.Run(() => DrainPrimaryAsync(gem, stop.Token));
        var reached = false;
        try
        {
            var first = await Task.WhenAny(selected.Task, lost.Task, Task.Delay(options.ConnectTimeout, cancellation));
            cancellation.ThrowIfCancellationRequested();
            if (first != selected.Task)
            {
                log.Event("eap.connect_failed", new() { ["timedOut"] = first != lost.Task, ["attempt"] = ConnectAttempts });
                return false;
            }
            lock (gate) current = gem;
            var status = await HandshakeAsync(cancellation);
            reached = true;
            lock (gate)
            {
                Status = status;
                OnlineCount++;
                online.TrySetResult(status);
            }
            log.Event("eap.online", new()
            {
                ["equipmentId"] = EquipmentInfo.EquipmentId, ["controlState"] = status.ControlState.ToString(),
                ["processState"] = status.ProcessState.ToString(), ["ppid"] = status.CurrentPpid,
                ["stageTemperature"] = status.StageTemperature, ["lotId"] = status.LotId, ["onlineCount"] = OnlineCount,
            });
            await HeartbeatAsync(lost.Task, cancellation);
        }
        catch (Exception error) when (error is SecsException or HandshakeException or InvalidOperationException)
        {
            log.Event("eap.link_failed", new() { ["error"] = error.GetType().Name, ["detail"] = error.Message });
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested)
        {
        }
        finally
        {
            lock (gate)
            {
                current = null;
                Status = null;
                if (online.Task.IsCompleted)
                    online = NewOnline();
            }
            await stop.CancelAsync();
            await drain.ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing);
            log.Event("eap.offline", new() { ["reachedOnline"] = reached });
        }
        return reached;
    }

    private async Task<EquipmentStatus> HandshakeAsync(CancellationToken cancellation)
    {
        using (var s1f14 = await SendAsync(new SecsMessage(1, 13, true) { Name = "EstablishCommunicationsRequest", SecsItem = L() }, cancellation))
        {
            var commack = s1f14.SecsItem is { Format: SecsFormat.List, Count: 2 } body ? body[0].FirstValue<byte>() : byte.MaxValue;
            if (commack != CommAck.Accepted)
                throw new HandshakeException($"S1F14 COMMACK={commack}");
        }
        using (var s1f18 = await SendAsync(new SecsMessage(1, 17, true) { Name = "RequestOnLine" }, cancellation))
        {
            var onlack = s1f18.SecsItem is { Format: SecsFormat.Binary, Count: 1 } ack ? ack.FirstValue<byte>() : byte.MaxValue;
            if (onlack is not (OnlineAck.Accepted or OnlineAck.AlreadyOnline))
                throw new HandshakeException($"S1F18 ONLACK={onlack}");
        }
        using var s1f4 = await SendAsync(new SecsMessage(1, 3, true) { Name = "SelectedEquipmentStatusRequest", SecsItem = L() }, cancellation);
        return ParseStatus(s1f4);
    }

    /// <summary>S1F4 依 <see cref="Svid.All"/> 的順序回傳五個值，格式不符就拒絕。</summary>
    public static EquipmentStatus ParseStatus(SecsMessage s1f4)
    {
        if (s1f4 is not { S: 1, F: 4 } || s1f4.SecsItem is not { Format: SecsFormat.List } list || list.Count != Svid.All.Length)
            throw new HandshakeException("S1F4 must contain the five SVID values");
        Item At(int index, SecsFormat format) => list[index] is { } item && item.Format == format
            ? item : throw new HandshakeException($"S1F4 item {index} must be {format}, got {list[index].Format}");
        var control = At(0, SecsFormat.U1).FirstValue<byte>();
        var process = At(1, SecsFormat.U1).FirstValue<byte>();
        if (!Enum.IsDefined((ControlState)control) || !Enum.IsDefined((ProcessState)process))
            throw new HandshakeException($"S1F4 has unknown state values {control}/{process}");
        return new((ControlState)control, (ProcessState)process, At(2, SecsFormat.ASCII).GetString(),
            At(3, SecsFormat.F4).FirstValue<float>(), At(4, SecsFormat.ASCII).GetString());
    }

    private async Task HeartbeatAsync(Task lost, CancellationToken cancellation)
    {
        var failures = 0;
        while (true)
        {
            if (await Task.WhenAny(Task.Delay(options.HeartbeatInterval, cancellation), lost) == lost)
                return;
            cancellation.ThrowIfCancellationRequested();
            try
            {
                using var reply = await SendAsync(new SecsMessage(1, 1, true) { Name = "AreYouThere" }, cancellation);
                failures = 0;
            }
            catch (SecsException) when (++failures < options.HeartbeatFailureLimit)
            {
            }
            catch (SecsException)
            {
                log.Event("eap.heartbeat_lost", new() { ["failures"] = failures });
                return;
            }
        }
    }

    /// <summary>送出主要訊息並等待回覆；T3 逾時、SxF0 或 S9Fx 會以 <see cref="SecsException"/> 拋出並記錄。</summary>
    public async Task<SecsMessage> SendAsync(SecsMessage message, CancellationToken cancellation = default)
    {
        SecsGem gem;
        lock (gate) gem = current ?? throw new InvalidOperationException("Equipment link is not selected");
        try
        {
            return await gem.SendAsync(message, cancellation) ?? throw new HandshakeException($"{SecsLog.Name(message)} expects a reply");
        }
        catch (SecsException error)
        {
            // T3 逾時時 SecsMessage 是原本送出的訊息；SxF0／S9Fx 時則是機台的回應。
            var t3 = error.Message.StartsWith("T3", StringComparison.OrdinalIgnoreCase);
            log.Event(t3 ? "secs.t3_timeout" : "secs.transaction_failed", new()
            {
                ["sxfy"] = SecsLog.Name(message), ["name"] = message.Name, ["reason"] = error.Message,
                ["reply"] = !t3 && error.SecsMessage is { } reply ? SecsLog.Name(reply) : null,
                ["t3Ms"] = (int)options.T3.TotalMilliseconds,
            });
            throw;
        }
        finally
        {
            message.Dispose();
        }
    }

    /// <summary>Phase 1 機台不會主動送事件；收到的主要訊息只記錄，需要回覆的回 SxF0。</summary>
    private async Task DrainPrimaryAsync(SecsGem gem, CancellationToken cancellation)
    {
        try
        {
            await foreach (var wrapper in gem.GetPrimaryMessageAsync(cancellation))
            {
                using var primary = wrapper.PrimaryMessage;
                log.Event("eap.unhandled_primary", new() { ["sxfy"] = SecsLog.Name(primary), ["systemBytes"] = wrapper.Id });
                if (primary.ReplyExpected)
                    using (var abort = new SecsMessage(primary.S, 0, false))
                        await wrapper.TryReplyAsync(abort, cancellation);
            }
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested)
        {
        }
    }
}

/// <summary>轉送給 <see cref="SecsLog"/>，並把 HSMS 錯誤通知連線監控。</summary>
internal sealed class AttemptLogger(SecsLog inner, Action onError) : ISecsGemLogger
{
    public void MessageIn(SecsMessage msg, int id) => inner.MessageIn(msg, id);
    public void MessageOut(SecsMessage msg, int id) => inner.MessageOut(msg, id);
    public void Debug(string msg) => inner.Debug(msg);
    public void Info(string msg) => inner.Info(msg);
    public void Warning(string msg) => inner.Warning(msg);
    public void Error(string msg) { inner.Error(msg); onError(); }
    public void Error(string msg, Exception ex) { inner.Error(msg, ex); onError(); }
    public void Error(string msg, SecsMessage? message, Exception? ex) { inner.Error(msg, message, ex); onError(); }
}
