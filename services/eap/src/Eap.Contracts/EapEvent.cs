using System.Text.Json;
using System.Text.Json.Serialization;

namespace Eap.Contracts;

/// <summary>EAP 發布到 MQTT 的標準事件，格式見 contracts/eap-events.md。</summary>
public sealed record EapEvent
{
    public required string EventId { get; init; }
    /// <summary>EAP 每次啟動產生新的 epoch；同一個 epoch 內 seq 從 1 開始單調遞增。</summary>
    public required string Epoch { get; init; }
    public required long Seq { get; init; }
    public required string EquipmentId { get; init; }
    public required string Kind { get; init; }
    public string? EquipmentTime { get; init; }
    public required string ReceivedAt { get; init; }
    public string? LotId { get; init; }
    public string? WaferId { get; init; }
    public string? SensorId { get; init; }
    public string? Edge { get; init; }
    public double? Value { get; init; }
    public string? Unit { get; init; }
    public uint? Alid { get; init; }
    public string? AlarmText { get; init; }
    public string? ProcessState { get; init; }
    public string? Ppid { get; init; }
    public bool? Connected { get; init; }
    /// <summary>RMS_CHECK：配方檢查是否通過；Reason 為未通過原因。</summary>
    public bool? Ok { get; init; }
    public string? Reason { get; init; }
    /// <summary>RECIPE：UPLOADED、APPROVED、DOWNLOADED。</summary>
    public string? Action { get; init; }
    public int? RecipeVersion { get; init; }
    public string? Sha256 { get; init; }
    /// <summary>RECIPE：執行操作的人（monitor 傳入的登入身分）。</summary>
    public string? Actor { get; init; }
    /// <summary>INSPECTION：檢查站回報的缺陷（座標 mm、尺寸 µm）。</summary>
    public IReadOnlyList<Defect>? Defects { get; init; }
    public SecsRef? Secs { get; init; }

    public static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web)
    {
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
    };

    public string ToJson() => JsonSerializer.Serialize(this, Json);
}

public sealed record SecsRef(int Stream, int Function, uint? Ceid = null);

public sealed record Defect(int X, int Y, string Type, int SizeUm);

/// <summary>事件種類。</summary>
public static class EventKind
{
    public const string Sensor = "SENSOR";
    public const string Measurement = "MEASUREMENT";
    public const string AlarmSet = "ALARM_SET";
    public const string AlarmClear = "ALARM_CLEAR";
    public const string ProcessStarted = "PROCESS_STARTED";
    public const string ProcessCompleted = "PROCESS_COMPLETED";
    public const string ProcessState = "PROCESS_STATE";
    public const string Heartbeat = "HEARTBEAT";
    public const string Connection = "CONNECTION";
    public const string RmsCheck = "RMS_CHECK";
    public const string Inspection = "INSPECTION";
    public const string Recipe = "RECIPE";
}
