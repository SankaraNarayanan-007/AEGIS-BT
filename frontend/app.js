'use strict';
if (!getToken()) location.href = 'login.html';

const S = { user: JSON.parse(sessionStorage.getItem('vg_user') || '{}'), batteries: [], sel: null, snaps: {}, recv: {}, chem: [],
            vehicles: [], devices: [], status: null, view: 'overview', ws: null, wsOk: false, advice: null, adviceAt: 0, toast: '' };
const $ = id => document.getElementById(id);
const fmt = (v, d = 1) => (v === null || v === undefined || Number.isNaN(v)) ? '--' : Number(v).toFixed(d);
const when = iso => iso ? new Date(iso).toLocaleString() : '--';
const sevPill = s => `<span class="pill ${s === 'critical' ? 'bad' : s === 'warning' ? 'warn' : 'info'}">${esc(s.toUpperCase())}</span>`;
const statePill = s => `<span class="pill ${s === 'LIVE' ? 'ok' : s === 'STALE' ? 'warn' : s === 'SIMULATED' ? 'purple' : 'bad'}">${esc(s)}</span>`;
const statusPill = s => `<span class="pill ${s === 'ok' ? 'ok' : s === 'warning' ? 'warn' : s === 'critical' ? 'bad' : 'mute'}">${esc((s || 'unknown').toUpperCase())}</span>`;
const basis = t => `<span class="pill mute" style="font-size:9px">${esc(t)}</span>`;

const NAV = [['overview', 'Overview'], ['live', 'Live Battery'], ['health', 'Health'], ['history', 'History'], ['events', 'Events'],
             ['alerts', 'Alerts'], ['batteries', 'Batteries'], ['devices', 'Devices'], ['chemistry', 'Chemistry'], ['admin', 'Admin']];

const ICONS = {
  overview: '<path d="M3 12l9-8 9 8M5 10v10h14V10"/>', live: '<path d="M3 12h4l3-8 4 16 3-8h4"/>', health: '<path d="M12 21s-7-4.5-9-9a5 5 0 019-3 5 5 0 019 3c-2 4.5-9 9-9 9z"/>',
  history: '<path d="M3 3v18h18M7 15l4-5 3 3 5-7"/>', events: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>', alerts: '<path d="M18 8a6 6 0 10-12 0c0 7-3 8-3 8h18s-3-1-3-8M10 21a2 2 0 004 0"/>',
  batteries: '<rect x="2" y="7" width="18" height="10" rx="2"/><path d="M22 11v2M6 10v4M10 10v4"/>', devices: '<rect x="5" y="2" width="14" height="20" rx="2"/><path d="M12 18h.01"/>',
  chemistry: '<path d="M9 3h6M10 3v6L4 20h16L14 9V3"/>', admin: '<circle cx="12" cy="8" r="4"/><path d="M4 21c1-4 4-6 8-6s7 2 8 6"/>' };
function buildNav() {
  $('nav').innerHTML = NAV.filter(n => n[0] !== 'admin' || S.user.role === 'admin')
    .map(n => `<button data-v="${n[0]}" class="${S.view === n[0] ? 'active' : ''}"><svg viewBox="0 0 24 24">${ICONS[n[0]]}</svg>${n[1]}</button>`).join('');
  $('nav').querySelectorAll('button').forEach(b => b.onclick = () => go(b.dataset.v));
}
function go(v) {
  S.view = v; buildNav();
  const el = $('view'); el.classList.remove('view-enter'); void el.offsetWidth; el.classList.add('view-enter');   // replay entrance animation
  el.innerHTML = '<div class="skeleton"></div>';
  render();
}
function sel() { return S.batteries.find(b => b.id === S.sel); }

// ---- effective data state computed from age, so a dead connection never looks live ----
function effState(snap) {
  if (!snap || !snap.has_data) return 'OFFLINE';
  if (snap.data_state === 'OFFLINE' && snap.forced) return 'OFFLINE';
  const st = S.status || { stale_after_s: 15, offline_after_s: 60 };
  const age = snap.age_s + (Date.now() - (S.recv[snap.battery_id] || Date.now())) / 1000;
  const server = snap.data_state;
  if (server === 'OFFLINE') return 'OFFLINE';
  return age <= st.stale_after_s ? 'LIVE' : age <= st.offline_after_s ? 'STALE' : 'OFFLINE';
}
function ageNow(snap) { return snap.age_s + (Date.now() - (S.recv[snap.battery_id] || Date.now())) / 1000; }

function updateTop() {
  const s = S.snaps[S.sel];
  $('batSel').innerHTML = S.batteries.length ? S.batteries.map(b => `<option value="${b.id}" ${b.id === S.sel ? 'selected' : ''}>${esc(b.name)}</option>`).join('') : '<option>No batteries yet</option>';
  $('stateBadge').innerHTML = s ? (s.is_simulated ? statePill('SIMULATED') + ' ' : '') + statePill(effState(s)) : '';
  $('wsBadge').innerHTML = S.wsOk ? '<span class="pill ok">REALTIME CONNECTED</span>' : '<span class="pill bad">REALTIME DISCONNECTED</span>';
  $('userName').textContent = S.user.name || '';
}

