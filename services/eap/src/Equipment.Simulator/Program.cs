using Eap.Contracts;
using Equipment.Simulator;

// 模擬曝光機：HSMS Passive，預設 0.0.0.0:5000、DeviceId 0。所有資料皆為展示值。
var port = EquipmentInfo.HsmsPort;
var bind = "0.0.0.0";
var autoRun = args.Contains("--auto-run");
for (var i = 0; i < args.Length - 1; i++)
{
    if (args[i] == "--port") port = int.Parse(args[i + 1]);
    if (args[i] == "--bind") bind = args[i + 1];
}

using var cancellation = new CancellationTokenSource();
Console.CancelKeyPress += (_, e) => { e.Cancel = true; cancellation.Cancel(); };
AppDomain.CurrentDomain.ProcessExit += (_, _) => cancellation.Cancel();

var log = new SecsLog("equipment");
await using var server = new EquipmentServer(port, log, bind, autoRun: autoRun);
server.Start();
try
{
    await Task.Delay(Timeout.Infinite, cancellation.Token);
}
catch (OperationCanceledException)
{
}
