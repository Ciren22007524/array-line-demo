"""檢查站（S05）的模擬檢查結果：依片號決定的假缺陷，不是真實 AOI 資料。

演算法刻意只用 32 位元整數運算，C# 模擬機台（Equipment.Simulator/Inspection.cs）逐行對應，
由 scripts/export_equipment_trace.py 產生的 fixture 做雙語言對照測試。

- 座標單位 mm，原點在基板左下角；基板尺寸為展示值。
- 一般情況每片 0–3 顆隨機缺陷；particle 故障時再加 12 顆集中在一處的微粒，模擬機台內部污染。
- 機台只回報「看到什麼」；面板是否 NG 由缺陷檢查服務判定。
"""

SUBSTRATE = {'width': 1500, 'height': 1850}
TYPES = ('PARTICLE', 'PARTICLE', 'PARTICLE', 'PARTICLE', 'PARTICLE', 'MURA', 'MURA', 'OPEN', 'OPEN', 'SHORT')
MASK = 0xFFFFFFFF
BURST = 12


def seed(text):
    """FNV-1a 32 位元。"""
    value = 0x811C9DC5
    for byte in text.encode('utf-8'):
        value = ((value ^ byte) * 0x01000193) & MASK
    return value or 1


class Random:
    """xorshift32；與 C# 版本相同的整數序列。"""

    def __init__(self, text):
        self.state = seed(text)

    def next(self):
        x = self.state
        x ^= (x << 13) & MASK
        x ^= x >> 17
        x ^= (x << 5) & MASK
        self.state = x
        return x


def inspect(wafer_id, particle=False):
    rng = Random(wafer_id)
    defects = []
    for _ in range(rng.next() % 4):
        defects.append({'x': rng.next() % SUBSTRATE['width'], 'y': rng.next() % SUBSTRATE['height'],
                        'type': TYPES[rng.next() % len(TYPES)], 'sizeUm': 5 + rng.next() % 96})
    if particle:
        cx = 200 + rng.next() % 1100
        cy = 200 + rng.next() % 1450
        for _ in range(BURST):
            defects.append({'x': cx - 60 + rng.next() % 121, 'y': cy - 60 + rng.next() % 121,
                            'type': 'PARTICLE', 'sizeUm': 20 + rng.next() % 80})
    return defects
