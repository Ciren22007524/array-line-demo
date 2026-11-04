"""Deterministic synthetic sensor transitions; no real equipment connection."""

from copy import deepcopy
import json
from pathlib import Path

SENSORS = json.loads(Path(__file__).with_name('layout.json').read_text())
if (len(SENSORS) != 6 or [s.get('id') for s in SENSORS] != [f'S0{i}' for i in range(1, 7)]
        or any(set(s) != {'id', 'name', 'module'} or any(not isinstance(v, str) or not 1 <= len(v) <= 64
                                                       for v in s.values()) for s in SENSORS)):
    raise ValueError('layout.json requires six ordered sensors S01–S06 with 1–64 character labels')


def new_run(lot_id, now):
    return {
        'lotId': lot_id, 'running': False, 'connected': True, 'lastSeen': now,
        'tick': 0, 'fault': None, 'measurement': None, 'startedAt': now,
        'wafers': [{'id': f'{lot_id}-{n:02}', 'slot': n, 'position': -1,
                    'since': now, 'completed': False} for n in range(1, 4)],
        'sensors': [dict(sensor, enabled=True) for sensor in deepcopy(SENSORS)],
    }


def advance(run, now):
    """A sensor edge, then an unknown position between sensors. One wafer per slot."""
    run['tick'] += 1
    transitions = []
    for wafer in reversed(run['wafers']):
        if wafer['completed']:
            continue
        old = wafer['position']
        if old == -1 and run['tick'] < wafer['slot'] * 3 - 2:
            continue
        # A jam keeps the actual occupied sensor ON; no estimated movement.
        if run['fault'] == 'jam' and old == 4:
            continue
        target = old + 1
        if target < 12 and any(w is not wafer and not w['completed']
                               and w['position'] == target for w in run['wafers']):
            continue
        wafer['position'] = target
        wafer['since'] = now
        wafer['completed'] = target >= 12
        if old >= 0 and old % 2 == 0:
            transitions.append({'waferId': wafer['id'], 'sensorId': SENSORS[old // 2]['id'], 'edge': 'OFF'})
        if target < 12 and target % 2 == 0:
            transitions.append({'waferId': wafer['id'], 'sensorId': SENSORS[target // 2]['id'], 'edge': 'ON'})
    run['lastSeen'] = now
    return transitions
