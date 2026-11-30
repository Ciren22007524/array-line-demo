using Eap.Contracts;
using Microsoft.Extensions.Options;
using Secs4Net;

namespace Equipment.Simulator;

/// <summary>HSMS Passive 端：在指定位址等待 EAP 連線，把收到的主要訊息交給 <see cref="EquipmentHandler"/>。</summary>
public sealed class EquipmentServer : IAsyncDisposable
{
    private readonly SecsLog log;
    private readonly HsmsConnection connection;
    private readonly SecsGem gem;
    private readonly EquipmentHandler handler;
    private readonly CancellationTokenSource stopping = new();
    private Task? messages;
    private int disposed;

    public EquipmentServer(int port, SecsLog log, string bindAddress = "0.0.0.0", EquipmentState? state = null)
    {
        this.log = log;
        var options = Options.Create(new SecsGemOptions
        {
            DeviceId = EquipmentInfo.DeviceId, IsActive = false, IpAddress = bindAddress, Port = port,
        });
        connection = new HsmsConnection(options, log);
        gem = new SecsGem(options, connection, log);
        handler = new EquipmentHandler(state ?? new EquipmentState());
        connection.ConnectionChanged += (_, value) =>
        {
            // 連線中斷就回到「未建立通訊」，EAP 重連後必須重新送 S1F13。
            if (value != ConnectionState.Selected)
                handler.State.Communicating = false;
            log.Event("hsms.state", new() { ["state"] = value.ToString(), ["role"] = "passive" });
        };
    }

    public EquipmentState State => handler.State;
    public ConnectionState ConnectionState => connection.State;

    public void Start()
    {
        log.Event("equipment.start", new() { ["equipmentId"] = EquipmentInfo.EquipmentId, ["port"] = connection.Port });
        connection.Start(stopping.Token);
        messages = Task.Run(() => HandleMessagesAsync(stopping.Token));
    }

    private async Task HandleMessagesAsync(CancellationToken cancellation)
    {
        try
        {
            await foreach (var wrapper in gem.GetPrimaryMessageAsync(cancellation))
            {
                using var primary = wrapper.PrimaryMessage;
                var result = handler.Handle(primary, wrapper.Id, EquipmentInfo.DeviceId);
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
        gem.Dispose();
        await connection.DisposeAsync();
        stopping.Dispose();
        log.Event("equipment.stop");
    }
}
