using System.Collections.Concurrent;
using Eap.Contracts;
using Secs4Net;
using static Secs4Net.Item;

namespace Eap.Host;

/// <summary>上層（monitor）登記的批次；實際開工在 START 時才送給機台。</summary>
public sealed record LotPlan(string LotId, string Ppid, IReadOnlyList<string> WaferIds);

/// <summary>指令結果：HTTP 狀態碼、HCACK 與原因，供 monitor 顯示。</summary>
public sealed record CommandResult(int Status, string? Error, byte? Hcack, string Reason)
{
    public static CommandResult Ok(byte hcack = HcAck.Ok) => new(200, null, hcack, HcAck.Describe(hcack));
}

/// <summary>配方在機台上的狀態：EquipmentSha256 為 null 代表機台上沒有這個 PPID。</summary>
public sealed record RecipeView(string Ppid, RecipeVersion Golden, IReadOnlyList<RecipeVersion> Versions, bool? OnEquipment,
    string? EquipmentSha256, bool? MatchesGolden, int? EquipmentVersion);

/// <summary>
/// 指令路徑：monitor → EAP HTTP → S2F41。START 前先做 RMS 檢查：S7F19 確認機台有該 PPID、
/// S7F5 取得內容計算 SHA-256 並與 golden 比對；不通過就不送 START，並發布 RMS_CHECK 事件。
/// 配方管理：S7F5 上傳機台配方成為草稿、核准成為 golden、S7F3 把 golden 下載到機台，每個動作發布 RECIPE 事件。
/// 所有對機台的交易共用同一個序列鎖，避免開工檢查與配方下載交錯。
/// </summary>
public sealed class CommandService(EquipmentLink link, IEventSink events, EventSequencer sequence, SecsLog log, RecipeStore recipes)
{
    private readonly ConcurrentDictionary<string, LotPlan> lots = new();
    private readonly SemaphoreSlim serial = new(1, 1);

    public CommandResult RegisterLot(LotPlan lot)
    {
        if (lot.LotId.Length is 0 or > 64 || lot.WaferIds.Count != 3 || lot.WaferIds.Any(id => id.Length is 0 or > 64)
            || !recipes.Contains(lot.Ppid))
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
        var golden = recipes.Golden(lot.Ppid);
        if (reason is null)
        {
            actual = await EquipmentBodyAsync(lot.Ppid, cancellation) is { } body ? RecipeStore.Hash(body) : null;
            if (actual is null)
                reason = $"recipe {lot.Ppid} could not be uploaded";
            else if (actual != golden.Sha256)
                reason = $"recipe {lot.Ppid} checksum mismatch (golden v{golden.Version})";
        }
        events.Publish(sequence.Next(EquipmentInfo.EquipmentId, EventKind.RmsCheck, DateTimeOffset.UtcNow) with
        {
            LotId = lot.LotId, Ppid = lot.Ppid, Ok = reason is null, Reason = reason, Secs = new SecsRef(7, 5),
        });
        log.Event("eap.rms_check", new()
        {
            ["lotId"] = lot.LotId, ["ppid"] = lot.Ppid, ["ok"] = reason is null, ["reason"] = reason,
            ["sha256"] = actual, ["golden"] = golden.Sha256, ["goldenVersion"] = golden.Version,
        });
        return reason is null ? null : new(409, "rms_failed", null, reason);
    }

    /// <summary>S7F5：取得機台上的配方內容；機台沒有該 PPID 時回 null。</summary>
    private async Task<string?> EquipmentBodyAsync(string ppid, CancellationToken cancellation)
    {
        using var s7f6 = await link.SendAsync(new SecsMessage(7, 5, true) { Name = "ProcessProgramRequest", SecsItem = A(ppid) }, cancellation);
        return s7f6.SecsItem is { Format: SecsFormat.List, Count: 2 } program ? program[1].GetString() : null;
    }

