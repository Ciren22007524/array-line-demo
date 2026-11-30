using Eap.Contracts;
using Secs4Net;
using static Secs4Net.Item;

namespace Equipment.Simulator;

/// <summary>機台目前狀態；只描述機台自己知道的事，不包含 FDC 門檻或 MES 資訊。</summary>
public sealed class EquipmentState
{
    /// <summary>GEM 通訊狀態：收到 S1F13 並回 COMMACK=0 後才為 true，斷線即重設。</summary>
    public bool Communicating { get; set; }
    public ControlState ControlState { get; set; } = ControlState.EquipmentOffline;
    public ProcessState ProcessState { get; set; } = ProcessState.Idle;
    public string CurrentPpid { get; set; } = "";
    public string LotId { get; set; } = "";
    /// <summary>展示用載台溫度（°C），不代表任何真實製程參數。</summary>
    public float StageTemperature { get; set; } = 23.5f;
}

/// <summary>處理結果：Reply 為直接回覆的次要訊息；S9 為另外送出的 S9Fx 錯誤通知。</summary>
public sealed record HandlerResult(SecsMessage? Reply, SecsMessage? S9, string Outcome);

/// <summary>
/// 機台端的訊息處理，與 socket 分離以便單元測試。
/// 支援 S1F1、S1F3、S1F13、S1F17；未建立通訊前除 S1F13 外一律回 SxF0；
/// 不認得的 stream 送 S9F3、不認得的 function 送 S9F5。
/// </summary>
public sealed class EquipmentHandler(EquipmentState state)
{
    public EquipmentState State { get; } = state;

    public HandlerResult Handle(SecsMessage primary, int systemBytes, ushort deviceId)
    {
        var known = primary.S == 1 && primary.F is 1 or 3 or 13 or 17;
        if (primary.S != 1)
            return new(null, S9(3, primary, systemBytes, deviceId), "S9F3 unrecognized stream");
        if (!known)
            return new(null, S9(5, primary, systemBytes, deviceId), "S9F5 unrecognized function");
        if (!State.Communicating && primary.F != 13)
            return new(primary.ReplyExpected ? new SecsMessage(primary.S, 0, false) { Name = "Abort" } : null, null,
                "SxF0 communication not established");

        return primary.F switch
        {
            1 => new(new SecsMessage(1, 2, false) { Name = "OnLineData", SecsItem = L(A(EquipmentInfo.ModelName), A(EquipmentInfo.SoftwareRevision)) }, null, "S1F2"),
            3 => new(StatusData(primary), null, "S1F4"),
            13 => EstablishCommunication(),
            _ => RequestOnline(),
        };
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
        return new SecsMessage(1, 4, false) { Name = "SelectedEquipmentStatusData", SecsItem = L(requested.Select(Value)) };
    }

    public Item Value(uint svid) => svid switch
    {
        Svid.ControlState => U1((byte)State.ControlState),
        Svid.ProcessState => U1((byte)State.ProcessState),
        Svid.CurrentPpid => A(State.CurrentPpid),
        Svid.StageTemperature => F4(State.StageTemperature),
        Svid.LotId => A(State.LotId),
        _ => L(),
    };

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
