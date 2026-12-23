'use strict';
const $ = id => document.getElementById(id);
let names = ['入料', '搬送', '製程入口', '製程出口', '檢查', '出料'];
let state = null, busy = false, connected = false, messageTimer;
let loginSession = null;
let quality = {key: null, lot: null, wafer: null, selected: null, layout: null, loading: false};
let analytics = {key: null, data: null, review: null, loading: false};
let recipes = {items: null, fetchedAt: 0, loading: false, busy: false, error: null};
let followUp = {cases: [], selected: null, detail: null, fetchedAt: 0, loading: false, busy: false};
const DEFECT_TYPES = ['PARTICLE', 'MURA', 'OPEN', 'SHORT'];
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

// 角色只影響按鈕是否可按；伺服器端同樣檢查，前端無法略過。
const engineer = () => (loginSession?.roles || []).includes('ENGINEER');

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
    notify(state.mes.error ? `已記錄操作；MES 待同步：${state.mes.error}` : ({reset:'展示已重置，可建立新批次',new:'展示批次已建立',start:'已開始流片',pause:'已暫停',release:'已記錄複判並 release，請手動開始流片',split:'異常片已拆成子批，母批仍待複判',rework:'已送重工，請手動開始流片',settings:'展示門檻已儲存',fault:'模擬故障狀態已更新'}[name] || '操作完成'), !!state.mes.error);
  } catch(error) { notify(error.message, true); }
  finally { busy = false; updateControls(); }
}

function updateControls() {
  const run = state?.run, alarms = state?.alarms.filter(a => !a.resolvedAt) || [];
  const locked = busy || !connected;
  $('new').disabled = locked || !!(run && !(run.wafers.every(w => w.completed) && state.mes.actual === 'COMPLETED'));
  $('start').disabled = locked || !run || run.running || !run.connected || alarms.length > 0 || state.mes.actual !== 'ACTIVE' || !!state.mes.error;
  $('pause').disabled = locked || !run || !run.running;
  $('release').disabled = locked || !engineer() || !run || !!run.fault || !run.connected || !alarms.length || state.mes.actual !== 'HELD' || !!state.mes.error;
  const disposable = !locked && engineer() && state?.mode === 'SIMULATION' && !!run && alarms.length > 0 && state.mes.actual === 'HELD' && !state.mes.error;
  const flagged = new Set(alarms.map(a => a.waferId).filter(Boolean)), active = run?.wafers.filter(w => !w.splitLot) || [];
  const splittable = active.filter(w => flagged.has(w.id)).length;
  $('split').disabled = !disposable || !splittable || splittable === active.length;
  $('rework').disabled = !disposable || !!run.fault || !run.connected;
  $('save-settings').disabled = locked || !engineer() || !!run?.running || alarms.length > 0;
  document.querySelectorAll('.fault').forEach(button => { button.disabled = locked || !run || run.wafers.every(w => w.completed); });
  $('export').disabled = !state?.events.length;
}

function waferLocation(wafer) {
  if (wafer.splitLot) return `拆至子批 ${wafer.splitLot}`;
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
  $('completed').textContent = run?.wafers.filter(w => w.completed && !w.splitLot).length || 0;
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
  if (run) $('wafers').innerHTML = run.wafers.map(w => `<tr><td><span class="wafer-id">${esc(w.id)}</span><span class="slot">SLOT ${String(w.slot).padStart(2,'0')}</span></td><td>${esc(waferLocation(w))}${stale ? '<span class="slot">最後已知位置</span>' : ''}</td><td><span class="badge ${stale || alarms.length ? 'warn' : w.completed ? 'neutral' : 'good'}">${stale ? '資料過期' : w.splitLot ? '已拆批' : w.completed ? '已完成' : alarms.length ? '暫停' : w.position < 0 ? '待進料' : w.position % 2 ? '移動中' : 'Sensor 確認'}</span></td><td class="mono">${time(w.since)}</td></tr>`).join('');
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
       disconnect:'機台主動斷開 HSMS；EAP 重連前心跳中斷，逾時後要求 hold','recipe-tamper':'機台上的 PH-DEMO-A 配方遭改動；開工前 RMS 檢查會擋下',
       particle:'機台 S05 檢查到集中微粒，以 S6F11 CEID 500 回報缺陷清單'}
    : {jam:'S03 卡片：sensor 將持續 ON，達占用秒數後觸發 hold',measurement:'下一筆 S04 量測為展示超限值 38°C',disconnect:'Sensor 心跳已中斷；逾時後位置標示過期並要求 hold',
       particle:'S05 檢查站將回報一群集中的微粒缺陷'};
  $('fault-label').textContent = faultNames[run?.fault] || '未注入故障';
  document.querySelectorAll('.fault').forEach(button => button.classList.toggle('selected', button.dataset.fault === run?.fault));
  if (!document.querySelector('#settings-form:focus-within')) {
    for (const [id,key] of [['lower','lower'],['upper','upper'],['dwell','dwellSeconds'],['stale','staleSeconds']]) $(id).value = settings[key];
  }
  renderQualityState();
  renderAnalyticsState();
  renderFollowUpState();
  renderRecipeState();
  renderEquipmentStates();
  $('event-rows').innerHTML = state.events.length ? state.events.map(e => `<tr><td class="mono">${time(e.at)}</td><td><span class="event-kind ${e.kind==='ALARM'?'alarm':''}">${esc(e.kind)}</span></td><td class="mono">${esc(e.waferId || e.lotId || '—')}</td><td>${esc(eventDetail(e))}</td></tr>`).join('') : '<tr><td colspan="4" class="empty">等待第一筆 sensor 事件。</td></tr>';
  updateControls();
}