// ---------------------------------------------------------------- data loading
async function loadBase() {
  [S.batteries, S.chem, S.vehicles, S.devices, S.status] = await Promise.all([
    api('/batteries'), api('/chemistry'), api('/vehicles'), api('/devices'), api('/system/status')]);
  if (!S.batteries.find(b => b.id === S.sel)) S.sel = S.batteries.length ? S.batteries[0].id : null;
  await Promise.all(S.batteries.map(async b => { try { const s = await api(`/batteries/${b.id}/latest`); S.snaps[b.id] = s; S.recv[b.id] = Date.now(); } catch (_) {} }));
  updateTop();
}
function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws?token=${encodeURIComponent(getToken())}`);
  S.ws = ws;
  ws.onopen = () => { S.wsOk = true; updateTop(); };
  ws.onclose = () => { S.wsOk = false; updateTop(); setTimeout(connectWS, 3000); };
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.type === 'telemetry') { S.snaps[m.battery_id] = m.data; S.recv[m.battery_id] = Date.now(); updateTop(); if (S.view === 'live' && m.battery_id === S.sel) { if (!updateLive()) render(); } }
    else if (m.type === 'device_state') { const s = S.snaps[m.battery_id]; if (s && m.state === 'OFFLINE') { s.data_state = 'OFFLINE'; s.forced = true; } updateTop(); if (S.view === 'live') { if (!updateLive()) render(); } }
    else if (m.type === 'alert') { toast(`${m.alert.severity.toUpperCase()}: ${m.alert.message}`); if (S.view === 'alerts') render(); }
  };
}
function toast(msg) {
  const d = document.createElement('div');
  d.className = 'toast';
  d.textContent = msg; document.body.appendChild(d); setTimeout(() => d.remove(), 7000);
}

// ---------------------------------------------------------------- views
const V = {};
function render() {
  const el = $('view');
  Promise.resolve(V[S.view](el)).catch(e => { el.innerHTML = `<div class="vg-panel glass"><div class="err">${esc(e.message)}</div></div>`; });
}
const noBattery = `<div class="vg-panel glass"><h2>No battery selected</h2><p>Add a battery under <b>Batteries</b>, register a device under <b>Devices</b>, then link them.</p></div>`;

V.overview = async el => {
  const f = await api('/fleet/summary');
  el.innerHTML = `<div class="vg-panel glass"><h2>Fleet overview</h2><div class="grid">
    <div class="stat"><div class="k">Batteries</div><div class="v">${f.total_batteries}</div></div>
    <div class="stat"><div class="k">Devices online</div><div class="v">${f.devices_online}<span class="u">/ ${f.total_devices}</span></div></div>
    <div class="stat"><div class="k">Avg live SOC ${basis('MEASURED')}</div><div class="v">${fmt(f.avg_live_soc, 0)}<span class="u">%</span></div></div>
    <div class="stat"><div class="k">Avg SOH ${basis('ESTIMATED')}</div><div class="v">${fmt(f.avg_soh_estimated, 1)}<span class="u">%</span></div><div class="s">${esc(f.avg_soh_note)}</div></div>
    <div class="stat"><div class="k">Open critical alerts</div><div class="v">${f.critical_alerts_open}</div></div></div></div>
    <div class="vg-panel glass"><h2>Batteries</h2><div class="tablewrap"><table class="t"><tr><th>Name</th><th>Chemistry</th><th>Data</th><th>Status</th><th>SOC</th><th>Voltage</th><th>Temp</th><th>SOH (est.)</th></tr>
    ${f.batteries.map(b => `<tr class="click" data-id="${b.battery_id}"><td>${esc(b.name)}</td><td>${esc(b.chemistry_id || 'unspecified')}</td>
      <td>${b.is_simulated ? statePill('SIMULATED') + ' ' : ''}${statePill(b.data_state)}</td><td>${statusPill(b.status)}</td><td>${fmt(b.soc, 0)}%</td><td>${fmt(b.voltage, 1)} V</td><td>${fmt(b.temperature, 1)} °C</td><td>${b.soh_estimated === null ? 'n/a' : fmt(b.soh_estimated, 1) + '%'}</td></tr>`).join('') || '<tr><td colspan="8">No batteries yet.</td></tr>'}
    </table></div><div class="hint">Chemistry mix: ${Object.entries(f.by_chemistry).map(([k, v]) => esc(k) + ': ' + v).join(' · ') || '—'}</div></div>`;
  el.querySelectorAll('tr.click').forEach(r => r.onclick = () => { S.sel = +r.dataset.id; updateTop(); go('live'); });
};

// ---- animated, in-place live view: DOM is built once per battery, values tween instead of re-rendering ----
const RING_C = 2 * Math.PI * 52;
function setHTML(id, html) { const e = $(id); if (e && e._h !== html) { e._h = html; e.innerHTML = html; } }
function setNum(id, val, dec) {
  const e = $(id); if (!e) return;
  if (val === null || val === undefined || Number.isNaN(val)) { e.textContent = '--'; e._v = null; return; }
  const from = e._v ?? val, to = Number(val); e._v = to;
  if (e._raf) cancelAnimationFrame(e._raf);
  if (from === to || window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) { e.textContent = to.toFixed(dec); return; }
  const t0 = performance.now(); e.classList.remove('flash'); void e.offsetWidth; e.classList.add('flash');
  const step = now => { const k = Math.min(1, (now - t0) / 600), eased = 1 - Math.pow(1 - k, 3); e.textContent = (from + (to - from) * eased).toFixed(dec); if (k < 1) e._raf = requestAnimationFrame(step); };
  e._raf = requestAnimationFrame(step);
}
const stat = (id, label, unit, bs) => `<div class="stat"><div class="k">${label} ${bs ? basis(bs) : ''}</div><div class="v"><span id="${id}">--</span><span class="u">${unit || ''}</span></div><div class="s" id="${id}-s"></div></div>`;
const limBar = (id, title) => `<div class="lim"><div class="head"><span>${title}</span><b id="${id}-t"></b></div><div class="bar"><div class="marker" id="${id}-m" style="left:50%"></div></div><div class="ends"><span id="${id}-lo"></span><span id="${id}-hi"></span></div></div>`;
const pct = (v, lo, hi) => Math.max(0, Math.min(100, (v - lo) / (hi - lo) * 100));

function liveKey(b, s) { return `${b.id}|${!!s.limits}|${(s.cell_voltages || []).length}|${s.cell_voltage ? 1 : 0}`; }
function buildLive(el, b, s) {
  const hasCells = s.cell_voltages && s.cell_voltages.length;
  el.dataset.live = liveKey(b, s);
  el.innerHTML = `<div id="lv-wrap"><div id="lv-banners"></div>
  <div class="live-hero glass" id="lv-hero">
    <div class="gauge"><svg viewBox="0 0 120 120"><circle class="track" cx="60" cy="60" r="52"/><circle class="ticks" cx="60" cy="60" r="43"/>
      <circle class="ring" id="lv-ring" cx="60" cy="60" r="52" stroke-dasharray="${RING_C}" stroke-dashoffset="${RING_C}"/></svg>
      <div class="center"><div class="big"><span id="lv-soc">--</span><small>%</small></div><div class="cap" id="lv-op">--</div></div></div>
    <div class="hero-right">
      <h2 style="margin-bottom:14px">${esc(b.name)} <span id="lv-status"></span></h2>
      <div class="hero-numbers">
        <div><div class="n"><span id="lv-v">--</span><small>V</small></div><div class="l">Pack voltage ${basis('MEASURED')}</div></div>
        <div><div class="n"><span id="lv-a">--</span><small>A</small></div><div class="l">Current ${basis('MEASURED')}</div></div>
        <div><div class="n"><span id="lv-w">--</span><small>W</small></div><div class="l">Power ${basis('CALCULATED')}</div></div></div>
      <div class="flow idle" id="lv-flow"><div class="node">Battery</div><svg viewBox="0 0 300 24" preserveAspectRatio="none"><line class="rail" x1="4" y1="12" x2="296" y2="12"/><line class="dots" x1="4" y1="12" x2="296" y2="12"/></svg><div class="node" id="lv-far">Load</div></div>
      <div class="flow-label" id="lv-flowlabel"></div></div></div>
  <div class="grid" id="lv-stats">${stat('lv-temp', 'Temperature', ' °C', 'MEASURED')}${stat('lv-cyc', 'Cycles', '', 'MEASURED')}${stat('lv-res', 'Residual capacity', ' Ah', 'MEASURED')}${stat('lv-nom', 'Nominal capacity', ' Ah', '')}
    ${stat('lv-cr', 'Charge rate', ' C', 'CALCULATED')}${stat('lv-dr', 'Discharge rate', ' C', 'CALCULATED')}
    <div class="stat"><div class="k">Cell voltage</div><div class="v" style="font-size:18px" id="lv-cell">--</div><div class="s" id="lv-cell-s"></div></div>
    <div class="stat"><div class="k">MOSFETs ${basis('MEASURED')}</div><div class="v" style="font-size:18px" id="lv-mos">--</div><div class="s" id="lv-mos-s"></div></div></div>
  <div class="vg-panel glass" style="margin-top:16px"><h2>Operating window ${basis('vs chemistry profile')}</h2>
    ${s.limits ? limBar('lv-tb', 'Temperature') + limBar('lv-vb', 'Cell voltage') : '<div class="hint">No chemistry selected, so limits are unknown. Choose one in Batteries to see the operating window.</div>'}
    ${hasCells ? `<div class="hint" style="margin-top:14px">Individual cells (measured)</div><div class="cells" id="lv-cells">${s.cell_voltages.map(() => '<div class="c" style="height:5%"></div>').join('')}</div>` : ''}</div>
  <div class="vg-panel glass"><h2>Safety findings ${basis('DETERMINISTIC RULES')}</h2><div id="lv-find"></div></div>
  <div class="vg-panel glass"><h2>Charging guidance</h2><div id="advice"></div></div></div>`;
}
function bannerHtml(s, st, live) {
  let h = live ? `<div class="banner ok">Live · last reading ${fmt(ageNow(s), 0)} s ago · timestamp from ${esc(s.time_source)} clock${s.delayed ? ' · <b>delayed delivery</b>' : ''}</div>`
    : `<div class="banner bad"><b>${st}</b>: showing the <b>last known</b> values from ${fmt(ageNow(s), 0)} s ago (${esc(when(s.received_at))}). These are NOT live.</div>`;
  if (s.is_simulated) h += `<div class="banner info"><b>SIMULATED</b> test data, excluded from health analytics and alerts.</div>`;
  if (s.legacy_firmware) h += `<div class="banner warn">Legacy firmware detected: its protection status is unreliable (it misreads the balance bitmask). Flash firmware v2 for verified protection flags.</div>`;
  if (!S.wsOk) h += `<div class="banner warn">Realtime connection lost, reconnecting. Values may be outdated.</div>`;
  return h;
}
function updateLive() {
  const el = $('view'), b = sel(), s = S.snaps[S.sel];
  if (S.view !== 'live' || !b || !s || !s.has_data || el.dataset.live !== liveKey(b, s) || !$('lv-wrap')) return false;
  const st = effState(s), live = st === 'LIVE';
  setHTML('lv-banners', bannerHtml(s, st, live));
  $('lv-wrap').classList.toggle('stale', !live);
  $('lv-hero').classList.toggle('critical', live && s.status === 'critical');
  setHTML('lv-status', statusPill(live ? s.status : 'unknown'));
  const ring = $('lv-ring'); ring.style.strokeDashoffset = RING_C * (1 - (s.soc ?? 0) / 100);
  ring.classList.toggle('low', s.soc !== null && s.soc <= 15); ring.classList.toggle('mid', s.soc !== null && s.soc > 15 && s.soc <= 30);
  setNum('lv-soc', s.soc, 0); setNum('lv-v', s.voltage, 2); setNum('lv-a', s.current, 2); setNum('lv-w', s.power_w, 0);
  $('lv-op').textContent = s.operating_state;
  const flow = $('lv-flow'); flow.className = 'flow ' + (live ? (s.operating_state === 'charging' ? 'charging' : s.operating_state === 'discharging' ? 'discharging' : 'idle') : 'idle');
  $('lv-far').textContent = s.operating_state === 'charging' ? 'Charger' : 'Load';
  $('lv-flowlabel').textContent = !live ? 'no live data' : s.operating_state === 'charging' ? 'Charging' : s.operating_state === 'discharging' ? 'Discharging' : 'Idle';
  setNum('lv-temp', s.temperature, 1); $('lv-temp-s').textContent = s.ntc ? 'NTC: ' + s.ntc.map(x => fmt(x, 1)).join(' / ') : (s.temperature === null ? 'no sensor reported' : '');
  setNum('lv-cyc', s.cycles, 0); setNum('lv-res', s.residual_ah, 2); setNum('lv-nom', s.nominal_ah_used, 1); $('lv-nom-s').textContent = s.nominal_ah_used ? '' : 'set it in Batteries';
  setNum('lv-cr', s.c_rate.charge_c, 2); setNum('lv-dr', s.c_rate.discharge_c, 2);
  const cv = s.cell_voltage;
  $('lv-cell').textContent = cv ? (cv.avg !== undefined ? fmt(cv.avg, 3) + ' V avg' : `${fmt(cv.min, 3)}–${fmt(cv.max, 3)} V`) : 'unknown';
  $('lv-cell-s').textContent = cv ? (cv.basis + (cv.spread_mv !== undefined ? ` · Δ ${fmt(cv.spread_mv, 0)} mV` : '')) : 'set series cells to enable';
  $('lv-mos').textContent = `CHG ${s.chg_mos === null ? '--' : s.chg_mos ? 'ON' : 'OFF'} · DIS ${s.dis_mos === null ? '--' : s.dis_mos ? 'ON' : 'OFF'}`; $('lv-mos-s').textContent = s.balancing ? 'balancing active' : '';
  if (s.limits) {
    const L = s.limits, ch = s.operating_state === 'charging', tlo = ch ? L.temp_chg_min : L.temp_dis_min, thi = ch ? L.temp_chg_max : L.temp_dis_max;
    if (s.temperature !== null) { $('lv-tb-m').style.left = pct(s.temperature, tlo, thi) + '%'; $('lv-tb-t').textContent = fmt(s.temperature, 1) + ' °C'; }
    $('lv-tb-lo').textContent = tlo + ' °C'; $('lv-tb-hi').textContent = thi + ' °C (' + (ch ? 'charging' : 'discharge/idle') + ' window)';
    const cvv = cv ? (cv.avg !== undefined ? cv.avg : (cv.min + cv.max) / 2) : null;
    if (cvv !== null) { $('lv-vb-m').style.left = pct(cvv, L.v_cell_min, L.v_cell_max) + '%'; $('lv-vb-t').textContent = fmt(cvv, 3) + ' V/cell'; } else $('lv-vb-t').textContent = 'set series cells';
    $('lv-vb-lo').textContent = L.v_cell_min + ' V'; $('lv-vb-hi').textContent = L.v_cell_max + ' V per cell';
    const cells = $('lv-cells');
    if (cells && s.cell_voltages) [...cells.children].forEach((c, i) => { const v = s.cell_voltages[i], p = pct(v, L.v_cell_min, L.v_cell_max); c.style.height = Math.max(5, p) + '%'; c.dataset.v = v.toFixed(3) + ' V'; c.className = 'c' + (p > 96 ? ' hi' : p < 4 ? ' lo' : ''); });
  }
  const order = { critical: 0, warning: 1, info: 2 };
  const f = [...s.findings].sort((a, c) => order[a.severity] - order[c.severity]);
  setHTML('lv-find', (f.length ? f.map(x => `<div class="finding">${sevPill(x.severity)}<div><b>${esc(x.code)}</b><br>${esc(x.message)}</div></div>`).join('') : '<div class="okmsg">No findings: everything checked is inside the limits of this battery’s chemistry profile.</div>')
    + (s.protection_flags.length ? `<div class="hint">BMS flags: ${esc(s.protection_flags.join(', '))}</div>` : ''));
  if (Date.now() - S.adviceAt > 10000) { S.adviceAt = Date.now(); api(`/batteries/${b.id}/charging-advice`).then(a => { S.advice = a; setHTML('advice', adviceHtml(a)); }).catch(() => {}); }
  else if (S.advice) setHTML('advice', adviceHtml(S.advice));
  return true;
}
V.live = async el => {
  const b = sel(); if (!b) { el.innerHTML = noBattery; return; }
  const s = S.snaps[b.id];
  if (!s || !s.has_data) { el.innerHTML = `<div class="vg-panel glass"><h2>${esc(b.name)}</h2><div class="banner warn">No telemetry received yet. Link a device and start it (Devices page).</div></div>`; return; }
  if (el.dataset.live !== liveKey(b, s) || !$('lv-wrap')) buildLive(el, b, s);
  updateLive();
};
function adviceHtml(a) {
  if (!a) return '<div class="hint">Loading…</div>';
  if (!a.enabled) return `<div class="banner info">${esc(a.reason)}</div>`;
  const cls = { ok: 'ok', wait: 'warn', do_not_charge: 'bad' }[a.verdict];
  return `<div class="banner ${cls}"><b>${esc(a.verdict.replace(/_/g, ' ').toUpperCase())}</b></div><ul>${a.items.map(i => `<li>${esc(i)}</li>`).join('')}</ul><div class="hint">${esc(a.basis)}</div>`;
}

V.health = async el => {
  const b = sel(); if (!b) { el.innerHTML = noBattery; return; }
  const h = await api(`/batteries/${b.id}/health`);
  const soh = h.soh, rul = h.rul;
  el.innerHTML = `<div class="vg-panel glass"><h2>State of health ${basis(soh.label)}</h2>
    ${soh.value === null ? `<div class="banner info">SOH unavailable. ${esc(soh.reason)}</div>` : `<div class="grid">
      <div class="stat"><div class="k">SOH (capacity-based)</div><div class="v">${fmt(soh.value, 1)}<span class="u">%</span></div><div class="s">confidence: ${esc(soh.confidence)} · ${soh.n_observations} observation(s)</div></div>
      <div class="stat"><div class="k">Estimated capacity</div><div class="v">${fmt(soh.estimated_capacity_ah, 1)}<span class="u">Ah</span></div><div class="s">reference ${fmt(soh.reference_capacity_ah, 1)} Ah (${esc(soh.reference_source)})</div></div></div>
      <div class="hint">Method: ${esc(soh.method)}. ${esc(soh.limitations)}</div>`}
    <h3>Remaining useful life ${basis(rul.label)}</h3>
    ${rul.value_cycles === null ? `<div class="banner info">${esc(rul.reason)}</div>` : `<div class="stat" style="max-width:260px"><div class="k">Cycles remaining (heuristic)</div><div class="v">${rul.value_cycles}</div><div class="s">${esc(rul.method)}</div></div><div class="hint">${esc(rul.reason)} Not a validated degradation model.</div>`}
    <div class="hint">${esc(h.note)} Window: ${h.window_days} days, ${h.samples_used} measured samples (simulated data excluded).</div></div>
    <div class="vg-panel glass"><h2>Capacity observations</h2><div class="tablewrap"><table class="t"><tr><th>When</th><th>Type</th><th>ΔSOC</th><th>Throughput</th><th>Capacity</th><th>± uncertainty</th></tr>
    ${h.capacity_observations.map(o => `<tr><td>${esc(when(o.start))}</td><td>${esc(o.direction)}</td><td>${fmt(o.delta_soc, 0)}%</td><td>${fmt(o.throughput_ah, 2)} Ah</td><td>${fmt(o.capacity_ah, 2)} Ah</td><td>${fmt(o.rel_uncertainty * 100, 1)}%</td></tr>`).join('') || '<tr><td colspan="6">None yet: needs a charge or discharge spanning ≥ 20% SOC with telemetry recording.</td></tr>'}</table></div></div>`;
};

V.history = async el => {
  const b = sel(); if (!b) { el.innerHTML = noBattery; return; }
  el.innerHTML = `<div class="vg-panel glass"><h2>History</h2><div class="row" style="margin-bottom:12px">
    <select id="hm"><option value="voltage">Voltage (V)</option><option value="current">Current (A)</option><option value="soc">SOC (%)</option><option value="temperature">Temperature (°C)</option></select>
    <select id="hr"><option value="60">Last hour</option><option value="360">Last 6 h</option><option value="1440">Last 24 h</option><option value="10080">Last 7 days</option></select>
    <span id="hinfo" class="hint"></span></div><canvas class="chart" id="cv"></canvas></div>`;
  const draw = async () => {
    const m = $('hm').value, mins = +$('hr').value;
    const r = await api(`/batteries/${b.id}/telemetry?since_minutes=${mins}&limit=5000&order=desc`);
    const pts = r.items.filter(i => i[m] !== null).reverse();
    const sim = r.items.filter(i => i.source === 'simulated').length;
    $('hinfo').textContent = `${pts.length} points${r.total > r.items.length ? ` (showing newest ${r.items.length} of ${r.total})` : ''}${sim ? ` · ${sim} simulated` : ''}`;
    chart($('cv'), pts.map(p => [new Date(p.ts).getTime(), p[m]]));
  };
  $('hm').onchange = $('hr').onchange = draw; draw();
};
function chart(cv, pts) {
  const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
  cv.width = w * dpr; cv.height = h * dpr; const g = cv.getContext('2d'); g.scale(dpr, dpr); g.clearRect(0, 0, w, h);
  g.fillStyle = '#8696a7'; g.font = '11px ui-monospace, monospace';
  if (pts.length < 2) { g.fillText('Not enough data in this range.', 20, 30); return; }
  const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]); let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  if (y0 === y1) { y0 -= 1; y1 += 1; } const pad = (y1 - y0) * 0.08; y0 -= pad; y1 += pad;
  const L = 52, R = 12, T = 12, B = 24, X = x => L + (x - x0) / (x1 - x0 || 1) * (w - L - R), Y = y => T + (1 - (y - y0) / (y1 - y0)) * (h - T - B);
  g.strokeStyle = 'rgba(255,255,255,.12)'; for (let i = 0; i <= 4; i++) { const y = T + i * (h - T - B) / 4; g.beginPath(); g.moveTo(L, y); g.lineTo(w - R, y); g.stroke(); g.fillText((y1 - i * (y1 - y0) / 4).toFixed(2), 4, y + 4); }
  g.fillText(new Date(x0).toLocaleTimeString(), L, h - 6); g.fillText(new Date(x1).toLocaleTimeString(), w - 80, h - 6);
  const grad = g.createLinearGradient(0, T, 0, h - B); grad.addColorStop(0, 'rgba(25,240,180,.28)'); grad.addColorStop(1, 'rgba(25,240,180,0)');
  g.beginPath(); pts.forEach((p, i) => i ? g.lineTo(X(p[0]), Y(p[1])) : g.moveTo(X(p[0]), Y(p[1]))); g.lineTo(X(x1), h - B); g.lineTo(X(x0), h - B); g.closePath(); g.fillStyle = grad; g.fill();
  g.strokeStyle = '#19f0b4'; g.lineWidth = 2; g.lineJoin = 'round'; g.beginPath(); pts.forEach((p, i) => i ? g.lineTo(X(p[0]), Y(p[1])) : g.moveTo(X(p[0]), Y(p[1]))); g.stroke();
}

V.events = async el => {
  const b = sel(); if (!b) { el.innerHTML = noBattery; return; }
  el.innerHTML = `<div class="vg-panel glass"><h2>Charge / discharge events</h2><div class="row"><select id="eh"><option value="6">6 h</option><option value="24" selected>24 h</option><option value="168">7 days</option></select></div><div id="ev"></div></div>`;
  const load = async () => {
    const r = await api(`/batteries/${b.id}/events?hours=${$('eh').value}`);
    $('ev').innerHTML = `<div class="tablewrap"><table class="t"><tr><th>Start</th><th>Type</th><th>Duration</th><th>SOC</th><th>Peak current</th><th>Peak C</th><th>Max temp</th><th>Flags</th></tr>
      ${r.events.map(e => `<tr><td>${esc(when(e.start))}</td><td>${esc(e.type)}</td><td>${fmt(e.duration_s / 60, 1)} min</td><td>${fmt(e.soc_start, 0)} → ${fmt(e.soc_end, 0)}%</td><td>${fmt(e.peak_current_a, 1)} A</td><td>${e.peak_c ?? '--'}</td><td>${fmt(e.max_temp_c, 1)} °C</td><td>${e.flags.map(f => `<span class="pill warn">${esc(f)}</span>`).join(' ')}</td></tr>`).join('') || '<tr><td colspan="8">No events in this window.</td></tr>'}</table></div>
      <div class="hint">Thresholds: min duration ${r.thresholds.min_duration_s}s, gap ${r.thresholds.max_gap_s}s, deep-discharge below ${r.thresholds.deep_discharge_soc}% SOC, current dead-band ${r.thresholds.current_deadband_a} A. Fast-charge threshold comes from the chemistry profile.</div>`;
  };
  $('eh').onchange = load; load();
};

V.alerts = async el => {
  const r = await api('/alerts?limit=100');
  el.innerHTML = `<div class="vg-panel glass"><h2>Alerts (${r.total})</h2><div class="tablewrap"><table class="t"><tr><th>Time</th><th>Battery</th><th>Severity</th><th>Alert</th><th></th></tr>
    ${r.items.map(a => `<tr><td>${esc(when(a.created_at))}</td><td>${esc(a.battery)}</td><td>${sevPill(a.severity)}</td><td><b>${esc(a.code)}</b><br>${esc(a.message)}</td>
    <td>${a.acknowledged_at ? '<span class="pill mute">ACKNOWLEDGED</span>' : `<button class="lbtn small" data-ack="${a.id}">Acknowledge</button>`}</td></tr>`).join('') || '<tr><td colspan="5">No alerts.</td></tr>'}</table></div></div>`;
  el.querySelectorAll('[data-ack]').forEach(b => b.onclick = async () => { await api(`/alerts/${b.dataset.ack}/ack`, { method: 'POST' }); render(); });
};

function chemSummary(id, series) {
  const p = S.chem.find(c => c.id === id); if (!p) return 'No chemistry selected: generic monitoring (temperature, current and BMS flags only; per-cell voltage limits disabled).';
  const q = p.params; let t = `${p.name}: ${q.v_cell_min}–${q.v_cell_max} V per cell (nominal ${q.v_cell_nominal} V)`;
  if (series) t += ` → pack ${(q.v_cell_min * series).toFixed(1)}–${(q.v_cell_max * series).toFixed(1)} V for ${series}S`;
  return t + (p.validated ? ' · validated' : ' · generic typical values, NOT validated for your cell: check the datasheet');
}
V.batteries = async el => {
  const cur = S._editBat || {};
  const chemOpts = `<option value="">Unspecified (generic monitoring)</option>` + S.chem.map(c => `<option value="${esc(c.id)}" ${cur.chemistry_id === c.id ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
  const vehOpts = `<option value="">None</option>` + S.vehicles.map(v => `<option value="${v.id}" ${cur.vehicle_id === v.id ? 'selected' : ''}>${esc(v.name)}</option>`).join('');
  el.innerHTML = `<div class="vg-panel glass"><h2>${cur.id ? 'Edit battery' : 'Add battery'}</h2><div class="form">
    <div><label>Name</label><input id="bn" value="${esc(cur.name || '')}"></div>
    <div><label>Battery ID / label</label><input id="bi" value="${esc(cur.battery_identifier || '')}"></div>
    <div><label>Chemistry</label><select id="bc">${chemOpts}</select></div>
    <div><label>Series cells (S)</label><input id="bs" type="number" min="1" value="${cur.series_cells ?? ''}"></div>
    <div><label>Parallel cells (P)</label><input id="bp" type="number" min="1" value="${cur.parallel_cells ?? 1}"></div>
    <div><label>Nominal capacity (Ah)</label><input id="bq" type="number" min="0" step="0.1" value="${cur.nominal_capacity_ah ?? ''}"></div>
    <div><label>Vehicle</label><select id="bv">${vehOpts}</select></div>
    <div><label><input id="bf" type="checkbox" ${cur.chemistry_confirmed ? 'checked' : ''}> I confirm this chemistry is correct</label>
      <div class="hint">Charging guidance and RUL stay disabled until confirmed. Safety monitoring is always on.</div></div></div>
    <div class="hint" id="bsum"></div><div class="row" style="margin-top:12px"><button class="lbtn" id="bsave">${cur.id ? 'Save' : 'Add battery'}</button>${cur.id ? '<button class="lbtn ghost" id="bcancel">Cancel</button>' : ''}</div><div id="bmsg"></div></div>
    <div class="vg-panel glass"><h2>Your batteries</h2><div class="tablewrap"><table class="t"><tr><th>Name</th><th>Chemistry</th><th>Config</th><th></th></tr>
    ${S.batteries.map(b => `<tr><td>${esc(b.name)}</td><td>${esc(b.chemistry_id || 'unspecified')} ${b.chemistry_confirmed ? '<span class="pill ok">confirmed</span>' : ''}</td><td>${b.series_cells ?? '?'}S${b.parallel_cells}P · ${b.nominal_capacity_ah ?? '?'} Ah</td>
    <td><button class="lbtn small ghost" data-e="${b.id}">Edit</button> <button class="lbtn small danger" data-d="${b.id}">Delete</button></td></tr>`).join('') || '<tr><td colspan="4">None yet.</td></tr>'}</table></div></div>
    <div class="vg-panel glass"><h2>Vehicles</h2><div class="row"><input id="vn" placeholder="Vehicle name"><button class="lbtn small" id="vadd">Add</button></div>
    <div class="hint">${S.vehicles.map(v => esc(v.name)).join(' · ') || 'No vehicles yet.'}</div></div>`;
  const sum = () => $('bsum').textContent = chemSummary($('bc').value, +$('bs').value || null); $('bc').onchange = $('bs').oninput = sum; sum();
  $('bsave').onclick = async () => {
    const body = { name: $('bn').value.trim(), battery_identifier: $('bi').value.trim(), chemistry_id: $('bc').value || null, chemistry_confirmed: $('bf').checked,
      series_cells: +$('bs').value || null, parallel_cells: +$('bp').value || 1, nominal_capacity_ah: +$('bq').value || null, vehicle_id: +$('bv').value || null };
    try { await api(cur.id ? `/batteries/${cur.id}` : '/batteries', { method: cur.id ? 'PUT' : 'POST', body }); S._editBat = null; await loadBase(); render(); }
    catch (e) { $('bmsg').innerHTML = `<div class="err">${esc(e.message)}</div>`; }
  };
  if (cur.id) $('bcancel').onclick = () => { S._editBat = null; render(); };
  el.querySelectorAll('[data-e]').forEach(b => b.onclick = () => { S._editBat = S.batteries.find(x => x.id === +b.dataset.e); render(); });
  el.querySelectorAll('[data-d]').forEach(b => b.onclick = async () => { if (confirm('Delete this battery? Its telemetry history is kept but detached.')) { await api(`/batteries/${b.dataset.d}`, { method: 'DELETE' }); await loadBase(); render(); } });
  $('vadd').onclick = async () => { if ($('vn').value.trim()) { await api('/vehicles', { method: 'POST', body: { name: $('vn').value.trim() } }); await loadBase(); render(); } };
};