    /// <summary>配方主檔與機台現況；機台離線時只回主檔（OnEquipment 等欄位為 null）。</summary>
    public async Task<IReadOnlyList<RecipeView>> RecipesAsync(CancellationToken cancellation)
    {
        Dictionary<string, string?>? equipment = null;
        if (link.IsOnline)
        {
            await serial.WaitAsync(cancellation);
            try
            {
                equipment = [];
                foreach (var ppid in recipes.Ppids)
                    equipment[ppid] = await EquipmentBodyAsync(ppid, cancellation);
            }
            catch (Exception error) when (error is SecsException or InvalidOperationException)
            {
                equipment = null;
            }
            finally
            {
                serial.Release();
            }
        }
        return recipes.Ppids.Select(ppid =>
        {
            var history = recipes.History(ppid);
            var golden = recipes.Golden(ppid);
            if (equipment is null)
                return new RecipeView(ppid, golden, history, null, null, null, null);
            var hash = equipment[ppid] is { } body ? RecipeStore.Hash(body) : null;
            return new RecipeView(ppid, golden, history, hash is not null, hash, hash == golden.Sha256,
                history.FirstOrDefault(v => v.Sha256 == hash)?.Version);
        }).ToArray();
    }

    /// <summary>S7F5 上傳機台上的配方，內容不同於既有版本時建立草稿。</summary>
    public async Task<(RecipeVersion Version, bool Created)> UploadAsync(string ppid, string actor, CancellationToken cancellation)
    {
        Actor(actor);
        recipes.Golden(ppid);
        var body = await OnEquipmentAsync(() => EquipmentBodyAsync(ppid, cancellation), cancellation)
            ?? throw new RecipeException(409, "not_on_equipment", $"recipe {ppid} is not on the equipment");
        var (version, created) = recipes.AddDraft(ppid, body, actor);
        Publish(ppid, "UPLOADED", version, actor, created ? $"上傳機台配方，建立草稿 v{version.Version}" : $"機台配方與 v{version.Version} 相同");
        return (version, created);
    }

    public RecipeVersion Approve(string ppid, int version, string actor)
    {
        Actor(actor);
        var approved = recipes.Approve(ppid, version, actor);
        Publish(ppid, "APPROVED", approved, actor, $"核准 v{approved.Version} 為 golden");
        return approved;
    }

    /// <summary>S7F3 把 golden 下載到機台；ACKC7≠0 時回 409。</summary>
    public async Task<RecipeVersion> DownloadAsync(string ppid, string actor, CancellationToken cancellation)
    {
        Actor(actor);
        var golden = recipes.Golden(ppid);
        var ackc7 = await OnEquipmentAsync(async () =>
        {
            using var s7f4 = await link.SendAsync(new SecsMessage(7, 3, true)
            {
                Name = "ProcessProgramSend", SecsItem = L(A(ppid), A(golden.Body)),
            }, cancellation);
            return s7f4.SecsItem is { Format: SecsFormat.Binary, Count: 1 } ack ? ack.FirstValue<byte>() : byte.MaxValue;
        }, cancellation);
        log.Event("eap.recipe_download", new() { ["ppid"] = ppid, ["version"] = golden.Version, ["ackc7"] = ackc7 });
        if (ackc7 != Ack.Accepted)
            throw new RecipeException(409, "equipment_rejected", $"S7F4 ACKC7={ackc7}（{AckC7.Describe(ackc7)}）");
        Publish(ppid, "DOWNLOADED", golden, actor, $"S7F3 下載 golden v{golden.Version} 到機台");
        return golden;
    }

    private async Task<T> OnEquipmentAsync<T>(Func<Task<T>> transaction, CancellationToken cancellation)
    {
        if (!link.IsOnline)
            throw new RecipeException(503, "equipment_offline", "equipment is not connected");
        await serial.WaitAsync(cancellation);
        try
        {
            return await transaction();
        }
        catch (Exception error) when (error is SecsException or InvalidOperationException)
        {
            throw new RecipeException(503, "equipment_unavailable", error.Message);
        }
        finally
        {
            serial.Release();
        }
    }

    private static void Actor(string actor)
    {
        if (actor.Length is 0 or > 128 || actor.Any(char.IsControl))
            throw new RecipeException(400, "invalid_actor", "actor must be 1-128 characters");
    }

    private void Publish(string ppid, string action, RecipeVersion version, string actor, string reason)
    {
        events.Publish(sequence.Next(EquipmentInfo.EquipmentId, EventKind.Recipe, DateTimeOffset.UtcNow) with
        {
            Ppid = ppid, Action = action, RecipeVersion = version.Version, Sha256 = version.Sha256, Actor = actor, Reason = reason,
            Secs = action switch { "UPLOADED" => new SecsRef(7, 5), "DOWNLOADED" => new SecsRef(7, 3), _ => null },
        });
        log.Event("eap.recipe", new() { ["ppid"] = ppid, ["action"] = action, ["version"] = version.Version, ["actor"] = actor });
    }
}