function eventDetail(e) {
  if (e.kind === 'OPERATOR_COMMAND') return `${({new:'建立批次',start:'開始流片',pause:'暫停流片',release:'複判放行',split:'拆批',rework:'重工',settings:'修改門檻',fault:'模擬故障'}[e.command] || e.command)} · ${e.actor}`;
  if (e.kind === 'SENSOR') return `${e.sensorId} ${e.edge === 'ON' ? '感應有片' : '感應離片'} · ${e.edge}`;
  if (e.kind === 'MEASUREMENT') return `展示溫度 ${fixed(e.value)} ${e.unit}`;
  if (e.kind === 'ALARM') return e.message;
  if (e.kind === 'FAULT') return ({jam:'注入 S03 卡片',measurement:'注入量測超限',particle:'注入檢查站微粒污染',disconnect:'中斷 sensor 心跳','recipe-tamper':'竄改機台配方',clear:'解除模擬故障'}[e.type]);
  if (e.kind === 'INSPECTION') return `S05 檢查 · ${e.defectCount} 顆缺陷` + (e.defectCount ? '（' + Object.entries(e.byType || {}).map(([k,v]) => `${k} ${v}`).join('、') + '）' : '');
  if (e.kind === 'QUALITY_REJECTED') return `品質服務拒收 ${e.path}：${e.error || e.status}`;
  if (e.kind.startsWith('MES_')) return `MES 已確認 ${e.status}`;
  if (e.kind === 'RELEASE_REQUEST') return e.reason;
  if (e.kind === 'LOT_SPLIT') return `拆出 ${e.waferIds.join(', ')} → 子批 ${e.childLotId}（${e.reason}）`;
  if (e.kind === 'LOT_REWORK') return `回 ${e.stationId} 重工，第 ${e.reworkCount} 次（${e.reason}）`;
  if (e.kind === 'RETENTION_PRUNED') return `保留期限 ${e.days} 天：清除 ${e.events} 筆事件、${e.equipmentStates} 筆狀態轉換`;
  if (e.kind === 'EQUIPMENT_STATE') return `設備狀態 → ${(EQ_STATE[e.state] || [e.state])[0]}：${e.reason}`;
  if (e.kind === 'EAP_RECIPE') return `RMS ${({UPLOADED:'上傳',APPROVED:'核准',DOWNLOADED:'下載'}[e.action] || e.action)} ${e.ppid} v${e.version} · ${e.actor}`;
  if (e.kind === 'EAP_RMS_CHECK') return e.ok ? `RMS 檢查通過 ${e.ppid}` : `RMS 擋下 ${e.ppid}：${e.reason}`;
  return ({RUN_CREATED:'建立 3 片展示批次',RUN_COMPLETE:'所有片號已出料，要求 MES 完站',START:'開始 / 恢復流片',PAUSE:'操作人員暫停',SETTINGS:'更新展示 FDC 門檻'}[e.kind] || e.kind);
}