V.devices = async el => {
  S.devices = await api('/devices'); const st = S.status;
  const batOpts = sel_ => `<option value="">— not linked —</option>` + S.batteries.map(b => `<option value="${b.id}" ${sel_ === b.id ? 'selected' : ''}>${esc(b.name)}</option>`).join('');
  el.innerHTML = `<div class="vg-panel glass"><h2>Register a device</h2><div class="form">
    <div><label>Device ID (letters, digits, _ . -)</label><input id="di" placeholder="esp32-bms-01"></div><div><label>Name</label><input id="dn"></div>
    <div><label>Protocol</label><select id="dp"><option value="jbd-esp32">ESP32 + JBD bridge (bundled firmware)</option><option value="generic">Generic BMS gateway (JSON)</option></select></div>
    <div><label>Link to battery</label><select id="db">${batOpts(null)}</select></div></div>
    <div class="row" style="margin-top:12px"><button class="lbtn" id="dreg">Register</button></div><div id="dout"></div></div>
    <div class="vg-panel glass"><h2>Devices</h2><div class="tablewrap"><table class="t"><tr><th>Device</th><th>State</th><th>Last seen</th><th>Firmware</th><th>Battery</th><th></th></tr>
    ${S.devices.map(d => `<tr><td><b>${esc(d.device_id)}</b><br><span class="hint">${esc(d.protocol)}</span></td><td>${statePill(d.state)}</td><td>${esc(when(d.last_seen))}</td><td>${esc(d.fw_version || 'legacy/unknown')}</td>
      <td><select data-l="${d.id}">${batOpts(d.battery_id)}</select></td><td><button class="lbtn small ghost" data-r="${d.id}">New token</button></td></tr>`).join('') || '<tr><td colspan="6">None yet.</td></tr>'}</table></div>
    <div class="hint">Telemetry topic: <code>${esc(st.telemetry_topic)}</code> · status/last-will: <code>${esc(st.status_topic)}</code> · MQTT ${st.mqtt_enabled ? (st.mqtt_connected ? 'connected' : 'enabled, <b>not connected</b>') : 'disabled (HTTP ingest only)'}.
    Old firmware publishing to <code>${esc(st.legacy_topic)}</code> is mapped to device <code>${esc(st.legacy_device_id)}</code>: register a device with that ID to receive it.</div></div>`;
  $('dreg').onclick = async () => {
    try {
      const r = await api('/devices', { method: 'POST', body: { device_id: $('di').value.trim(), name: $('dn').value.trim(), protocol: $('dp').value, battery_id: +$('db').value || null } });
      $('dout').innerHTML = tokenBox(r); await loadBase();
    } catch (e) { $('dout').innerHTML = `<div class="err">${esc(e.message)}</div>`; }
  };
  el.querySelectorAll('[data-l]').forEach(s => s.onchange = async () => { try { await api(`/devices/${s.dataset.l}`, { method: 'PUT', body: s.value ? { battery_id: +s.value } : { unlink: true } }); await loadBase(); } catch (e) { toast(e.message); } });
  el.querySelectorAll('[data-r]').forEach(b => b.onclick = async () => { if (confirm('Issue a new token? The old one stops working.')) { const r = await api(`/devices/${b.dataset.r}/rotate-token`, { method: 'POST' }); $('dout').innerHTML = tokenBox({ device_id: '<device_id>', token: r.token }); window.scrollTo(0, 0); } });
};
function tokenBox(r) {
  const url = `${location.origin}/api/ingest/${r.device_id}`;
  return `<div class="banner warn" style="margin-top:12px"><b>Device token (shown once):</b><pre class="code">${esc(r.token)}</pre>
  HTTP ingest example (any gateway):<pre class="code">curl -X POST ${esc(url)} \\\n  -H "X-Device-Token: ${esc(r.token)}" -H "Content-Type: application/json" \\\n  -d '{"voltage":52.1,"current":-8.2,"soc":71,"temperature":27.5,"cells":13}'</pre>
  MQTT devices authenticate to the broker with their own broker credentials (see README) and publish to <code>${esc(S.status.telemetry_topic.replace('<device_id>', r.device_id))}</code>.</div>`;
}

