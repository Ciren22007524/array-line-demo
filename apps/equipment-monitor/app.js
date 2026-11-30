'use strict';
const $ = id => document.getElementById(id);
let names = ['入料', '搬送', '製程入口', '製程出口', '檢查', '出料'];
let state = null, busy = false, connected = false, messageTimer;
let loginSession = null;
// 同源部署時為空字串；前後分離（Cloudflare Pages）時由 config.js 指定後端 API 網址。
const API = String(window.ARRAY_API_BASE || '').replace(/\/$/, '');
const esc = text => String(text ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
const time = seconds => seconds ? new Date(seconds * 1000).toLocaleTimeString('zh-TW', {hour12:false}) : '—';
const fixed = value => Number(value).toFixed(1);

function notify(text, error=false) {
  clearTimeout(messageTimer);
  $('message').textContent = text;
  $('message').classList.toggle('error', error);
  $('message').hidden = false;
  messageTimer = setTimeout(() => { $('message').hidden = true; }, 7000);
}

async function request(path, payload) {
  const response = await fetch(API + path, {method:payload === undefined ? 'GET' : 'POST',
    credentials:API ? 'omit' : 'same-origin',
    headers:payload === undefined ? {} : {'Content-Type':'application/json', 'X-CSRF-Token':loginSession?.csrfToken || ''},
    body:payload === undefined ? undefined : JSON.stringify(payload), signal:AbortSignal.timeout(10000)});
  const result = await response.json();
  if (response.status === 401) { location.replace('/login'); throw new Error('登入已逾時'); }
  if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`);
  return result;
}

async function command(name, payload={}) {
  if (busy || !connected) return;
  busy = true;
  updateControls();
  try {
    state = await request('/api/commands/' + name, payload);
    render();
    notify(state.mes.error ? `已記錄操作；MES 待同步：${state.mes.error}` : ({reset:'展示已重置，可建立新批次',new:'展示批次已建立',start:'已開始流片',pause:'已暫停',release:'已記錄複判並 release，請手動開始流片',settings:'展示門檻已儲存',fault:'模擬故障狀態已更新'}[name] || '操作完成'), !!state.mes.error);
  } catch(error) { notify(error.message, true); }
  finally { busy = false; updateControls(); }
}

function updateControls() {
  const run = state?.run, alarms = state?.alarms.filter(a => !a.resolvedAt) || [];
  const locked = busy || !connected;
  $('new').disabled = locked || !!(run && !(run.wafers.every(w => w.completed) && state.mes.actual === 'COMPLETED'));
  $('start').disabled = locked || !run || run.running || !run.connected || alarms.length > 0 || state.mes.actual !== 'ACTIVE' || !!state.mes.error;
  $('pause').disabled = locked || !run || !run.running;
  $('release').disabled = locked || !run || !!run.fault || !run.connected || !alarms.length || state.mes.actual !== 'HELD' || !!state.mes.error;
  $('save-settings').disabled = locked || !!run?.running || alarms.length > 0;
  document.querySelectorAll('.fault').forEach(button => { button.disabled = locked || !run || run.wafers.every(w => w.completed); });
  $('export').disabled = !state?.events.length;
}

function waferLocation(wafer) {
  if (wafer.completed) return '出料完成';
  if (wafer.position < 0) return '入料匣待機';
  if (wafer.position % 2 === 0) return `S0${wafer.position / 2 + 1} · ${names[wafer.position / 2]}`;
  return wafer.position === 11 ? '出料搬送中' : `${names[Math.floor(wafer.position / 2)]} → ${names[Math.ceil(wafer.position / 2)]}`;
}

function render() {
  if (!state) return;
  const run = state.run, now = state.now, settings = state.settings;
  const layout = run?.sensors || state.layout;
  names = layout.map(s => s.name);
  const alarms = state.alarms.filter(a => !a.resolvedAt);
  const stale = run && (!connected || !run.connected || now - run.lastSeen >= settings.staleSeconds);
  $('connection').textContent = stale ? 'Sensor 資料過期' : run && !run.connected ? 'Sensor 連線中斷' : '監控連線正常';
  $('connection').className = 'badge ' + (stale || run && !run.connected ? 'warn' : 'good');
  $('machine-state').textContent = !connected ? '狀態未知' : !run ? '待建立批次' : stale ? '位置資料過期' : alarms.length ? '異常暫停' : state.mes.error ? 'MES 待同步' : run.wafers.every(w => w.completed) ? '流片完成' : run.running ? '運轉中' : '已暫停';
  $('machine-caption').textContent = !run ? '準備開始展示' : alarms.length ? '請解除故障並人工複判' : run.running ? '模擬 sensor 正在產生事件' : '等待操作人員指令';
  $('inflight').textContent = run?.wafers.filter(w => w.position >= 0 && !w.completed).length || 0;
  $('completed').textContent = run?.wafers.filter(w => w.completed).length || 0;
  $('alarm-count').innerHTML = alarms.length + '<small> 件</small>';
  $('alarm-count').style.color = alarms.length ? 'var(--amber)' : '';
  $('lot-label').textContent = run?.lotId || '尚未建立展示批次';
  $('mes-label').textContent = state.mes.error ? 'MES 連線或狀態待確認' : 'MES · ' + (state.mes.actual || '尚未建立批次');
  $('mes-label').title = state.mes.error || '';
  $('flow-track').classList.toggle('stale', !!stale);
  $('flow-track').innerHTML = names.map((name, index) => {
    const wafer = run?.wafers.find(w => !w.completed && w.position === index * 2);
    const alarm = alarms.some(a => a.waferId === wafer?.id && wafer);
    const warning = stale || alarm;
    return `<article class="station"><div class="station-number"><span>0${index+1}</span><span>→</span></div><div class="station-box ${wafer ? 'occupied' : ''} ${warning ? 'alarm' : ''}"><div class="wafer-icon" aria-hidden="true"></div><div class="station-name">${esc(name)}</div><div class="station-module">${esc(layout[index].module)}</div></div><div class="sensor-status ${warning ? 'warning' : wafer ? 'on' : ''}"><i class="dot ${warning ? 'amber' : wafer ? 'cyan' : 'grey'}"></i>S0${index+1} · ${stale ? 'UNKNOWN' : wafer ? 'ON' : 'OFF'}</div><div class="station-wafer">${wafer ? esc(wafer.id.slice(-11)) : '—'}</div></article>`;
  }).join('');
  $('heartbeat').textContent = run ? `${stale ? '資料過期 · 最後' : 'Sensor 心跳'} ${time(run.lastSeen)}` : '等待 sensor 心跳';
  $('wafer-count').textContent = `${run?.wafers.length || 0} WAFERS`;
  if (run) $('wafers').innerHTML = run.wafers.map(w => `<tr><td><span class="wafer-id">${esc(w.id)}</span><span class="slot">SLOT ${String(w.slot).padStart(2,'0')}</span></td><td>${esc(waferLocation(w))}${stale ? '<span class="slot">最後已知位置</span>' : ''}</td><td><span class="badge ${stale || alarms.length ? 'warn' : w.completed ? 'neutral' : 'good'}">${stale ? '資料過期' : w.completed ? '已完成' : alarms.length ? '暫停' : w.position < 0 ? '待進料' : w.position % 2 ? '移動中' : 'Sensor 確認'}</span></td><td class="mono">${time(w.since)}</td></tr>`).join('');
  const reading = run?.measurement;
  $('temperature').textContent = reading ? fixed(reading.value) : '—';
  const beyond = reading && (reading.value < settings.lower || reading.value > settings.upper);
  $('measurement-status').textContent = !reading ? '等待量測' : beyond ? '超出門檻' : '範圍內';
  $('measurement-status').className = 'badge ' + (!reading ? 'neutral' : beyond ? 'warn' : 'good');
  $('measurement-time').textContent = reading ? time(reading.at) : '尚無量測';
  $('limits-label').textContent = `下限 ${settings.lower}°C / 上限 ${settings.upper}°C`;
  const values = state.events.filter(e => e.kind === 'MEASUREMENT' && run?.wafers.some(w => w.id === e.waferId)).reverse().map(e => e.value);
  const min = Math.min(settings.lower - 2, ...values), max = Math.max(settings.upper + 2, ...values);
  $('chart-line').setAttribute('points', values.flatMap((v,i) => {const x=values.length===1?180:i*360/(values.length-1),y=90-84*(v-min)/(max-min);return values.length===1?[`${x-2},${y}`,`${x+2},${y}`]:[`${x},${y}`];}).join(' '));
  $('chart-line').style.stroke = beyond ? 'var(--amber)' : 'var(--cyan)';
  $('alarms').innerHTML = alarms.length ? alarms.map(a => `<article class="alarm-item">${esc(a.message)}<p>${esc(a.code)} · ${esc(a.waferId || '設備')} · ${time(a.at)}</p></article>`).join('') : '<div class="all-clear"><span>✓</span><div>目前沒有待處理異常<p>異常發生後，會保留事件並暫停流片。</p></div></div>';
  const eap = state?.mode === 'EAP';
  document.querySelectorAll('.eap-only').forEach(element => { element.hidden = !eap; });
  $('eap-note').hidden = !eap;
  const faultNames = eap
    ? {jam:'機台 S03 卡片：機台送 S5F1 WAFER_JAM，EAP 轉成警報並要求 hold',measurement:'機台下一筆 S04 量測回報 38°C，由 FDC 判定超限',
       disconnect:'機台主動斷開 HSMS；EAP 重連前心跳中斷，逾時後要求 hold','recipe-tamper':'機台上的 PH-DEMO-A 配方遭改動；開工前 RMS 檢查會擋下'}
    : {jam:'S03 卡片：sensor 將持續 ON，達占用秒數後觸發 hold',measurement:'下一筆 S04 量測為展示超限值 38°C',disconnect:'Sensor 心跳已中斷；逾時後位置標示過期並要求 hold'};
  $('fault-label').textContent = faultNames[run?.fault] || '未注入故障';
  document.querySelectorAll('.fault').forEach(button => button.classList.toggle('selected', button.dataset.fault === run?.fault));
  if (!document.querySelector('#settings-form:focus-within')) {
    for (const [id,key] of [['lower','lower'],['upper','upper'],['dwell','dwellSeconds'],['stale','staleSeconds']]) $(id).value = settings[key];
  }
  $('event-rows').innerHTML = state.events.length ? state.events.map(e => `<tr><td class="mono">${time(e.at)}</td><td><span class="event-kind ${e.kind==='ALARM'?'alarm':''}">${esc(e.kind)}</span></td><td class="mono">${esc(e.waferId || e.lotId || '—')}</td><td>${esc(eventDetail(e))}</td></tr>`).join('') : '<tr><td colspan="4" class="empty">等待第一筆 sensor 事件。</td></tr>';
  updateControls();
}

function eventDetail(e) {
  if (e.kind === 'OPERATOR_COMMAND') return `${({new:'建立批次',start:'開始流片',pause:'暫停流片',release:'複判放行',settings:'修改門檻',fault:'模擬故障'}[e.command] || e.command)} · ${e.actor}`;
  if (e.kind === 'SENSOR') return `${e.sensorId} ${e.edge === 'ON' ? '感應有片' : '感應離片'} · ${e.edge}`;
  if (e.kind === 'MEASUREMENT') return `展示溫度 ${fixed(e.value)} ${e.unit}`;
  if (e.kind === 'ALARM') return e.message;
  if (e.kind === 'FAULT') return ({jam:'注入 S03 卡片',measurement:'注入量測超限',disconnect:'中斷 sensor 心跳',clear:'解除模擬故障'}[e.type]);
  if (e.kind.startsWith('MES_')) return `MES 已確認 ${e.status}`;
  if (e.kind === 'RELEASE_REQUEST') return e.reason;
  return ({RUN_CREATED:'建立 3 片展示批次',RUN_COMPLETE:'所有片號已出料，要求 MES 完站',START:'開始 / 恢復流片',PAUSE:'操作人員暫停',SETTINGS:'更新展示 FDC 門檻'}[e.kind] || e.kind);
}

async function poll() {
  if (!busy) {
    try {
      state = await request('/api/state'); connected = true;
      document.body.classList.remove('connection-lost'); $('offline').hidden = true;
      render();
    } catch(error) {
      connected = false; document.body.classList.add('connection-lost'); $('offline').hidden = false;
      render();
      $('connection').textContent = '監控連線中斷'; $('connection').className = 'badge warn';
      updateControls();
    }
  }
  setTimeout(poll, 1000);
}
for (const name of ['new','start','pause']) $(name).addEventListener('click', () => command(name));
document.querySelectorAll('.fault').forEach(button => button.addEventListener('click', () => command('fault',{type:button.dataset.fault})));
$('release-form').addEventListener('submit', event => { event.preventDefault(); command('release', {reason:$('reason').value}); });
$('settings-form').addEventListener('submit', event => { event.preventDefault(); command('settings', {lower:Number($('lower').value),upper:Number($('upper').value),dwellSeconds:Number($('dwell').value),staleSeconds:Number($('stale').value)}); });
$('export').addEventListener('click', () => {
  const blob = new Blob([JSON.stringify(state.events,null,2)], {type:'application/json'});
  const url = URL.createObjectURL(blob), a = document.createElement('a'); a.href=url; a.download='array-monitor-events.json'; a.click(); setTimeout(() => URL.revokeObjectURL(url),1000);
});
function clock(){ $('clock').textContent = new Date().toLocaleString('zh-TW',{hour12:false}); }
clock(); setInterval(clock,1000);
async function initialize() {
  try {
    loginSession = await request('/api/auth/session');
    $('signed-in-user').textContent = loginSession.user.name || loginSession.user.email || loginSession.user.sub;
    $('signed-in-user').title = [loginSession.user.email, loginSession.user.sub].filter(Boolean).join(' · ');
    if (loginSession.demoMode) {
      $('demo-banner').hidden = false;
      document.querySelector('.demo-tag').textContent = loginSession.publicDemo ? 'PUBLIC DEMO' : 'DEMO MODE';
      $('logout').hidden = true;
    }
    if (loginSession.publicDemo) {
      const minutes = Math.round((loginSession.idleResetSeconds || 600) / 60);
      $('demo-banner').textContent = `PUBLIC DEMO · 公開展示，免登入；所有訪客共用同一條模擬產線，${minutes} 分鐘沒有操作會自動重置。`;
      $('demo-reset').hidden = false;
    }
    poll();
  } catch(error) { notify('登入服務暫時無法使用，請重新整理。', true); }
}
$('demo-reset').addEventListener('click', () => command('reset'));
$('logout').addEventListener('click', async () => {
  try { await request('/auth/logout', {}); location.replace('/login'); }
  catch(error) { notify(error.message, true); }
});
initialize();