// 設備狀態（簡化 E10）：時間軸為最近 60 分鐘，資料隨 /api/state 一起送來。
const EQ_STATE = {PRODUCTIVE:['生產','productive'], STANDBY:['待機','standby'], ENGINEERING:['工程（待複判）','engineering'], UNSCHEDULED_DOWN:['非計畫停機','down']};
function renderEquipmentStates() {
  const summary = state?.equipmentStates, current = state?.equipmentState;
  if (!summary || !current) return;
  const [label, tone] = EQ_STATE[current.state] || [current.state, 'standby'];
  $('eq-state').textContent = `${label} · ${duration(state.now - current.since)}`;
  $('eq-state').className = 'badge eq-' + tone;
  $('eq-reason').textContent = current.reason;
  $('eq-availability').textContent = percent(summary.availability);
  $('eq-utilization').textContent = percent(summary.utilization);
  $('eq-mtbf').textContent = duration(summary.mtbfSeconds);
  $('eq-mttr').textContent = duration(summary.mttrSeconds);
  $('eq-failures').textContent = `${summary.failures} 次停機 · 觀察 ${duration(summary.observedSeconds)}`;
  const start = state.now - summary.window;
  $('eq-timeline').innerHTML = summary.segments.map(s => `<span class="eq-${(EQ_STATE[s.state] || [0, 'standby'])[1]}" style="left:${((s.from - start) / summary.window * 100).toFixed(3)}%;width:${Math.max((s.to - s.from) / summary.window * 100, 0.15).toFixed(3)}%" title="${esc((EQ_STATE[s.state] || [s.state])[0])} · ${esc(s.reason)} · ${duration(s.to - s.from)}"></span>`).join('');
  $('eq-legend').innerHTML = Object.entries(EQ_STATE).map(([key, [name, cls]]) => `<span><i class="eq-${cls}"></i>${name} ${duration(summary.seconds[key])}</span>`).join('');
}

// 缺陷檢查：畫面每秒輪詢 /api/state，但只在批次、檢查筆數或待轉送數量改變時才向品質服務取資料。
function renderQualityState() {
  const enabled = !!state?.quality?.services.includes('defects');
  $('quality').hidden = !enabled;
  document.querySelector('.quality-nav').hidden = !enabled;
  if (!enabled) return;
  const run = state.run, inspected = run?.inspections || {};
  const key = run ? `${run.lotId}:${Object.keys(inspected).length}:${state.quality.outbox}` : '';
  $('quality-status').textContent = !run ? '等待檢查結果' : state.quality.outbox ? `待轉送 ${state.quality.outbox} 筆` : `${Object.keys(inspected).length} / ${run.wafers.length} 片已檢查`;
  $('quality-status').className = 'badge ' + (state.quality.outbox ? 'warn' : Object.keys(inspected).length ? 'good' : 'neutral');
  if (key !== quality.key && !quality.loading) {
    quality.key = key;
    loadQuality(run);
  }
}

async function loadQuality(run) {
  quality.loading = true;
  try {
    if (!quality.layout) quality.layout = await request('/api/quality/layout');
    if (!run) { quality.lot = null; quality.wafer = null; quality.selected = null; }
    else {
      quality.lot = await request('/api/quality/lots/' + encodeURIComponent(run.lotId));
      const ids = quality.lot.wafers.map(w => w.waferId);
      if (!ids.includes(quality.selected)) quality.selected = ids[ids.length - 1] || null;
      quality.wafer = quality.selected ? await request('/api/quality/wafers/' + encodeURIComponent(quality.selected)) : null;
    }
  } catch(error) {
    quality.key = null;  // 下次輪詢重試
    $('quality-status').textContent = '品質服務暫時無法連線';
    $('quality-status').className = 'badge warn';
  } finally { quality.loading = false; }
  drawQuality();
}

async function selectWafer(id) {
  quality.selected = id;
  try { quality.wafer = await request('/api/quality/wafers/' + encodeURIComponent(id)); }
  catch(error) { notify(error.message, true); }
  drawQuality();
}

