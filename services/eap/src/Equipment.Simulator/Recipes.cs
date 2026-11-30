namespace Equipment.Simulator;

/// <summary>機台上保存的展示配方（PPID → 內容）。內容為自訂的展示參數，不代表任何真實製程。</summary>
public static class Recipes
{
    public static Dictionary<string, string> Defaults() => new()
    {
        ["PH-DEMO-A"] = """{"ppid":"PH-DEMO-A","exposure":{"doseMj":32,"focusUm":0.0},"stage":{"tempC":23.5},"note":"demo only"}""",
        ["PH-DEMO-B"] = """{"ppid":"PH-DEMO-B","exposure":{"doseMj":36,"focusUm":0.2},"stage":{"tempC":23.5},"note":"demo only"}""",
    };

    /// <summary>展示故障 recipe-tamper：在機台上直接改動配方內容，用來展示 RMS 擋下開工。</summary>
    public static string Tampered(string body) => body.Replace("\"doseMj\":32", "\"doseMj\":40");
}
