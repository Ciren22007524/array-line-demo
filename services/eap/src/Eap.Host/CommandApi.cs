using System.Security.Cryptography;
using System.Text;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Http;

namespace Eap.Host;

/// <summary>
/// EAP 指令 HTTP（ASP.NET Core minimal API）。只供 monitor 使用：Bearer service token 驗證、預設只綁 127.0.0.1。
/// POST /lots {lotId, waferIds, ppid}；POST /commands/{start|pause|resume} {lotId}；GET /health。
/// 配方：GET /recipes；POST /recipes/{ppid}/upload、/recipes/{ppid}/download、/recipes/{ppid}/versions/{version}/approve {actor}。
/// </summary>
public static class CommandApi
{
    public sealed record LotRequest(string? LotId, string[]? WaferIds, string? Ppid);
    public sealed record CommandRequest(string? LotId);
    public sealed record ActorRequest(string? Actor);

    public static WebApplication Create(CommandService commands, EquipmentLink link, string url, string token)
    {
        if (token.Length < 32)
            throw new ArgumentException("EAP service token must contain at least 32 characters");
        var builder = WebApplication.CreateSlimBuilder();
        builder.WebHost.UseUrls(url);
        var app = builder.Build();
        var expected = Encoding.UTF8.GetBytes("Bearer " + token);
        app.Use(async (context, next) =>
        {
            if (context.Request.Path != "/health")
            {
                var supplied = Encoding.UTF8.GetBytes(context.Request.Headers.Authorization.ToString());
                if (!CryptographicOperations.FixedTimeEquals(supplied, expected))
                {
                    context.Response.StatusCode = StatusCodes.Status401Unauthorized;
                    await context.Response.WriteAsJsonAsync(new { error = "unauthorized" });
                    return;
                }
            }
            await next();
        });
        app.MapGet("/health", () => Results.Json(new { service = "eap", online = link.IsOnline, status = link.Status }));
        app.MapPost("/lots", (LotRequest request) => Reply(commands.RegisterLot(
            new LotPlan(request.LotId ?? "", request.Ppid ?? "", request.WaferIds ?? []))));
        app.MapPost("/commands/{name}", async (string name, CommandRequest request, CancellationToken cancellation) =>
        {
            var rcmd = name.ToUpperInvariant();
            if (rcmd is not ("START" or "PAUSE" or "RESUME"))
                return Results.Json(new { error = "unknown_command" }, statusCode: StatusCodes.Status404NotFound);
            return Reply(await commands.ExecuteAsync(rcmd, request.LotId ?? "", cancellation));
        });
        app.MapGet("/recipes", async (CancellationToken cancellation) =>
            Results.Json(new { recipes = await commands.RecipesAsync(cancellation) }));
        app.MapPost("/recipes/{ppid}/upload", (string ppid, ActorRequest request, CancellationToken cancellation) => Recipe(async () =>
        {
            var (version, created) = await commands.UploadAsync(ppid, request.Actor ?? "", cancellation);
            return Results.Json(new { version, created }, statusCode: created ? StatusCodes.Status201Created : StatusCodes.Status200OK);
        }));
        app.MapPost("/recipes/{ppid}/versions/{version:int}/approve", (string ppid, int version, ActorRequest request) =>
            Recipe(() => Task.FromResult(Results.Json(new { version = commands.Approve(ppid, version, request.Actor ?? "") }))));
        app.MapPost("/recipes/{ppid}/download", (string ppid, ActorRequest request, CancellationToken cancellation) =>
            Recipe(async () => Results.Json(new { version = await commands.DownloadAsync(ppid, request.Actor ?? "", cancellation) })));
        return app;
    }

    private static async Task<IResult> Recipe(Func<Task<IResult>> action)
    {
        try
        {
            return await action();
        }
        catch (RecipeException error)
        {
            return Results.Json(new { error = error.Error, reason = error.Message }, statusCode: error.Status);
        }
    }

    private static IResult Reply(CommandResult result) =>
        Results.Json(new { ok = result.Status == 200, error = result.Error, hcack = result.Hcack, reason = result.Reason }, statusCode: result.Status);
}