function drawQuality() {
  const lot = quality.lot, wafer = quality.wafer, layout = quality.layout;
  $('wafer-tabs').innerHTML = (lot?.wafers || []).map(w => `<button class="wafer-tab ${w.waferId === quality.selected ? 'selected' : ''}" role="tab" aria-selected="${w.waferId === quality.selected}" data-wafer="${esc(w.waferId)}">${esc(w.waferId.slice(-2))}<small>${w.ngPanels ? w.ngPanels + ' NG' : 'OK'}</small></button>`).join('');
  document.querySelectorAll('.wafer-tab').forEach(button => button.addEventListener('click', () => selectWafer(button.dataset.wafer)));
  const height = layout?.substrate.height || 1850;
  const flip = y => height - y;  // 原點在左下角，SVG 在左上角
  const cells = wafer?.panels || layout?.panels || [];
  const panels = cells.map(p => `<g class="panel-cell ${p.judgement === 'NG' ? 'ng' : ''}"><rect x="${p.x}" y="${flip(p.y + p.height)}" width="${p.width}" height="${p.height}" rx="6"/></g>`).join('');
  // 標籤最後畫，避免被密集的缺陷點蓋住。
  const labels = cells.map(p => `<g class="panel-cell ${p.judgement === 'NG' ? 'ng' : ''}"><text x="${p.x + 24}" y="${flip(p.y + p.height) + 62}">${esc(p.id)}${p.judgement ? ' · ' + esc(p.judgement) : ''}</text>${p.reasons?.length ? `<text class="reason" x="${p.x + 24}" y="${flip(p.y + p.height) + 118}">${esc(p.reasons.join(' / '))}</text>` : ''}</g>`).join('');
  const dots = (wafer?.defects || []).map(d => `<circle class="type-${d.type.toLowerCase()}" cx="${d.x}" cy="${flip(d.y)}" r="${Math.max(10, Math.min(28, d.sizeUm / 3))}"><title>${esc(d.type)} · ${d.sizeUm} µm · (${d.x}, ${d.y}) mm${d.panel ? ' · ' + d.panel : ' · 切割道'}</title></circle>`).join('');
  $('defect-map').innerHTML = `<rect class="substrate" x="0" y="0" width="1500" height="${height}" rx="18"/>${panels}${dots}${labels}` + (wafer ? '' : `<text class="map-empty" x="750" y="${height / 2}">尚無檢查結果</text>`);
  $('lot-yield').textContent = lot?.panelYield == null ? '—' : (lot.panelYield * 100).toFixed(1) + '%';
  $('lot-defects').textContent = lot ? lot.defectCount : '—';
  $('lot-inspected').textContent = lot ? `${lot.waferCount} 片` : '—';
  $('quality-rows').innerHTML = lot?.wafers.length ? lot.wafers.map(w => `<tr class="${w.waferId === quality.selected ? 'selected' : ''}"><td class="mono">${esc(w.waferId)}</td><td>${w.defectCount}</td><td>${w.ngPanels ? `<span class="badge warn">${w.ngPanels}</span>` : '0'}</td><td>${(w.panelYield * 100).toFixed(1)}%</td></tr>`).join('') : '<tr><td colspan="4" class="empty">片子通過 S05 檢查站後顯示。</td></tr>';
  const total = Math.max(1, ...DEFECT_TYPES.map(t => lot?.byType[t] || 0));
  $('type-bars').innerHTML = lot ? DEFECT_TYPES.map(t => `<div class="type-bar"><span>${t}</span><i><b class="type-${t.toLowerCase()}" style="width:${100 * (lot.byType[t] || 0) / total}%"></b></i><em>${lot.byType[t] || 0}</em></div>`).join('') : '';
}

const HOLD_NAMES = {MEASUREMENT:'量測超限', DWELL:'占用逾時', STALE:'心跳逾時', EQUIPMENT_ALARM:'機台警報', RECIPE:'配方不符', QUALITY:'品質複判', OTHER:'其他'};
const RULE_NAMES = {BEYOND_UCL:'超出 UCL', BELOW_LCL:'低於 LCL', RUN_ABOVE_CENTER:'連續 8 點高於中心線', RUN_BELOW_CENTER:'連續 8 點低於中心線'};
const duration = seconds => seconds == null ? '—' : seconds < 90 ? `${Math.round(seconds)} 秒` : `${(seconds / 60).toFixed(1)} 分`;
const percent = value => value == null ? '—' : (value * 100).toFixed(1) + '%';

// 統計分析：檢查結果或 MES 狀態改變時才重新取資料（服務端另有 5 秒快取）。
function renderAnalyticsState() {
  const enabled = !!state?.quality?.services.includes('analytics');
  $('analytics').hidden = !enabled;
  document.querySelector('.analytics-nav').hidden = !enabled;
  if (!enabled) return;
  const run = state.run;
  const key = `${quality.key}:${state.mes.actual}:${run?.lotId || ''}`;
  if (key !== analytics.key && !analytics.loading) {
    analytics.key = key;
    loadAnalytics(run);
  }
}

async function loadAnalytics(run) {
  analytics.loading = true;
  try {
    analytics.data = await request('/api/analytics/summary' + (run ? '?lotId=' + encodeURIComponent(run.lotId) : ''));
    analytics.review = run ? await request('/api/analytics/lots/' + encodeURIComponent(run.lotId)) : null;
  } catch(error) {
    analytics.key = null;
    $('analytics-status').textContent = '統計服務暫時無法連線';
    $('analytics-status').className = 'badge warn';
    analytics.loading = false;
    return;
  }
  analytics.loading = false;
  drawAnalytics();
}

