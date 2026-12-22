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
    /// <summary>GEM Clock，格式 YYYYMMDDhhmmsscc（16 字元）。</summary>
    public const uint Clock = 1006;
    /// <summary>GEM SpoolCountActual（U4）：目前暫存、尚未補送的訊息數。</summary>
    public const uint SpoolCountActual = 1007;
    /// <summary>GEM SpoolCountTotal（U4）：這次暫存期間累計暫存的訊息數，含超過上限被丟棄的。</summary>
    public const uint SpoolCountTotal = 1008;

    /// <summary>S1F3 帶空清單時回報的全部 SVID，順序固定。</summary>
    public static readonly uint[] All = [ControlState, ProcessState, CurrentPpid, StageTemperature, LotId];
}

/// <summary>事件資料變數（DVVAL），只在對應事件發生時有值。</summary>
public static class Dvid
{
    public const uint WaferId = 2001;
    public const uint SensorId = 2002;
    public const uint MeasurementValue = 2003;
    public const uint MeasurementUnit = 2004;
    /// <summary>檢查站找到的缺陷數（U2）。</summary>
    public const uint DefectCount = 2005;
    /// <summary>缺陷清單：&lt;L &lt;L[4] &lt;U2 x_mm&gt; &lt;U2 y_mm&gt; &lt;A type&gt; &lt;U2 size_um&gt;&gt;...&gt;。</summary>
    public const uint DefectList = 2006;
}

/// <summary>集合事件 ID（S6F11）。</summary>
public static class Ceid
{
    public const uint WaferArrived = 100;
    public const uint WaferDeparted = 101;
    public const uint ProcessStarted = 200;
    public const uint ProcessCompleted = 201;
    public const uint MeasurementCollected = 300;
    public const uint ProcessStateChanged = 400;
    /// <summary>片子到檢查站（S05）完成檢查，報告帶缺陷清單。</summary>
    public const uint InspectionCompleted = 500;

    public static readonly uint[] All = [WaferArrived, WaferDeparted, ProcessStarted, ProcessCompleted, MeasurementCollected, ProcessStateChanged, InspectionCompleted];
}

/// <summary>警報 ID（S5F1）。量測超限由 FDC 判斷，不是機台警報。</summary>
public static class Alid
{
    public const uint WaferJam = 1;
    public const uint StageTempSensorFail = 2;

    public static readonly IReadOnlyDictionary<uint, string> Text = new Dictionary<uint, string>
    {
        [WaferJam] = "WAFER_JAM",
        [StageTempSensorFail] = "STAGE_TEMP_SENSOR_FAIL",
    };
}

/// <summary>S2F41 遠端指令。</summary>
public static class Rcmd
{
    public const string Start = "START";
    public const string Pause = "PAUSE";
    public const string Resume = "RESUME";
}

/// <summary>S2F42 HCACK。</summary>
public static class HcAck
{
    public const byte Ok = 0;
    public const byte InvalidCommand = 1;
    public const byte CannotPerformNow = 2;
    public const byte InvalidParameter = 3;
    public const byte AlreadyInState = 5;
    public const byte NoSuchObject = 6;

    public static string Describe(byte code) => code switch
    {
        Ok => "accepted",
        InvalidCommand => "command does not exist",
        CannotPerformNow => "cannot perform now",
        InvalidParameter => "at least one parameter is invalid",
        AlreadyInState => "rejected, already in desired condition",
        NoSuchObject => "no such object exists",
        _ => $"HCACK {code}",
    };
}

/// <summary>S2F42 CPACK（參數錯誤原因）。</summary>
public static class CpAck
{
    public const byte NameDoesNotExist = 1;
    public const byte IllegalValue = 2;
    public const byte IllegalFormat = 3;
}

/// <summary>S2F34 DRACK、S2F36 LRACK、S2F38 ERACK、S5F2／S5F4 ACKC5、S6F12 ACKC6 共用的「接受」值。</summary>
public static class Ack
{
    public const byte Accepted = 0;
}

/// <summary>S7F4 ACKC7。</summary>
public static class AckC7
{
    public const byte PermissionNotGranted = 1;
    public const byte LengthError = 2;
    public const byte PpidNotFound = 4;

    public static string Describe(byte code) => code switch
    {
        0 => "accepted",
        PermissionNotGranted => "permission not granted",
        LengthError => "length error",
        PpidNotFound => "PPID not found",
        _ => $"ACKC7 {code}",
    };
}

/// <summary>S6F23 RSDC：要求機台補送或清除暫存訊息。</summary>
public static class Rsdc
{
    public const byte Transmit = 0;
    public const byte Purge = 1;
}

/// <summary>S6F24 RSDA。</summary>
public static class Rsda
{
    public const byte Ok = 0;
    /// <summary>機台忙碌（正在補送），稍後再試。</summary>
    public const byte Busy = 1;
    public const byte NoSpoolData = 2;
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
