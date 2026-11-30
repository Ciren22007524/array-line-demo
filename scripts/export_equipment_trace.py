"""把 simulator/equipment.py 的流片行為輸出成 JSON，供 C# 模擬機台做逐 tick 對照測試。

    python3 scripts/export_equipment_trace.py          # 重新產生 fixture
    python3 scripts/export_equipment_trace.py --check  # CI：確認 fixture 與 Python 行為一致
"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'simulator'))
from equipment import advance, new_run

TARGET = ROOT / 'services/eap/tests/Eap.Tests/fixtures/equipment-trace.json'
# 每個情境：在指定 tick 之前設定故障（None 表示清除）。
SCENARIOS = {
    'normal': {},
    'jam_then_clear': {1: 'jam', 16: None},
    'jam_from_start_of_s03': {6: 'jam', 9: None},
}


def trace(faults, max_ticks=60):
    run = new_run('SIM-TRACE', 0.0)
    ticks = []
    for tick in range(1, max_ticks + 1):
        if tick in faults:
            run['fault'] = faults[tick]
        transitions = advance(run, float(tick * 2))
        ticks.append({'tick': run['tick'], 'fault': run['fault'], 'transitions': transitions,
                      'positions': [w['position'] for w in run['wafers']],
                      'completed': [w['completed'] for w in run['wafers']]})
        if all(w['completed'] for w in run['wafers']):
            break
    return ticks


def build():
    return {'lotId': 'SIM-TRACE', 'tickSeconds': 2,
            'scenarios': {name: {'faults': {str(k): v for k, v in faults.items()}, 'ticks': trace(faults)}
                          for name, faults in SCENARIOS.items()}}


def main():
    text = json.dumps(build(), ensure_ascii=False, indent=1) + '\n'
    if '--check' in sys.argv:
        if TARGET.read_text(encoding='utf-8') != text:
            raise SystemExit(f'{TARGET.relative_to(ROOT)} is out of date; run scripts/export_equipment_trace.py')
        print('equipment trace fixture matches simulator/equipment.py')
        return
    TARGET.write_text(text, encoding='utf-8')
    print(f'wrote {TARGET.relative_to(ROOT)}')


if __name__ == '__main__':
    main()