function drawAnalytics() {
  const data = analytics.data, review = analytics.review;
  if (!data) return;
  const status = review?.status;
  $('analytics-status').textContent = !review || status === 'NO_DATA' ? `${data.waferCount} 片已檢查` : status === 'OUT_OF_CONTROL' ? `本批 ${review.violations.length} 片超出管制界限` : status === 'IN_CONTROL' ? '本批在管制界限內' : '基準資料不足（至少 5 片）';
  $('analytics-status').className = 'badge ' + (status === 'OUT_OF_CONTROL' ? 'warn' : status === 'IN_CONTROL' ? 'good' : 'neutral');
  $('an-yield').textContent = percent(data.panelYield);
  $('an-wafers').textContent = `${data.waferCount} 片 · ${data.defectCount} 顆缺陷`;
  const holds = data.holds;
  $('an-hold-rate').textContent = holds ? percent(holds.holdRate) : '—';
  $('an-holds').textContent = holds ? `${holds.heldLots} / ${holds.lots} 批曾 hold` : (data.mesError ? 'MES 暫時無法連線' : '—');
  $('an-hold-time').textContent = holds ? duration(holds.averageHoldSeconds) : '—';
  $('an-cycle').textContent = holds ? duration(holds.averageCycleSeconds) : '—';
  $('an-completed').textContent = holds ? `${holds.completedLots} 批完工` : '—';
  // c 管制圖
  const chart = data.cChart, points = chart.points, limits = chart.limits;
  const W = 600, H = 220, pad = {l: 34, r: 12, t: 14, b: 26};
  const top = Math.max(4, limits?.ucl || 0, ...points.map(p => p.defectCount)) * 1.1;
  const x = i => pad.l + (points.length < 2 ? (W - pad.l - pad.r) / 2 : i * (W - pad.l - pad.r) / (points.length - 1));
  const y = v => H - pad.b - v / top * (H - pad.t - pad.b);
  const flagged = new Set(chart.violations.map(v => v.index));
  const current = review?.lotId;
  const line = (value, cls, label) => `<line class="${cls}" x1="${pad.l}" x2="${W - pad.r}" y1="${y(value)}" y2="${y(value)}"/><text class="limit-label" x="${W - pad.r}" y="${y(value) - 4}">${label} ${value}</text>`;
  const ticks = [0, Math.round(top / 2), Math.floor(top)].map(v => `<text class="axis" x="${pad.l - 6}" y="${y(v) + 4}">${v}</text>`).join('');
  $('c-chart').innerHTML = `<line class="axis-line" x1="${pad.l}" x2="${pad.l}" y1="${pad.t}" y2="${H - pad.b}"/><line class="axis-line" x1="${pad.l}" x2="${W - pad.r}" y1="${H - pad.b}" y2="${H - pad.b}"/>${ticks}`
    + (limits ? line(limits.ucl, 'ucl', 'UCL') + line(limits.center, 'cl', 'CL') + (limits.lcl > 0 ? line(limits.lcl, 'ucl', 'LCL') : '') : '')
    + (points.length ? `<polyline class="series" points="${points.map((p, i) => `${x(i)},${y(p.defectCount)}`).join(' ')}"/>` : `<text class="axis empty-chart" x="${W / 2}" y="${H / 2}">片子完成檢查後顯示</text>`)
    + points.map((p, i) => `<circle class="${flagged.has(i) ? 'flag' : ''} ${p.lotId === current ? 'current' : ''}" cx="${x(i)}" cy="${y(p.defectCount)}" r="${flagged.has(i) ? 5 : 3.5}"><title>${esc(p.waferId)} · ${p.defectCount} 顆</title></circle>`).join('')
    + `<text class="axis caption" x="${pad.l}" y="${H - 6}">最近 ${points.length} 片（舊 → 新）${limits?.excludedLot ? ' · 界限以本批以外的資料計算' : ''}</text>`;
  $('an-limits').textContent = limits ? `CL ${limits.center} · UCL ${limits.ucl}` : '資料不足（至少 5 片）';
  const rules = {};
  chart.violations.forEach(v => { rules[v.rule] = (rules[v.rule] || 0) + 1; });
  $('an-violations').textContent = Object.keys(rules).length ? '判讀：' + Object.entries(rules).map(([k, v]) => `${RULE_NAMES[k] || k} ${v} 點`).join('、') : (limits ? '判讀：沒有違反規則的點' : '—');
  // Pareto
  const rows = data.pareto.rows;
  $('an-pareto').innerHTML = rows.length ? rows.map(r => `<div class="pareto-row"><span>${esc(r.type)}</span><i><b class="type-${r.type.toLowerCase()}" style="width:${100 * r.share}%"></b></i><em>${r.count}</em><small>${percent(r.cumulative)}</small></div>`).join('') : '<p class="muted">尚無缺陷</p>';
  // 面板位置
  const heat = data.panelHeatmap, peak = Math.max(1, ...Object.values(heat));
  $('an-heatmap').innerHTML = ['P5','P6','P3','P4','P1','P2'].map(id => { const v = heat[id] || 0; return `<div style="--heat:${(v / peak).toFixed(2)}"><span>${id}</span><strong>${v}</strong></div>`; }).join('');
  $('an-lots').innerHTML = data.lots.length ? data.lots.slice(-6).reverse().map(l => `<tr class="${l.lotId === current ? 'selected' : ''}"><td class="mono">${esc(l.lotId)}</td><td>${l.waferCount}</td><td>${l.defectCount}</td><td>${percent(l.panelYield)}</td></tr>`).join('') : '<tr><td colspan="4" class="empty">尚無資料</td></tr>';
  const categories = Object.entries(holds?.byCategory || {});
  $('an-categories').innerHTML = categories.length ? categories.map(([k, v]) => `<span class="category">${esc(HOLD_NAMES[k] || k)} <b>${v}</b></span>`).join('') : `<p class="muted">${holds ? '尚無 hold' : '—'}</p>`;
}

