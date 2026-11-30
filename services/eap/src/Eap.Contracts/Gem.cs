namespace Eap.Contracts;

/// <summary>模擬機台的固定識別資料（全部是展示值）。</summary>
public static class EquipmentInfo
{
    public const string EquipmentId = "ARRAY-DEMO-01";
    /// <summary>GEM MDLN：最多 20 字元。</summary>
    public const string ModelName = "ARRAY-DEMO-EXPO";
    /// <summary>GEM SOFTREV：最多 6 字元。</summary>
    public const string SoftwareRevision = "1.0.0";
    public const ushort DeviceId = 0;
    public const int HsmsPort = 5000;
}

/// <summary>狀態變數 ID（S1F3 / S1F4）。</summary>
public static class Svid
{
    public const uint ControlState = 1001;
    public const uint ProcessState = 1002;
    public const uint CurrentPpid = 1003;
    public const uint StageTemperature = 1004;
    public const uint LotId = 1005;

    /// <summary>S1F3 帶空清單時回報的全部 SVID，順序固定。</summary>
    public static readonly uint[] All = [ControlState, ProcessState, CurrentPpid, StageTemperature, LotId];
}

/// <summary>SVID 1001，數值沿用 GEM 控制狀態編號。</summary>
public enum ControlState : byte
{
    EquipmentOffline = 1,
    OnlineRemote = 5,
}

/// <summary>SVID 1002，本專案自訂的展示用製程狀態。</summary>
public enum ProcessState : byte
{
    Idle = 0,
    Ready = 1,
    Executing = 2,
    Paused = 3,
    Alarm = 4,
}

/// <summary>S1F14 COMMACK。</summary>
public static class CommAck
{
    public const byte Accepted = 0;
    public const byte Denied = 1;
}

/// <summary>S1F18 ONLACK。</summary>
public static class OnlineAck
{
    public const byte Accepted = 0;
    public const byte NotAllowed = 1;
    public const byte AlreadyOnline = 2;
}
