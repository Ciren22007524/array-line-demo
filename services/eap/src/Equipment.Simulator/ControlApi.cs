using Eap.Contracts;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Http;

namespace Equipment.Simulator;

/// <summary>
/// 展示用故障注入介面（真實機台與 EAP 都不會有此介面）。預設只綁 127.0.0.1:8084。
/// POST /faults {"type":"jam|measurement|particle|disconnect|recipe-tamper|clear","seconds":15}
/// </summary>
public static class ControlApi
{
    public const string Notice = "demo fault injection only; real equipment and EAP have no such interface";

    public sealed record FaultRequest(string? Type, double? Seconds);

    public static WebApplication Create(EquipmentServer server, SecsLog log, string url, string[]? args = null)
    {
        var builder = WebApplication.CreateSlimBuilder(args ?? []);
        builder.WebHost.UseUrls(url);
        var app = builder.Build();
        Map(app, server, log);
        return app;
    }

    public static void Map(WebApplication app, EquipmentServer server, SecsLog log)
    {
        app.MapGet("/state", () =>
        {
            lock (server.State.Sync)
                return Results.Json(new
                {
                    notice = Notice, equipmentId = EquipmentInfo.EquipmentId,
                    processState = server.State.ProcessState.ToString().ToUpperInvariant(),
                    lotId = server.State.LotId, ppid = server.State.CurrentPpid, fault = server.Process.Fault,
                    communicating = server.State.Communicating, spooled = server.SpooledCount,
                    recipes = server.State.Recipes.Keys.Order().ToArray(),
                    positions = server.Process.Run?.Wafers.Select(w => w.Position).ToArray(),
                });
        });
        app.MapPost("/faults", async (FaultRequest request) =>
        {
            var type = request.Type;
            switch (type)
            {
                case "jam" or "measurement" or "particle":
                    server.Process.Fault = type;
                    break;
                case "recipe-tamper":
                    lock (server.State.Sync)
                        server.State.Recipes["PH-DEMO-A"] = Recipes.Tampered(server.State.Recipes["PH-DEMO-A"]);
                    break;
                case "disconnect":
                    var seconds = Math.Clamp(request.Seconds ?? 15, 1, 300);
                    await server.DisconnectForAsync(TimeSpan.FromSeconds(seconds));
                    break;
                case "clear":
                    server.Process.Fault = null;
                    lock (server.State.Sync)
                    {
                        server.State.Recipes.Clear();
                        foreach (var (ppid, body) in Recipes.Defaults())
                            server.State.Recipes[ppid] = body;
                    }
                    break;
                default:
                    return Results.Json(new { error = "unknown_fault", allowed = new[] { "jam", "measurement", "particle", "disconnect", "recipe-tamper", "clear" } },
                        statusCode: StatusCodes.Status400BadRequest);
            }
            log.Event("equipment.fault", new() { ["type"] = type, ["notice"] = Notice });
            return Results.Json(new { ok = true, type, notice = Notice });
        });
    }
}