// 配方管理（EAP 模式）：每 10 秒讀一次 EAP（會以 S7F5 讀取機台上的配方），操作後立即重讀。
const RECIPE_STATUS = {APPROVED:['golden','good'], DRAFT:['草稿','warn'], SUPERSEDED:['已取代','neutral']};
function renderRecipeState() {
  const enabled = state?.mode === 'EAP';
  $('recipes').hidden = !enabled;
  document.querySelector('.recipe-nav').hidden = !enabled;
  if (!enabled || recipes.loading || Date.now() - recipes.fetchedAt < 10000) return;
  loadRecipes();
}

async function loadRecipes() {
  recipes.loading = true;
  try { recipes.items = (await request('/api/recipes')).recipes; recipes.error = null; }
  catch(error) { recipes.error = error.message; }
  finally { recipes.fetchedAt = Date.now(); recipes.loading = false; }
  drawRecipes();
}

async function recipeAction(ppid, action, version) {
  if (recipes.busy || !connected) return;
  recipes.busy = true;
  drawRecipes();
  const path = version ? `/api/recipes/${encodeURIComponent(ppid)}/versions/${version}/approve` : `/api/recipes/${encodeURIComponent(ppid)}/${action}`;
  try {
    const reply = await request(path, {});
    notify({upload: reply.created ? `已上傳機台配方，建立草稿 v${reply.version?.version}` : `機台配方與 v${reply.version?.version} 相同，未建立新版本`,
            download: `已下載 golden v${reply.version?.version} 到機台`, approve: `v${version} 已核准為 golden`}[action]);
  } catch(error) { notify(error.message, true); }
  finally { recipes.busy = false; recipes.fetchedAt = 0; await loadRecipes(); }
}

function drawRecipes() {
  const items = recipes.items;
  if (!items) { $('recipe-status').textContent = recipes.error ? 'EAP 暫時無法連線' : '讀取中'; $('recipe-status').className = 'badge ' + (recipes.error ? 'warn' : 'neutral'); return; }
  const mismatched = items.filter(r => r.matchesGolden === false).length;
  const offline = items.some(r => r.onEquipment === null);
  $('recipe-status').textContent = offline ? '機台離線，只顯示主檔' : mismatched ? `${mismatched} 個配方與 golden 不一致` : '機台配方與 golden 一致';
  $('recipe-status').className = 'badge ' + (mismatched ? 'warn' : offline ? 'neutral' : 'good');
  const disabled = recipes.busy || !connected || !engineer() ? 'disabled' : '';
  const short = hash => hash ? hash.slice(0, 12) : '—';
  $('recipe-list').innerHTML = items.map(r => {
    const equipment = r.onEquipment === null ? '<span class="badge neutral">機台離線</span>'
      : !r.onEquipment ? '<span class="badge warn">機台上沒有此配方</span>'
      : r.matchesGolden ? `<span class="badge good">一致 · v${r.equipmentVersion}</span>`
      : `<span class="badge warn">不一致${r.equipmentVersion ? ' · 等於 v' + r.equipmentVersion : ' · 未登錄內容'}</span>`;
    const versions = r.versions.slice().reverse().map(v => { const [label, tone] = RECIPE_STATUS[v.status] || [v.status, 'neutral']; return `<tr><td class="mono">v${v.version}</td><td><span class="badge ${tone}">${label}</span></td><td class="mono">${short(v.sha256)}</td><td>${esc(v.source === 'BASELINE' ? '基準' : '機台上傳')} · ${esc(v.createdBy)}</td><td>${v.approvedBy && v.source !== 'BASELINE' ? '核准 ' + esc(v.approvedBy) : ''}${v.status === 'DRAFT' ? `<button class="button" data-approve="${esc(r.ppid)}" data-version="${v.version}" ${disabled}>核准為 golden</button>` : ''}</td></tr>`; }).join('');
    return `<article class="recipe"><div class="recipe-head"><div><h3 class="mono">${esc(r.ppid)}</h3><p>golden v${r.golden.version} · <span class="mono">${short(r.golden.sha256)}</span></p></div>${equipment}</div>
      <div class="recipe-meta"><span>機台雜湊</span><b class="mono">${short(r.equipmentSha256)}</b></div>
      <table class="recipe-versions"><thead><tr><th>版本</th><th>狀態</th><th>SHA-256</th><th>來源</th><th></th></tr></thead><tbody>${versions}</tbody></table>
      <div class="case-buttons"><button class="button" data-upload="${esc(r.ppid)}" ${disabled}>上傳機台配方（S7F5）</button><button class="button ${r.matchesGolden === false || r.onEquipment === false ? 'primary' : ''}" data-download="${esc(r.ppid)}" ${disabled}>下載 golden 到機台（S7F3）</button></div></article>`;
  }).join('');
  document.querySelectorAll('[data-upload]').forEach(b => b.addEventListener('click', () => recipeAction(b.dataset.upload, 'upload')));
  document.querySelectorAll('[data-download]').forEach(b => b.addEventListener('click', () => recipeAction(b.dataset.download, 'download')));
  document.querySelectorAll('[data-approve]').forEach(b => b.addEventListener('click', () => recipeAction(b.dataset.approve, 'approve', b.dataset.version)));
}

