using System.Collections.Concurrent;
using System.Security.Cryptography;
using System.Text;
using Eap.Contracts;
using Secs4Net;
using static Secs4Net.Item;

namespace Eap.Host;

/// <summary>EAP 保存的配方 golden checksum（SHA-256 of PPBODY，UTF-8）。開工前與機台上的配方內容比對。</summary>
public static class GoldenRecipes
{
    public static readonly IReadOnlyDictionary<string, string> Sha256 = new Dictionary<string, string>
    {
        ["PH-DEMO-A"] = "4ce374b20c9244406b887d79e0b04e2e996bd4b080d80c69461c55ad3ea6f99a",
        ["PH-DEMO-B"] = "31e5bd5688b3857bd27aa2eb54b3fa5d3e543ddfb25e22b7e36be0eb8eea3408",
    };

    public static string Hash(string body) => Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(body)));
}

/// <summary>上層（monitor）登記的批次；實際開工在 START 時才送給機台。</summary>
public sealed record LotPlan(string LotId, string Ppid, IReadOnlyList<string> WaferIds);

/// <summary>指令結果：HTTP 狀態碼、HCACK 與原因，供 monitor 顯示。</summary>
public sealed record CommandResult(int Status, string? Error, byte? Hcack, string Reason)
{
    public static CommandResult Ok(byte hcack = HcAck.Ok) => new(200, null, hcack, HcAck.Describe(hcack));
}

/// <summary>
/// 指令路徑：monitor → EAP HTTP → S2F41。START 前先做 RMS 檢查：S7F19 確認機台有該 PPID、
/// S7F5 下載內容計算 SHA-256 並與 golden 比對；不通過就不送 START，並發布 RMS_CHECK 事件。
/// </summary>
public sealed class CommandService(EquipmentLink link, IEventSink events, EventSequencer sequence, SecsLog log)
{
    private readonly ConcurrentDictionary<string, LotPlan> lots = new();
    private readonly SemaphoreSlim serial = new(1, 1);

    public CommandResult RegisterLot(LotPlan lot)
    {
        if (lot.LotId.Length is 0 or > 64 || lot.WaferIds.Count != 3 || lot.WaferIds.Any(id => id.Length is 0 or > 64)
            || !GoldenRecipes.Sha256.ContainsKey(lot.Ppid))
            return new(400, "invalid_lot", null, "lotId, three waferIds and a known ppid are required");
        lots[lot.LotId] = lot;
        log.Event("eap.lot_registered", new() { ["lotId"] = lot.LotId, ["ppid"] = lot.Ppid });
        return CommandResult.Ok();
    }

    public async Task<CommandResult> ExecuteAsync(string rcmd, string lotId, CancellationToken cancellation)
    {
        if (!lots.TryGetValue(lotId, out var lot))
            return new(404, "unknown_lot", null, $"lot {lotId} is not registered");
        if (!link.IsOnline)
            return new(503, "equipment_offline", null, "equipment is not connected");
        await serial.WaitAsync(cancellation);
        try
        {
            if (rcmd == Rcmd.Start && await CheckRecipeAsync(lot, cancellation) is { } failed)
                return failed;
            var parameters = rcmd == Rcmd.Start
                ? L(L(A("LOTID"), A(lot.LotId)), L(A("PPID"), A(lot.Ppid)), L(A("WAFERIDS"), L(lot.WaferIds.Select(id => A(id)))))
                : L();
            using var reply = await link.SendAsync(new SecsMessage(2, 41, true) { Name = "HostCommandSend", SecsItem = L(A(rcmd), parameters) }, cancellation);
            var hcack = reply.SecsItem is { Format: SecsFormat.List, Count: 2 } body ? body[0].FirstValue<byte>() : byte.MaxValue;
            var cpacks = reply.SecsItem is { Count: 2 } items
                ? string.Join(", ", items[1].Items.Select(p => $"{p[0].GetString()}={p[1].FirstValue<byte>()}"))
                : "";
            log.Event("eap.host_command", new() { ["rcmd"] = rcmd, ["lotId"] = lotId, ["hcack"] = hcack, ["cpack"] = cpacks });
            return hcack == HcAck.Ok
                ? CommandResult.Ok()
                : new(409, "equipment_rejected", hcack, HcAck.Describe(hcack) + (cpacks.Length > 0 ? $" ({cpacks})" : ""));
        }
        catch (Exception error) when (error is SecsException or InvalidOperationException or HandshakeException)
        {
            return new(503, "equipment_unavailable", null, error.Message);
        }
        finally
        {
            serial.Release();
        }
    }

    /// <summary>回傳 null 表示通過；否則為要回給呼叫端的失敗結果。</summary>
    private async Task<CommandResult?> CheckRecipeAsync(LotPlan lot, CancellationToken cancellation)
    {
        string? reason = null;
        using (var s7f20 = await link.SendAsync(new SecsMessage(7, 19, true) { Name = "CurrentEPPDRequest" }, cancellation))
        {
            var available = s7f20.SecsItem is { Format: SecsFormat.List } list ? list.Items.Select(i => i.GetString()).ToHashSet() : [];
            if (!available.Contains(lot.Ppid))
                reason = $"recipe {lot.Ppid} is not on the equipment";
        }
        string? actual = null;
        if (reason is null)
        {
            using var s7f6 = await link.SendAsync(new SecsMessage(7, 5, true) { Name = "ProcessProgramRequest", SecsItem = A(lot.Ppid) }, cancellation);
            if (s7f6.SecsItem is { Format: SecsFormat.List, Count: 2 } program)
                actual = GoldenRecipes.Hash(program[1].GetString());
            if (actual is null)
                reason = $"recipe {lot.Ppid} could not be downloaded";
            else if (actual != GoldenRecipes.Sha256[lot.Ppid])
                reason = $"recipe {lot.Ppid} checksum mismatch";
        }
        events.Publish(sequence.Next(EquipmentInfo.EquipmentId, EventKind.RmsCheck, DateTimeOffset.UtcNow) with
        {
            LotId = lot.LotId, Ppid = lot.Ppid, Ok = reason is null, Reason = reason, Secs = new SecsRef(7, 5),
        });
        log.Event("eap.rms_check", new()
        {
            ["lotId"] = lot.LotId, ["ppid"] = lot.Ppid, ["ok"] = reason is null, ["reason"] = reason,
            ["sha256"] = actual, ["golden"] = GoldenRecipes.Sha256[lot.Ppid],
        });
        return reason is null ? null : new(409, "rms_failed", null, reason);
    }
}
