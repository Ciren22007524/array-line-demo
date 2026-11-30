"""EAP 模式的資料來源：訂閱 EAP 發布的 MQTT 事件，去重、檢查序號後交給 monitor 套用。

事件格式見 contracts/eap-events.md。monitor 的 FDC 規則與 MES 同步不因資料來源而改變。
"""
from collections import OrderedDict
import json
import queue
from uuid import uuid4

KINDS = {'SENSOR', 'MEASUREMENT', 'ALARM_SET', 'ALARM_CLEAR', 'PROCESS_STARTED', 'PROCESS_COMPLETED',
         'PROCESS_STATE', 'HEARTBEAT', 'CONNECTION'}


class EapEventSource:
    """背景執行緒以 submit 放入原始訊息；monitor 在 pulse 時以 drain 取出已檢查的事件。

    - 同一個 eventId 只處理一次（保留最近 10000 筆）。
    - 同一個 epoch 內 seq 必須遞增，倒退或重複的序號會被記錄並忽略。
    - epoch 改變代表 EAP 重新啟動，序號重新從新 epoch 開始。
    """

    def __init__(self, equipment_id='ARRAY-DEMO-01'):
        self.equipment_id = equipment_id
        self.events_topic = f'array/{equipment_id}/events'
        self.status_topic = f'array/{equipment_id}/status'
        self.inbox = queue.Queue(maxsize=10000)
        self.seen = OrderedDict()
        self.epoch = None
        self.last_seq = 0

    def submit(self, topic, payload):
        try:
            self.inbox.put_nowait((topic, payload))
        except queue.Full:
            pass  # 佇列滿時丟棄；序號跳號會在下一筆事件被記錄

    def drain(self):
        """回傳可套用的事件；被拒絕的事件以 kind=REJECTED 回傳，供 monitor 記錄。"""
        result = []
        while True:
            try:
                topic, payload = self.inbox.get_nowait()
            except queue.Empty:
                return result
            try:
                item = json.loads(payload)
            except (TypeError, ValueError):
                result.append({'kind': 'REJECTED', 'reason': 'invalid_json', 'topic': topic})
                continue
            if not isinstance(item, dict):
                result.append({'kind': 'REJECTED', 'reason': 'invalid_payload', 'topic': topic})
                continue
            if topic == self.status_topic:
                if item.get('state') in ('ONLINE', 'OFFLINE'):
                    result.append({'kind': 'STATUS', 'state': item['state'], 'epoch': item.get('epoch')})
                continue
            result.extend(self._accept(item))

    def _accept(self, item):
        event_id, epoch, seq, kind = item.get('eventId'), item.get('epoch'), item.get('seq'), item.get('kind')
        if (not isinstance(event_id, str) or not isinstance(epoch, str) or not isinstance(seq, int)
                or isinstance(seq, bool) or kind not in KINDS or item.get('equipmentId') != self.equipment_id):
            return [{'kind': 'REJECTED', 'reason': 'invalid_event', 'eventId': event_id, 'seq': seq}]
        if event_id in self.seen:
            return [{'kind': 'REJECTED', 'reason': 'duplicate', 'eventId': event_id, 'seq': seq}]
        notes = []
        if epoch != self.epoch:
            if self.epoch is not None:
                notes.append({'kind': 'EAP_RESTARTED', 'previousEpoch': self.epoch, 'epoch': epoch})
            self.epoch, self.last_seq = epoch, 0
        elif seq <= self.last_seq:
            return [{'kind': 'REJECTED', 'reason': 'seq_regressed', 'eventId': event_id, 'seq': seq,
                     'lastSeq': self.last_seq}]
        if seq != self.last_seq + 1 and self.last_seq:
            notes.append({'kind': 'SEQ_GAP', 'expected': self.last_seq + 1, 'seq': seq})
        self.last_seq = seq
        self.seen[event_id] = True
        while len(self.seen) > 10000:
            self.seen.popitem(last=False)
        return notes + [item]


def start_mqtt(source, host, port):
    """以 paho-mqtt 背景執行緒訂閱事件與狀態；斷線時自動重連。"""
    import paho.mqtt.client as mqtt
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f'monitor-{uuid4().hex[:8]}')

    def connected(client, userdata, flags, reason, properties):
        client.subscribe([(source.events_topic, 1), (source.status_topic, 1)])

    client.on_connect = connected
    client.on_message = lambda client, userdata, message: source.submit(message.topic, message.payload)
    client.reconnect_delay_set(min_delay=1, max_delay=10)
    client.connect_async(host, port)
    client.loop_start()
    return client