const CASE_STATUS = {OPEN:['已建立','neutral'], MONITORING:['追蹤中','good'], REVIEW_REQUESTED:['待再次複判','warn'], HELD:['已再次 hold','warn'], ESCALATED:['建議隔離','warn'], CLOSED:['已結案','neutral']};
const CASE_ACTIONS = {OPENED:'建立案件', MONITORING:'開始追蹤', REVIEW_REQUESTED:'要求再次複判', NOTE:'註記', ACCEPTED:'確認放行並結案', HELD:'再次 hold', RELEASED:'解除 hold 並結案', ESCALATED:'無法 hold（已完工），建議隔離'};
const caseTime = text => text ? new Date(text).toLocaleTimeString('zh-TW', {hour12:false}) : '—';

// 放行後追蹤：每 5 秒更新案件清單；選取的案件另取完整內容（證據與處理紀錄）。
function renderFollowUpState() {
  const enabled = !!state?.quality?.services.includes('followup');
  $('follow-up').hidden = !enabled;
  document.querySelector('.followup-nav').hidden = !enabled;
  if (!enabled || followUp.loading || Date.now() - followUp.fetchedAt < 5000) return;
  loadFollowUp();
}

async function loadFollowUp() {
  followUp.loading = true;
  try {
    followUp.cases = (await request('/api/follow-up/cases')).cases;
    if (!followUp.cases.some(c => c.caseId === followUp.selected)) followUp.selected = followUp.cases.find(c => ['REVIEW_REQUESTED','HELD','OPEN','MONITORING'].includes(c.status))?.caseId || followUp.cases[0]?.caseId || null;
    followUp.detail = followUp.cases.find(c => c.caseId === followUp.selected) || null;
  } catch(error) {
    $('followup-status').textContent = '追蹤服務暫時無法連線';
    $('followup-status').className = 'badge warn';
  } finally { followUp.fetchedAt = Date.now(); followUp.loading = false; }
  drawFollowUp();
}

async function caseAction(action, decision) {
  const comment = $('case-comment')?.value || '';
  if (!comment.trim()) { notify('請填寫說明', true); return; }
  if (followUp.busy || !connected) return;
  followUp.busy = true;
  drawFollowUp();
  try {
    followUp.detail = await request(`/api/follow-up/cases/${encodeURIComponent(followUp.selected)}/${action}`, decision ? {decision, comment} : {comment});
    notify({notes:'已加入註記', ACCEPT:'已確認放行並結案', HOLD:followUp.detail.status === 'ESCALATED' ? '批次已完工，MES 不可 hold；已標示建議隔離' : '已請 MES 再次 hold', RELEASE:'已解除 hold 並結案'}[decision || action]);
    followUp.fetchedAt = 0;
  } catch(error) { notify(error.message, true); }
  finally { followUp.busy = false; drawFollowUp(); }
}

