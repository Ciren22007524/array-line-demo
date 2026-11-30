using Eap.Contracts;
using Equipment.Simulator;

// 模擬曝光機：HSMS Passive，預設 0.0.0.0:5000、DeviceId 0；展示用故障注入 HTTP 預設 127.0.0.1:8084。
// 所有資料皆為展示值。
var port = EquipmentInfo.HsmsPort;
var bind = "0.0.0.0";
var control = "http://127.0.0.1:8084";
var autoRun = args.Contains("--auto-run");
for (var i = 0; i < args.Length - 1; i++)
{
    if (args[i] == "--port") port = int.Parse(args[i + 1]);
    if (args[i] == "--bind") bind = args[i + 1];
    if (args[i] == "--control") control = args[i + 1];
}

using var cancellation = new CancellationTokenSource();
Console.CancelKeyPress += (_, e) => { e.Cancel = true; cancellation.Cancel(); };
AppDomain.CurrentDomain.ProcessExit += (_, _) => cancellation.Cancel();

var log = new SecsLog("equipment");
await using var server = new EquipmentServer(port, log, bind, autoRun: autoRun);
server.Start();
await using var api = ControlApi.Create(server, log, control);
await api.StartAsync(cancellation.Token);
log.Event("equipment.control", new() { ["url"] = control, ["notice"] = ControlApi.Notice });
try
{
    await Task.Delay(Timeout.Infinite, cancellation.Token);
}
catch (OperationCanceledException)
{
}
await api.StopAsync(CancellationToken.None);
