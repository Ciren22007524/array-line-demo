using System.Text;
using Eap.Contracts;

namespace Equipment.Simulator;

/// <summary>
/// 檢查站（S05）的展示檢查結果，逐行對應 simulator/inspection.py（FNV-1a 種子＋xorshift32），
/// 由 fixtures/inspection-defects.json 對照測試確保兩邊產生相同缺陷。不是真實 AOI 資料。
/// </summary>
public static class Inspection
{
    public const int Width = 1500;
    public const int Height = 1850;
    public const int Burst = 12;
    private static readonly string[] Types = ["PARTICLE", "PARTICLE", "PARTICLE", "PARTICLE", "PARTICLE", "MURA", "MURA", "OPEN", "OPEN", "SHORT"];

    public static uint Seed(string text)
    {
        var value = 0x811C9DC5u;
        foreach (var b in Encoding.UTF8.GetBytes(text))
            value = unchecked((value ^ b) * 0x01000193u);
        return value == 0 ? 1 : value;
    }

    public static IReadOnlyList<Defect> Inspect(string waferId, bool particle = false)
    {
        var state = Seed(waferId);
        uint Next()
        {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            return state;
        }
        var defects = new List<Defect>();
        var count = Next() % 4;
        for (var i = 0; i < count; i++)
        {
            var x = (int)(Next() % Width);
            var y = (int)(Next() % Height);
            var type = Types[Next() % (uint)Types.Length];
            defects.Add(new Defect(x, y, type, (int)(5 + Next() % 96)));
        }
        if (particle)
        {
            var cx = (int)(200 + Next() % 1100);
            var cy = (int)(200 + Next() % 1450);
            for (var i = 0; i < Burst; i++)
            {
                var x = cx - 60 + (int)(Next() % 121);
                var y = cy - 60 + (int)(Next() % 121);
                defects.Add(new Defect(x, y, "PARTICLE", (int)(20 + Next() % 80)));
            }
        }
        return defects;
    }
}