function drawFollowUp() {
  const cases = followUp.cases, active = cases.filter(c => ['REVIEW_REQUESTED','HELD','ESCALATED'].includes(c.status));
  $('followup-status').textContent = !cases.length ? '沒有案件' : active.length ? `${active.length} 件需要處理` : `${cases.length} 件 · 無待處理`;
  $('followup-status').className = 'badge ' + (active.length ? 'warn' : cases.length ? 'good' : 'neutral');
  $('case-rows').innerHTML = cases.length ? cases.map(c => { const [label, tone] = CASE_STATUS[c.status] || [c.status, 'neutral']; return `<tr class="case-row ${c.caseId === followUp.selected ? 'selected' : ''}" data-case="${esc(c.caseId)}" tabindex="0"><td><span class="badge ${tone}">${esc(label)}</span></td><td class="mono">${esc(c.lotId)}</td><td>${c.trigger === 'RELEASE' ? 'FDC release' : '品質異常'}</td><td class="mono">${caseTime(c.openedAt)}</td></tr>`; }).join('') : '<tr><td colspan="4" class="empty">release 後或發現品質異常時會建立案件。</td></tr>';
  document.querySelectorAll('.case-row').forEach(row => {
    const select = () => { followUp.selected = row.dataset.case; followUp.detail = cases.find(c => c.caseId === followUp.selected); drawFollowUp(); };
    row.addEventListener('click', select);
    row.addEventListener('keydown', event => { if (event.key === 'Enter') select(); });
  });
  const c = followUp.detail;
  if (!c) { $('case-detail').innerHTML = '<p class="muted">選擇案件查看證據與處理紀錄。</p>'; return; }
  const ev = c.evidence || {}, mes = ev.mes, insp = ev.inspection, an = ev.analytics;
  const open = ['OPEN','MONITORING','REVIEW_REQUESTED'].includes(c.status);
  const typing = document.activeElement?.id === 'case-comment' ? $('case-comment').value : '';
  const evidence = [
    `<div><span>觸發原因</span><strong>${esc(c.holdReason || '—')}</strong>${c.releaseReason ? `<em>release：${esc(c.releaseReason)}</em>` : ''}</div>`,
    `<div><span>MES</span><strong>${mes ? esc(mes.status) : '—'}</strong><em>${mes ? mes.history.map(h => `${h.type}${h.reason ? '（' + esc(h.reason).slice(0, 24) + '）' : ''}`).join(' → ') : esc(ev.errors?.mes || '')}</em></div>`,
    `<div><span>缺陷檢查</span><strong>${insp ? percent(insp.panelYield) : '—'}</strong><em>${insp ? `${insp.waferCount} 片 · ${insp.defectCount} 顆缺陷 · NG 面板 ${insp.wafers.reduce((n, w) => n + w.ngPanels, 0)}` : esc(ev.errors?.inspection || '尚無檢查結果')}</em></div>`,
    `<div><span>管制圖判讀</span><strong class="${an?.status === 'OUT_OF_CONTROL' ? 'warn-text' : ''}">${an ? esc(an.status) : '—'}</strong><em>${an?.limits ? `UCL ${an.limits.ucl} · ${an.violations.length} 片超出` : esc(ev.errors?.analytics || '基準資料不足')}</em></div>`,
  ].join('');
  const alarms = (c.alarms || []).map(a => `<li><b>${esc(a.code)}</b> ${esc(a.message)}${a.waferId ? ' · ' + esc(a.waferId) : ''}</li>`).join('');
  const timeline = c.timeline.slice().reverse().map(t => `<li><span class="mono">${caseTime(t.at)}</span><b>${esc(CASE_ACTIONS[t.action] || t.action)}</b><em>${esc(t.actor)}</em>${t.comment ? `<p>${esc(t.comment)}</p>` : ''}</li>`).join('');
  const disabled = followUp.busy || !connected ? 'disabled' : '';
  const decide = followUp.busy || !connected || !engineer() ? 'disabled' : '';
  $('case-detail').innerHTML = `<div class="case-head"><div><span class="mono">${esc(c.lotId)}</span><h3>${esc((CASE_STATUS[c.status] || [c.status])[0])}${c.conclusion ? ` · ${esc(c.conclusion)}` : ''}</h3></div><small class="mono">更新 ${caseTime(c.updatedAt)}</small></div>
    <div class="evidence">${evidence}</div>${alarms ? `<h4>FDC 異常</h4><ul class="case-alarms">${alarms}</ul>` : ''}
    <h4>處理紀錄</h4><ol class="timeline">${timeline}</ol>
    ${c.status === 'CLOSED' ? '' : `<div class="case-form"><textarea id="case-comment" maxlength="512" rows="2" placeholder="說明複判結果或處置"></textarea><div class="case-buttons"><button class="button" data-action="notes" ${disabled}>加入註記</button>${open ? `<button class="button primary" data-decision="ACCEPT" ${decide}>確認放行並結案</button><button class="button" data-decision="HOLD" ${decide}>再次 hold</button>` : ''}${c.status === 'HELD' ? `<button class="button primary" data-decision="RELEASE" ${decide}>解除 hold 並結案</button>` : ''}</div></div>`}`;
  if (typing) { $('case-comment').value = typing; $('case-comment').focus(); }
  document.querySelectorAll('#case-detail [data-action]').forEach(b => b.addEventListener('click', () => caseAction('notes')));
  document.querySelectorAll('#case-detail [data-decision]').forEach(b => b.addEventListener('click', () => caseAction('review', b.dataset.decision)));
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
['split', 'rework'].forEach(name => $(name).addEventListener('click', () => {
  if (!$('reason').reportValidity()) return;
  command(name, {reason:$('reason').value});
}));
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
    $('signed-in-user').textContent = (loginSession.user.name || loginSession.user.email || loginSession.user.sub)
      + (engineer() ? '' : ' · 操作員');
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