const PARAMS = [['v_cell_min', 'Cell min (V)'], ['v_cell_nominal', 'Cell nominal (V)'], ['v_cell_max', 'Cell max (V)'], ['v_warn_margin', 'Voltage warn margin (V)'],
  ['temp_chg_min', 'Charge temp min (°C)'], ['temp_chg_max', 'Charge temp max (°C)'], ['temp_dis_min', 'Discharge temp min (°C)'], ['temp_dis_max', 'Discharge temp max (°C)'], ['temp_warn_margin', 'Temp warn margin (°C)'],
  ['max_charge_c', 'Max charge (C)'], ['fast_charge_c', 'Fast-charge threshold (C)'], ['max_discharge_c', 'Max discharge (C)'],
  ['soc_critical', 'SOC critical (%)'], ['soc_low', 'SOC low (%)'], ['soc_high_warn', 'SOC high warn (%)'], ['daily_soc_min', 'Daily SOC min (%)'], ['daily_soc_max', 'Daily SOC max (%)'],
  ['eol_soh', 'End-of-life SOH (%)'], ['rated_cycles', 'Rated cycles']];
V.chemistry = async el => {
  S.chem = await api('/chemistry'); const admin = S.user.role === 'admin', ed = S._editChem;
  const base = ed ? S.chem.find(c => c.id === ed.id) || {} : {};
  el.innerHTML = `<div class="vg-panel glass"><h2>Chemistry profiles</h2><div class="banner warn">Built-in values are generic typical ranges for each chemistry family and are <b>not validated for your specific cell</b>. Check your datasheet; clone and edit a profile for exact limits.</div>
    <div class="tablewrap"><table class="t"><tr><th>Profile</th><th>Cell V (min–nom–max)</th><th>Charge °C</th><th>Discharge °C</th><th>Max C (chg/dis)</th><th>Rated cycles</th><th>Status</th>${admin ? '<th></th>' : ''}</tr>
    ${S.chem.map(c => { const q = c.params; return `<tr><td><b>${esc(c.name)}</b><br><span class="hint">${esc(c.id)}</span></td><td>${q.v_cell_min}–${q.v_cell_nominal}–${q.v_cell_max}</td><td>${q.temp_chg_min}…${q.temp_chg_max}</td><td>${q.temp_dis_min}…${q.temp_dis_max}</td><td>${q.max_charge_c} / ${q.max_discharge_c}</td><td>${q.rated_cycles}</td>
      <td>${c.validated ? '<span class="pill ok">VALIDATED</span>' : '<span class="pill warn">UNVALIDATED</span>'} ${c.builtin ? '<span class="pill mute">built-in</span>' : '<span class="pill purple">custom</span>'}</td>${admin ? `<td><button class="lbtn small ghost" data-ce="${esc(c.id)}">Edit / clone</button> ${c.builtin ? '' : `<button class="lbtn small danger" data-cd="${esc(c.id)}">Delete</button>`}</td>` : ''}</tr>`; }).join('')}</table></div></div>
    ${admin ? `<div class="vg-panel glass"><h2>${ed ? 'Edit / clone profile' : 'Create custom profile'}</h2><div class="form">
      <div><label>ID (a-z, 0-9, _)</label><input id="cid" value="${ed ? esc(ed.id + (ed.clone ? '_copy' : '')) : ''}" ${ed && !ed.clone ? 'readonly' : ''}></div>
      <div><label>Name</label><input id="cname" value="${esc(base.name || '')}"></div>
      ${PARAMS.map(([k, l]) => `<div><label>${l}</label><input type="number" step="any" data-p="${k}" value="${base.params ? base.params[k] : ''}"></div>`).join('')}
      <div><label>Charge protocol</label><input id="cproto" value="${esc(base.params ? base.params.charge_protocol : 'CC-CV')}"></div>
      <div><label><input type="checkbox" id="cval" ${base.validated ? 'checked' : ''}> Validated against datasheet/tests</label></div></div>
      <div><label class="hint">Notes</label><textarea id="cnotes" style="width:100%" rows="2">${esc(base.notes || '')}</textarea></div>
      <div class="row" style="margin-top:12px"><button class="lbtn" id="csave">${ed && !ed.clone ? 'Save changes' : 'Create profile'}</button>${ed ? '<button class="lbtn ghost" id="ccancel">Cancel</button>' : ''}</div><div id="cmsg"></div></div>` : ''}`;
  if (!admin) return;
  el.querySelectorAll('[data-ce]').forEach(b => b.onclick = () => { const c = S.chem.find(x => x.id === b.dataset.ce); S._editChem = { id: c.id, clone: c.builtin }; render(); });
  el.querySelectorAll('[data-cd]').forEach(b => b.onclick = async () => { if (confirm('Delete profile?')) { try { await api(`/chemistry/${b.dataset.cd}`, { method: 'DELETE' }); render(); } catch (e) { toast(e.message); } } });
  if (ed) $('ccancel').onclick = () => { S._editChem = null; render(); };
  $('csave').onclick = async () => {
    const params = { charge_protocol: $('cproto').value }; el.querySelectorAll('[data-p]').forEach(i => params[i.dataset.p] = i.value === '' ? null : +i.value);
    const body = { name: $('cname').value.trim(), validated: $('cval').checked, notes: $('cnotes').value, params };
    try {
      if (ed && !ed.clone) await api(`/chemistry/${ed.id}`, { method: 'PUT', body }); else await api('/chemistry', { method: 'POST', body: { ...body, id: $('cid').value.trim() } });
      S._editChem = null; S.chem = await api('/chemistry'); render();
    } catch (e) { $('cmsg').innerHTML = `<div class="err">${esc(e.message)}</div>`; }
  };
};

