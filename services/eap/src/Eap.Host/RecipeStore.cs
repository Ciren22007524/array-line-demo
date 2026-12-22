using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace Eap.Host;

/// <summary>配方版本狀態：DRAFT 待核准、APPROVED 為目前 golden、SUPERSEDED 為被新版取代的舊 golden。</summary>
public static class RecipeStatus
{
    public const string Draft = "DRAFT";
    public const string Approved = "APPROVED";
    public const string Superseded = "SUPERSEDED";
}

public sealed record RecipeVersion(int Version, string Sha256, string Body, string Status, string Source,
    string CreatedBy, DateTimeOffset CreatedAt, string? ApprovedBy = null, DateTimeOffset? ApprovedAt = null);

public sealed class RecipeException(int status, string error, string message) : Exception(message)
{
    public int Status { get; } = status;
    public string Error { get; } = error;
}

/// <summary>
/// RMS 配方主檔：每個 PPID 保存所有版本，核准的版本即為 golden（開工前比對、下載到機台的內容）。
/// 設定檔案路徑時以 JSON 保存（先寫暫存檔再改名，避免寫到一半）；未設定時只在記憶體。
/// 內建基準版本 v1 與模擬機台出廠配方相同，全部是展示用參數。
/// </summary>
public sealed class RecipeStore
{
    public const int MaxBodyLength = 4096;
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web) { WriteIndented = true };
    private readonly Lock gate = new();
    private readonly string? path;
    private readonly Func<DateTimeOffset> clock;
    private readonly Dictionary<string, List<RecipeVersion>> recipes;

    public static readonly IReadOnlyDictionary<string, string> Baseline = new Dictionary<string, string>
    {
        ["PH-DEMO-A"] = """{"ppid":"PH-DEMO-A","exposure":{"doseMj":32,"focusUm":0.0},"stage":{"tempC":23.5},"note":"demo only"}""",
        ["PH-DEMO-B"] = """{"ppid":"PH-DEMO-B","exposure":{"doseMj":36,"focusUm":0.2},"stage":{"tempC":23.5},"note":"demo only"}""",
    };

    public RecipeStore(string? path = null, Func<DateTimeOffset>? clock = null)
    {
        this.path = path;
        this.clock = clock ?? (() => DateTimeOffset.UtcNow);
        if (path is not null && File.Exists(path))
            recipes = JsonSerializer.Deserialize<Dictionary<string, List<RecipeVersion>>>(File.ReadAllText(path), Json)
                ?? throw new InvalidDataException($"Recipe store {path} is empty");
        else
            recipes = Baseline.ToDictionary(item => item.Key, item => new List<RecipeVersion>
            {
                new(1, Hash(item.Value), item.Value, RecipeStatus.Approved, "BASELINE", "system", DateTimeOffset.UnixEpoch,
                    "system", DateTimeOffset.UnixEpoch),
            });
    }

    public static string Hash(string body) => Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(body)));

    public bool Contains(string ppid)
    {
        lock (gate)
            return recipes.ContainsKey(ppid);
    }

    public IReadOnlyList<string> Ppids
    {
        get { lock (gate) return recipes.Keys.Order().ToArray(); }
    }

    public RecipeVersion Golden(string ppid)
    {
        lock (gate)
            return Versions(ppid).Last(v => v.Status == RecipeStatus.Approved);
    }

    public IReadOnlyList<RecipeVersion> History(string ppid)
    {
        lock (gate)
            return Versions(ppid).ToArray();
    }

    /// <summary>從機台上傳的內容建立草稿；內容與既有版本相同時回傳既有版本（created=false）。</summary>
    public (RecipeVersion Version, bool Created) AddDraft(string ppid, string body, string actor)
    {
        if (body.Length is 0 or > MaxBodyLength)
            throw new RecipeException(400, "invalid_recipe", $"recipe body must be 1-{MaxBodyLength} characters");
        lock (gate)
        {
            var versions = Versions(ppid);
            var hash = Hash(body);
            if (versions.FirstOrDefault(v => v.Sha256 == hash) is { } existing)
                return (existing, false);
            var created = new RecipeVersion(versions.Max(v => v.Version) + 1, hash, body, RecipeStatus.Draft, "EQUIPMENT", actor, clock());
            versions.Add(created);
            Save();
            return (created, true);
        }
    }

    /// <summary>核准草稿成為 golden，原本的 golden 改為 SUPERSEDED。</summary>
    public RecipeVersion Approve(string ppid, int version, string actor)
    {
        lock (gate)
        {
            var versions = Versions(ppid);
            var index = versions.FindIndex(v => v.Version == version);
            if (index < 0)
                throw new RecipeException(404, "unknown_version", $"{ppid} v{version} does not exist");
            if (versions[index].Status != RecipeStatus.Draft)
                throw new RecipeException(409, "not_draft", $"{ppid} v{version} is {versions[index].Status}");
            for (var i = 0; i < versions.Count; i++)
                if (versions[i].Status == RecipeStatus.Approved)
                    versions[i] = versions[i] with { Status = RecipeStatus.Superseded };
            versions[index] = versions[index] with { Status = RecipeStatus.Approved, ApprovedBy = actor, ApprovedAt = clock() };
            Save();
            return versions[index];
        }
    }

    private List<RecipeVersion> Versions(string ppid) =>
        recipes.TryGetValue(ppid, out var versions) ? versions : throw new RecipeException(404, "unknown_recipe", $"recipe {ppid} is not managed by RMS");

    private void Save()
    {
        if (path is null)
            return;
        var temporary = path + ".tmp";
        File.WriteAllText(temporary, JsonSerializer.Serialize(recipes, Json));
        File.Move(temporary, path, overwrite: true);
    }
}