V.admin = async el => {
  const [users, rej, aud, st] = await Promise.all([api('/admin/users'), api('/admin/rejected?limit=30'), api('/admin/audit?limit=30'), api('/system/status')]);
  el.innerHTML = `<div class="vg-panel glass"><h2>System</h2><div class="grid"><div class="stat"><div class="k">MQTT</div><div class="v" style="font-size:18px">${st.mqtt_enabled ? (st.mqtt_connected ? 'connected' : 'NOT connected') : 'disabled'}</div><div class="s">${esc(st.mqtt_host || '')}${st.mqtt_host ? ':' + st.mqtt_port : ''} ${st.mqtt_tls ? '(TLS)' : '(no TLS)'}</div></div>
    <div class="stat"><div class="k">Messages received</div><div class="v">${st.mqtt_messages_received ?? 0}</div><div class="s">${esc(st.mqtt_last_error || '')}</div></div>
    <div class="stat"><div class="k">Retention</div><div class="v">${st.retention_days}<span class="u">days</span></div></div></div></div>
    <div class="vg-panel glass"><h2>Users</h2><div class="tablewrap"><table class="t"><tr><th>Name</th><th>Email</th><th>Role</th><th></th></tr>
    ${users.map(u => `<tr><td>${esc(u.name)}</td><td>${esc(u.email)}</td><td><select data-role="${u.id}"><option ${u.role === 'user' ? 'selected' : ''}>user</option><option ${u.role === 'admin' ? 'selected' : ''}>admin</option></select></td><td><button class="lbtn small ghost" data-rp="${u.id}">Reset password</button></td></tr>`).join('')}</table></div><div id="amsg"></div></div>
    <div class="vg-panel glass"><h2>Rejected messages (kept for diagnosis)</h2><div class="tablewrap"><table class="t"><tr><th>Time</th><th>Device</th><th>Reason</th><th>Payload (truncated)</th></tr>
    ${rej.map(r => `<tr><td>${esc(when(r.ts))}</td><td>${esc(r.device_id)}</td><td>${esc(r.reason)}</td><td><code>${esc(r.raw.slice(0, 120))}</code></td></tr>`).join('') || '<tr><td colspan="4">None.</td></tr>'}</table></div></div>
    <div class="vg-panel glass"><h2>Audit log</h2><div class="tablewrap"><table class="t"><tr><th>Time</th><th>User</th><th>Action</th><th>Target</th></tr>
    ${aud.map(a => `<tr><td>${esc(when(a.ts))}</td><td>${a.user_id ?? ''}</td><td>${esc(a.action)}</td><td>${esc(a.target)}</td></tr>`).join('')}</table></div></div>`;
  el.querySelectorAll('[data-role]').forEach(s => s.onchange = async () => { try { await api(`/admin/users/${s.dataset.role}/role`, { method: 'PUT', body: { role: s.value } }); } catch (e) { toast(e.message); render(); } });
  el.querySelectorAll('[data-rp]').forEach(b => b.onclick = async () => { if (confirm('Generate a temporary password for this user?')) { const r = await api(`/admin/users/${b.dataset.rp}/reset-password`, { method: 'POST' }); $('amsg').innerHTML = `<div class="banner warn">Temporary password (shown once): <b>${esc(r.temporary_password)}</b></div>`; } });
};

// ---------------------------------------------------------------- boot
$('logout').onclick = () => { clearSession(); location.href = 'login.html'; };
$('batSel').onchange = e => { S.sel = +e.target.value; S.advice = null; S.adviceAt = 0; updateTop(); go(S.view); };
(async () => {
  buildNav(); $('view').classList.add('view-enter');
  try { await loadBase(); } catch (e) { toast(e.message); }
  connectWS(); render();
  setInterval(() => { updateTop(); if (S.view === 'live' && !updateLive()) render(); }, 1000);      // keeps "age" and LIVE/STALE honest
  setInterval(() => { if (S.view === 'overview') render(); }, 10000);
})();
