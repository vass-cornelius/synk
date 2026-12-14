'use strict';

/* ======================================================================
 * Synk desktop app — front end
 * Talks to the local Python API (app/server.py), which wraps logic.py.
 * ==================================================================== */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const TOKEN = new URLSearchParams(location.search).get('token') || '';
// Must have ProjectColors.PALETTE_SIZE (service.py) entries: the server hands out the index.
const PALETTE = ['#2f80d1', '#2e9d4d', '#e0662f', '#c03f8f', '#7a4fd0', '#0f9d8a', '#d14545', '#c99a06', '#5b5bd6', '#8a6d1d', '#3b8a9e', '#56708a'];

const state = {
  date: todayISO(),
  view: 'day',
  status: null,
  day: null,
  week: null,
  projects: null,
  checked: {},        // connector fields: key ("jira.jira_key") -> { value, label } once the value was looked up
  options: {},        // connector fields: key@project -> values to pick from (e.g. recent JIRA tickets)
  fieldsSig: null,    // which connector fields the form shows, to re-render them only when that changes
  connectorSettings: null,  // settings view: each connector's form and values, as /api/settings gave them
  preview: null,
  startAuto: true,
  saving: false,
  seq: { day: 0, week: 0, projects: 0, preview: 0, fields: {} },
  reminder: null,
  filter: null,       // day view: { key, project, customer, color } to show one project only
  showAllProjects: false,  // entry form: also list projects hidden because they aren't planned this week
  editing: null,      // entry form: { entry, draft } while it changes an existing entry; draft = the new-entry form to restore
  started: false,
};

/* ---------------- utilities ---------------- */

function pad(n) { return String(n).padStart(2, '0'); }
function toISO(d) { return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function todayISO() { return toISO(new Date()); }
function fromISO(s) { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); }
function addDays(iso, n) { const d = fromISO(iso); d.setDate(d.getDate() + n); return toISO(d); }
function toMinutes(hhmm) { const [h, m] = hhmm.split(':').map(Number); return h * 60 + m; }
function fromMinutes(min) { return `${pad(Math.floor(min / 60))}:${pad(min % 60)}`; }
function fmtHours(hours) { const m = Math.round((hours || 0) * 60); return `${Math.floor(m / 60)}:${pad(m % 60)}`; }
function fmtDur(min) { return min >= 60 ? `${Math.floor(min / 60)}h${min % 60 ? ` ${min % 60}m` : ''}` : `${min} min`; }
function nowHHMM() { const d = new Date(); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; }
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function colorFor(entry) {
  // The server gives each project a fixed palette slot, so it keeps its color on every day and week.
  if (Number.isInteger(entry.color)) return PALETTE[entry.color % PALETTE.length];
  let h = 0;
  for (const ch of String(entry.project)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}
function trunc(s, n) { s = String(s || ''); return s.length > n ? `${s.slice(0, n - 1)}…` : s; }
/** An entry's links (e.g. its JIRA ticket) as { connectorId: values }, the shape the form and the API use. */
function entryLinks(e) {
  return Object.fromEntries((e.links || []).map(l => [l.connector, l.values]));
}
function linkChips(e) {
  return (e.links || []).map(l => `<span class="link-chip" title="${esc(l.name)}">${esc(l.label)}</span>`).join('');
}
function projectKey(e) { return e.project_id != null ? String(e.project_id) : `name:${e.project}`; }
/** Sums hours per project, largest first. `days` is a list of entry lists (one per day). */
function projectTotals(days) {
  const map = new Map();
  days.forEach((entries, i) => {
    for (const e of entries) {
      const k = projectKey(e);
      if (!map.has(k)) {
        map.set(k, { key: k, project: e.project, customer: e.customer, color: colorFor(e), hours: 0,
          perDay: days.map(() => 0), perDayEntries: days.map(() => []) });
      }
      const p = map.get(k);
      p.hours += e.hours || 0;
      p.perDay[i] += e.hours || 0;
      p.perDayEntries[i].push(e);
    }
  });
  return Array.from(map.values()).sort((a, b) => b.hours - a.hours || a.project.localeCompare(b.project));
}
/**
 * Adds Moco planning to projectTotals() rows: each row gets `planned` and `plannedPerDay`.
 * Projects that are planned but have nothing booked yet are appended, largest plan first.
 */
function withPlanned(totals, planned, nDays) {
  const rows = totals.map(p => ({ ...p, planned: 0, plannedPerDay: Array(nDays).fill(0) }));
  const byKey = new Map(rows.map(p => [p.key, p]));
  const extra = [];
  for (const pl of planned || []) {
    const k = projectKey(pl);
    let row = byKey.get(k);
    if (!row) {
      row = { key: k, project: pl.project, customer: pl.customer, color: colorFor(pl), hours: 0,
        perDay: Array(nDays).fill(0), perDayEntries: Array.from({ length: nDays }, () => []),
        planned: 0, plannedPerDay: Array(nDays).fill(0) };
      byKey.set(k, row);
      extra.push(row);
    }
    row.planned += pl.hours || 0;
    (pl.per_day || [pl.hours || 0]).forEach((h, i) => { row.plannedPerDay[i] += h; });
  }
  extra.sort((a, b) => b.planned - a.planned || a.project.localeCompare(b.project));
  return rows.concat(extra);
}
/** "1:30 / 4:00" with the plan part styled; just "1:30" when nothing is planned. */
function warnOverPlan() { return !!(state.status && state.status.warn_over_plan); }
/** Mirrors logic.over_plan_hours: how far booked goes over a plan; 0 without a plan. */
function overPlan(planned, booked) {
  if (!planned || planned <= 0) return 0;
  const over = booked - planned;
  return over > 1e-6 ? over : 0;
}
function bookedVsPlanned(booked, planned) {
  if (!planned) return fmtHours(booked);
  const cls = warnOverPlan() && overPlan(planned, booked) ? 'plan over'
    : booked >= planned - 1e-6 ? 'plan met' : 'plan';
  return `${fmtHours(booked)}<span class="${cls}"> / ${fmtHours(planned)}</span>`;
}
function planTip(booked, planned) {
  if (!planned) return `Booked ${fmtHours(booked)} h · nothing planned`;
  const diff = booked - planned;
  const rest = Math.abs(diff) < 1e-6 ? 'as planned' : diff < 0 ? `${fmtHours(-diff)} h left` : `${fmtHours(diff)} h over plan`;
  return `Booked ${fmtHours(booked)} h of ${fmtHours(planned)} h planned · ${rest}`;
}
function longDate(iso, opts = { weekday: 'long', day: 'numeric', month: 'long' }) {
  return fromISO(iso).toLocaleDateString(undefined, opts);
}
function relativeDay(iso) {
  const diff = Math.round((fromISO(iso) - fromISO(todayISO())) / 86400000);
  if (diff === 0) return 'Today';
  if (diff === -1) return 'Yesterday';
  if (diff === 1) return 'Tomorrow';
  return diff < 0 ? `${-diff} days ago` : `in ${diff} days`;
}
function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}
function isTyping(el) {
  return el && (el.isContentEditable || ['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName));
}

async function api(path, { method = 'GET', body } = {}) {
  const res = await fetch(path, {
    method,
    headers: { 'X-Synk-Token': TOKEN, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = {};
  try { data = await res.json(); } catch (_) { /* empty */ }
  if (!res.ok) {
    const err = new Error(data.error || `Request failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  return data;
}

function toast(message, kind = 'ok', ms = 4200) {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = message;
  $('#toasts').appendChild(el);
  setTimeout(() => el.remove(), ms);
}

function showBanner(kind, text, actions = []) {
  const b = $('#banner');
  b.className = `banner ${kind}`;
  $('.banner-text', b).textContent = text;
  const box = $('.banner-actions', b);
  box.innerHTML = '';
  for (const a of actions) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn small ghost';
    btn.textContent = a.label;
    btn.addEventListener('click', a.onClick);
    box.appendChild(btn);
  }
}
function hideBanner() { $('#banner').classList.add('hidden'); }

/* ---------------- launch screen ---------------- */

function splashMsg(text) {
  const el = $('#splash-msg');
  if (el) el.textContent = text;
}
/** Fades out the launch screen; safe to call more than once. */
function hideSplash() {
  const el = $('#splash');
  if (!el || el.classList.contains('out')) return;
  el.classList.add('out');
  setTimeout(() => el.remove(), 400);
}

/* ---------------- connection ---------------- */

function renderConn() {
  const pill = $('#conn-pill');
  const st = state.status;
  pill.classList.remove('ok', 'busy', 'bad');
  let label = 'Offline';
  if (!st || st.connecting) { pill.classList.add('busy'); label = 'Connecting…'; }
  else if (st.connected) {
    pill.classList.add('ok');
    const cs = st.connectors || [];
    label = `Moco${cs.map(c => ` · ${c.summary}`).join('')}`;
    const who = st.user && st.user.firstname ? `${st.user.firstname} ${st.user.lastname || ''}`.trim() : 'you';
    pill.title = `Connected to ${st.moco_subdomain}.mocoapp.com as ${who}` +
      cs.map(c => `\n${c.detail}`).join('') + '\nClick to reconnect';
  } else { pill.classList.add('bad'); label = 'Not connected'; pill.title = st.error || ''; }
  $('.label', pill).textContent = label;
  renderRulesHint();
  const sig = JSON.stringify(((st && st.connectors) || []).map(c => [c.id, c.fields]));
  if (sig !== state.fieldsSig) { state.fieldsSig = sig; renderConnectorFields(); }
}

async function pollStatus() {
  try {
    state.status = await api('/api/status');
  } catch (e) {
    hideSplash();
    showBanner('error', `Can't reach the Synk backend: ${e.message}`, [{ label: 'Retry', onClick: pollStatus }]);
    return;
  }
  renderConn();
  const st = state.status;
  if (st.connecting) {
    splashMsg('Connecting to Moco and JIRA…');
    showBanner('info', 'Connecting to Moco and JIRA…');
    setTimeout(pollStatus, 700);
    return;
  }
  if (!st.connected) {
    hideSplash();  // the banner and settings need to be seen
    showBanner('error', st.error || 'Not connected.', [
      { label: 'Retry', onClick: reconnect },
      { label: 'Open settings', onClick: () => switchView('settings') },
    ]);
    if (!st.configured) switchView('settings');
    renderDayEmpty('Not connected', 'Check your settings, then retry.');
    return;
  }
  hideBanner();
  splashMsg(state.view === 'week' ? 'Loading your week…' : 'Loading your day…');
  // Keep the launch screen up until the view and the project list are filled in.
  Promise.allSettled([loadCurrentView(), loadProjects()]).then(hideSplash);
  refreshReminder();
  if (!state.started) {
    state.started = true;
    setInterval(refreshReminder, 60000);
    setInterval(renderReminder, 20000);
  }
}

async function reconnect() {
  state.status = { ...(state.status || {}), connecting: true };
  renderConn();
  showBanner('info', 'Reconnecting…');
  try { await api('/api/connect', { method: 'POST' }); } catch (_) { /* status poll reports */ }
  state.projects = null;
  pollStatus();
}

function connected() { return state.status && state.status.connected; }

/* ---------------- views & date ---------------- */

function switchView(view) {
  state.view = view;
  for (const b of $$('.seg')) {
    const on = b.dataset.view === view;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', String(on));
  }
  for (const v of ['day', 'week', 'settings']) $(`#view-${v}`).classList.toggle('hidden', v !== view);
  $('#datenav').style.visibility = view === 'settings' ? 'hidden' : '';
  if (view === 'settings') loadSettings();
  else loadCurrentView();
}

function setDate(iso) {
  if (!iso) return;
  const changed = iso !== state.date;
  if (changed && state.editing) endEdit();
  state.date = iso;
  $('#date').value = iso;
  renderFormMode();
  if (changed && connected()) {
    loadCurrentView();
    loadProjects();
  }
}

function step(dir) {
  setDate(addDays(state.date, dir * (state.view === 'week' ? 7 : 1)));
}

function loadCurrentView() {
  if (!connected()) return Promise.resolve();
  if (state.view === 'day') return loadDay();
  if (state.view === 'week') return loadWeek();
  return Promise.resolve();
}

/* ---------------- day view ---------------- */

function renderDayEmpty(title, text) {
  $('#timeline').innerHTML = '';
  $('#day-projects').innerHTML = '';
  $('#day-projects').hidden = true;
  $('#entries').innerHTML = `<li class="empty"><strong>${esc(title)}</strong>${esc(text)}</li>`;
}

async function loadDay() {
  const seq = ++state.seq.day;
  const date = state.date;
  renderDayHeader(date, null);
  if (!state.day || state.day.date !== date) {
    $('#entries').innerHTML = '<li class="skeleton"></li><li class="skeleton"></li><li class="skeleton"></li>';
    $('#timeline').innerHTML = '';
    $('#day-projects').innerHTML = '';
    $('#day-projects').hidden = true;
  }
  try {
    const data = await api(`/api/day?date=${date}`);
    if (seq !== state.seq.day) return;
    state.day = data;
    if (state.editing && !data.entries.some(e => e.id === state.editing.entry.id)) {
      endEdit();
      toast('The entry you were changing is gone from Moco.', 'warn');
    }
    renderDay();
    prefillStart();
    schedulePreview();
  } catch (e) {
    if (seq !== state.seq.day) return;
    renderDayEmpty('Could not load entries', e.message);
  }
}

function renderDayHeader(date, day) {
  $('#day-title').textContent = longDate(date);
  const rel = relativeDay(date);
  const f = state.filter;
  const shown = day ? filteredEntries(day.entries) : null;
  const count = day ? day.entries.length : null;
  $('#day-sub').textContent = count === null ? rel
    : f ? `${rel} · ${shown.length} of ${count} ${count === 1 ? 'entry' : 'entries'}`
    : `${rel} · ${count} ${count === 1 ? 'entry' : 'entries'}`;
  $('#day-total-label').textContent = f ? 'This project' : 'Booked';
  $('#day-total').textContent = day ? fmtHours(f ? shown.reduce((a, e) => a + (e.hours || 0), 0) : day.total_hours) : '–';
  const of = $('#day-total-of');
  of.textContent = !day ? '' : f ? `of ${fmtHours(day.total_hours)} booked`
    : day.planned_total ? `of ${fmtHours(day.planned_total)} planned` : '';
  of.title = day && day.planning_error ? `Moco planning could not be loaded: ${day.planning_error}` : '';
  renderFilterBar();
}

/* ---------------- project filter (day view) ---------------- */

function filteredEntries(entries) {
  return state.filter ? entries.filter(e => projectKey(e) === state.filter.key) : entries;
}

function filterFromEntry(e) {
  return { key: projectKey(e), project: e.project, customer: e.customer, color: colorFor(e) };
}

function setFilter(filter) {
  state.filter = filter;
  // Only redraw entries we actually have for the shown date (a load may be in flight or have failed).
  if (state.day && state.day.date === state.date) renderDay();
  else renderDayHeader(state.date, null);
}

function renderFilterBar() {
  const bar = $('#day-filter');
  const f = state.filter;
  bar.hidden = !f;
  if (!f) { bar.innerHTML = ''; return; }
  bar.style.setProperty('--c', f.color);
  bar.innerHTML = `<span class="pt-dot"></span>
    <span class="df-text">Showing only <strong>${esc(f.project)}</strong>${f.customer ? ` <span class="muted">${esc(f.customer)}</span>` : ''}</span>
    <button type="button" class="chip" data-clear-filter title="Show all projects (Esc)">Show all ✕</button>`;
}

function timedEntries() {
  return (state.day ? state.day.entries : []).filter(e => e.start && e.end);
}

/** Timed entries other than the one being changed: what a new or changed entry must not overlap. */
function otherTimedEntries() {
  const id = state.editing && state.editing.entry.id;
  return timedEntries().filter(e => e.id !== id);
}

/** Booked and planned hours per project for the shown day. */
function dayProjectRows() {
  const day = state.day;
  return withPlanned(projectTotals([day ? day.entries : []]), day ? day.planned : [], 1);
}

function renderDayProjects() {
  const box = $('#day-projects');
  const totals = dayProjectRows();
  if (!totals.length) { box.innerHTML = ''; box.hidden = true; return; }
  const sum = totals.reduce((a, p) => a + p.hours, 0) || 1;
  const f = state.filter;
  const cls = p => (f ? (p.key === f.key ? ' active' : ' dim') : '');
  box.hidden = false;
  box.innerHTML = `<div class="ptotals-bar">${totals.filter(p => p.hours).map(p =>
    `<span class="${cls(p).trim()}" style="--c:${p.color};flex-grow:${p.hours}" title="${esc(`${p.project} · ${fmtHours(p.hours)} h`)}"></span>`).join('')}</div>
    <ul class="ptotals">${totals.map(p => `<li class="${cls(p).trim()}" style="--c:${p.color}">
      <button type="button" data-project="${esc(p.key)}" aria-pressed="${f && p.key === f.key ? 'true' : 'false'}"
        title="${esc(`${planTip(p.hours, p.planned)}\n${f && p.key === f.key ? 'Click to show all projects' : 'Click to show only this project'}`)}">
        <span class="pt-dot"></span>
        <span class="pt-name"><span class="pt-project">${esc(p.project)}</span>${p.customer ? `<span class="pt-customer">${esc(p.customer)}</span>` : ''}</span>
        <span class="pt-share">${p.hours ? `${Math.round((p.hours / sum) * 100)}%` : ''}</span>
        <span class="pt-hours">${bookedVsPlanned(p.hours, p.planned)}</span>
      </button>
    </li>`).join('')}</ul>`;
}

function renderDay() {
  const day = state.day;
  renderDayHeader(day.date, day);
  renderTimeline();
  renderDayProjects();
  const list = $('#entries');
  if (!day.entries.length) {
    renderDayEmpty('No entries yet', 'Fill in the form to log your first block of time for this day.');
    renderTimeline();
    renderDayProjects();  // still show what is planned for the day
    return;
  }
  const parts = [];
  const f = state.filter;
  let prev = null;
  for (const e of day.entries) {
    let overlap = false;
    const shown = !f || projectKey(e) === f.key;
    if (prev && prev.end && e.start) {
      const gap = toMinutes(e.start) - toMinutes(prev.end);
      // Gaps are between all entries, so they are hidden while one project is filtered.
      if (gap > 0 && !f) {
        parts.push(`<li class="gap"><span>Gap ${prev.end}–${e.start} · ${fmtDur(gap)}</span>
          <button type="button" class="chip" data-fill="${prev.end}-${e.start}">Fill this gap</button></li>`);
      } else if (gap < 0) overlap = true;
    }
    if (!shown) { if (e.end) prev = e; continue; }
    const color = colorFor(e);
    const time = e.start
      ? `${e.start}<br><span class="to">${e.end}</span>`
      : '<span class="to">no time</span>';
    const desc = e.comment;
    const editing = state.editing && state.editing.entry.id === e.id;
    const cls = `entry${e.locked ? '' : ' can-edit'}${editing ? ' editing' : ''}`;
    const tip = e.locked ? `Can't be changed: ${e.locked}` : 'Click to change or delete';
    const action = e.locked
      ? `<span class="e-lock" title="${esc(tip)}">🔒</span>`
      : `<button type="button" class="e-edit" data-edit="${e.id}" aria-label="Change this entry" title="${esc(tip)}">✎ Edit</button>`;
    parts.push(`<li class="${cls}" style="--c:${color}" data-id="${e.id}" title="${esc(tip)}">
      <div class="e-time">${time}</div>
      <div class="e-main">
        <div class="e-title"><span class="e-project">${esc(e.project)}</span>${e.customer ? `<span class="e-customer">${esc(e.customer)}</span>` : ''}
          ${overlap ? '<span class="overlap-flag" title="Overlaps the previous entry">⚠ overlap</span>' : ''}</div>
        <div class="e-desc">${linkChips(e)}${esc(desc) || (e.links && e.links.length ? '' : '<span class="muted">No description</span>')}</div>
      </div>
      <div class="e-meta"><span class="e-hours">${fmtHours(e.hours)}</span><span class="e-task${e.billable === false ? ' nonbill' : ''}">${esc(e.task)}</span>${action}</div>
    </li>`);
    if (e.end) prev = e;
  }
  list.innerHTML = parts.length ? parts.join('')
    : `<li class="empty"><strong>Nothing for ${esc(f.project)} on this day</strong>
        <button type="button" class="chip" data-clear-filter>Show all projects</button></li>`;
}

function renderTimeline() {
  const tl = $('#timeline');
  // While an entry is being changed, the draft block shows it where it will be.
  const draft = state.preview;
  const entries = draft ? otherTimedEntries() : timedEntries();
  const isToday = state.date === todayISO();
  let lo = 8 * 60, hi = 18 * 60;
  for (const e of entries) { lo = Math.min(lo, toMinutes(e.start)); hi = Math.max(hi, toMinutes(e.end)); }
  if (draft) { lo = Math.min(lo, toMinutes(draft.start)); hi = Math.max(hi, toMinutes(draft.end)); }
  lo = Math.floor(lo / 60) * 60;
  hi = Math.ceil(hi / 60) * 60;
  const span = Math.max(hi - lo, 60);
  const pct = m => ((m - lo) / span) * 100;

  let blocks = '';
  for (const e of entries) {
    const s = toMinutes(e.start), en = toMinutes(e.end);
    const dim = state.filter && projectKey(e) !== state.filter.key ? ' dim' : '';
    blocks += `<div class="block${dim}" style="--c:${colorFor(e)};left:${pct(s)}%;width:${Math.max(pct(en) - pct(s), 0.4)}%" title="${esc(`${e.start}–${e.end} ${e.project}`)}"></div>`;
  }
  if (draft) {
    const s = toMinutes(draft.start), en = toMinutes(draft.end);
    blocks += `<div class="block draft" style="left:${pct(s)}%;width:${Math.max(pct(en) - pct(s), 0.4)}%" title="${state.editing ? 'Changed entry' : 'New entry'}"></div>`;
  }
  let ticks = '';
  const stepH = span > 12 * 60 ? 3 : 2;
  for (let m = lo; m <= hi; m += stepH * 60) ticks += `<span class="tick" style="left:${pct(m)}%">${pad(m / 60)}</span>`;
  let now = '';
  if (isToday) {
    const n = toMinutes(nowHHMM());
    if (n >= lo && n <= hi) now = `<span class="now" style="left:${pct(n)}%" title="Now"></span>`;
  }
  tl.innerHTML = `<div class="rail">${blocks}</div>${now}${ticks}`;
}

/* ---------------- projects & tasks ---------------- */

async function loadProjects() {
  if (!connected()) return;
  const seq = ++state.seq.projects;
  const sel = $('#f-project');
  if (!state.projects) sel.innerHTML = '<option>Loading projects…</option>';
  try {
    const data = await api(`/api/projects?date=${state.date}`);
    if (seq !== state.seq.projects) return;
    state.projects = data;
    renderProjects();
  } catch (e) {
    if (seq !== state.seq.projects) return;
    sel.innerHTML = '<option value="">Could not load projects</option>';
    toast(e.message, 'error');
  }
}

function currentProject() {
  const id = $('#f-project').value;
  return state.projects ? state.projects.projects.find(p => String(p.id) === id) : null;
}

const SHOW_ALL = '__all', ONLY_PLANNED = '__planned';

function renderProjects() {
  const sel = $('#f-project');
  const previous = sel.dataset.chosen || '';
  const all = state.projects.projects;
  const hiddenCount = all.filter(p => p.hidden).length;
  const showAll = state.showAllProjects || !hiddenCount;
  const projects = showAll ? all : all.filter(p => !p.hidden);
  const default_project_id = hiddenCount && showAll ? state.projects.all_default_project_id : state.projects.default_project_id;
  if (!projects.length) {
    sel.innerHTML = '<option value="">No assigned projects with active tasks</option>';
    renderTasks();
    return;
  }
  const groups = new Map();
  for (const p of projects) {
    if (!groups.has(p.customer)) groups.set(p.customer, []);
    groups.get(p.customer).push(p);
  }
  let html = '';
  for (const [customer, items] of groups) {
    html += `<optgroup label="${esc(customer)}">`;
    for (const p of items) {
      const star = p.id === default_project_id ? ' ★' : '';
      html += `<option value="${p.id}">${esc(p.name)}${star}</option>`;
    }
    html += '</optgroup>';
  }
  if (hiddenCount) {
    html += showAll
      ? `<optgroup label="──────────"><option value="${ONLY_PLANNED}">Only projects planned this week</option></optgroup>`
      : `<optgroup label="──────────"><option value="${SHOW_ALL}">Show all projects (${hiddenCount} not planned this week)…</option></optgroup>`;
  }
  sel.innerHTML = html;
  const ids = projects.map(p => String(p.id));
  sel.value = ids.includes(previous) ? previous : String(default_project_id ?? projects[0].id);
  renderTasks();
}

function renderTasks(preferDefault = false) {
  const sel = $('#f-task');
  const project = currentProject();
  if (!project) { sel.innerHTML = ''; return; }
  const previous = preferDefault ? '' : sel.value;
  sel.innerHTML = project.tasks.map(t => `<option value="${t.id}">${esc(t.name)}${t.id === project.default_task_id ? ' ★' : ''}</option>`).join('');
  const ids = project.tasks.map(t => String(t.id));
  sel.value = ids.includes(previous) ? previous : String(project.default_task_id ?? (project.tasks[0] || {}).id ?? '');
  applyProjectConnectors();
}

/* ---------------- connectors (JIRA, …) ---------------- */
// Each connector the server reports (state.status.connectors) asks for its own fields per entry; the form
// renders them from their descriptions. Values travel as links: { connectorId: { fieldName: value } }.

function connectorFields() {
  const cs = (state.status && state.status.connectors) || [];
  return cs.flatMap(c => c.fields.map(f => ({ connector: c, field: f, key: `${c.id}.${f.name}` })));
}

function fieldParts(key) {
  const box = $$('#connector-fields [data-cfield]').find(b => b.dataset.cfield === key);
  if (!box) return null;
  const def = connectorFields().find(d => d.key === key);
  return def && { ...def, box, input: $('input', box), hint: $('.hint', box), menu: $('.menu', box), btn: $('.c-options', box) };
}

function renderConnectorFields() {
  const keep = readLinks(true);
  $('#connector-fields').innerHTML = connectorFields().map(({ connector: c, field: f, key }) => {
    const id = `f-c-${c.id}-${f.name}`;
    return `<div class="field c-field" data-cfield="${esc(key)}">
      <label for="${id}">${esc(f.label)}${f.optional ? ' <span class="optional">optional</span>' : ''}</label>
      <div class="input-row">
        <input id="${id}" placeholder="${esc(f.placeholder)}" spellcheck="false" autocomplete="off"${f.uppercase ? ' autocapitalize="characters"' : ''}>
        ${f.has_options ? `<button type="button" class="btn ghost c-options" aria-haspopup="listbox" aria-controls="${id}-menu" aria-expanded="false">${esc(f.options_label)}</button>` : ''}
      </div>
      <div class="hint"></div>
      ${f.has_options ? `<div class="menu hidden" id="${id}-menu" role="listbox"></div>` : ''}
    </div>`;
  }).join('');
  writeLinks(keep);
}

/** Shows only the connectors that mirror entries of the chosen project. */
function applyProjectConnectors() {
  const project = state.projects && currentProject();
  for (const { connector, key } of connectorFields()) {
    const parts = fieldParts(key);
    if (parts) parts.box.hidden = !!(project && project.connectors && !project.connectors.includes(connector.id));
  }
}

/** The values in the connector fields; hidden ones only with all = true. */
function readLinks(all = false) {
  const links = {};
  for (const { connector, field, key } of connectorFields()) {
    const parts = fieldParts(key);
    if (!parts || (parts.box.hidden && !all)) continue;
    let value = parts.input.value.trim();
    if (field.uppercase) value = value.toUpperCase();
    if (value) (links[connector.id] = links[connector.id] || {})[field.name] = value;
  }
  return links;
}

function writeLinks(links) {
  for (const { connector, field, key } of connectorFields()) {
    const parts = fieldParts(key);
    if (!parts) continue;
    parts.input.value = ((links || {})[connector.id] || {})[field.name] || '';
    resetField(key);
    toggleOptions(key, false);
  }
  applyProjectConnectors();
}

function setFieldHint(key, kind, text) {
  const parts = fieldParts(key);
  if (!parts) return;
  parts.hint.className = `hint ${kind || ''}`;
  parts.hint.textContent = text || '';
}

function resetField(key) {
  delete state.checked[key];
  const parts = fieldParts(key);
  if (parts) parts.input.classList.remove('invalid');
  setFieldHint(key, '', '');
}

/** Looks a field's value up (e.g. a JIRA ticket's summary). Returns { value, label }, or null if it isn't valid. */
async function checkField(key) {
  const parts = fieldParts(key);
  if (!parts || parts.box.hidden) return null;
  const { connector, field, input } = parts;
  let value = input.value.trim();
  if (field.uppercase) value = value.toUpperCase();
  input.classList.remove('invalid');
  if (!value) { resetField(key); return null; }
  if (!field.checkable) return { value };
  if (state.checked[key] && state.checked[key].value === value) return state.checked[key];
  if (field.pattern && !new RegExp(field.pattern).test(value)) {
    setFieldHint(key, 'bad', field.pattern_hint || 'Invalid format.');
    return null;
  }
  const seq = state.seq.fields[key] = (state.seq.fields[key] || 0) + 1;
  setFieldHint(key, 'busy', `Checking ${value}…`);
  try {
    const q = new URLSearchParams({ connector: connector.id, field: field.name, value });
    const res = await api(`/api/connectors/check?${q}`);
    if (seq !== state.seq.fields[key]) return null;
    state.checked[key] = res;
    setFieldHint(key, 'ok', `✓ ${res.label}`);
    schedulePreview();
    return res;
  } catch (e) {
    if (seq !== state.seq.fields[key]) return null;
    delete state.checked[key];
    input.classList.add('invalid');
    setFieldHint(key, 'bad', e.message);
    return null;
  }
}

/** Checks every filled, shown field that can be checked; returns false if one isn't valid (and focuses it). */
async function checkFields() {
  for (const { field, key } of connectorFields()) {
    const parts = fieldParts(key);
    if (!parts || parts.box.hidden) continue;
    if (!parts.input.value.trim()) {
      if (!field.optional) { parts.input.focus(); toast(`${field.label} is required.`, 'error'); return false; }
      continue;
    }
    if (field.checkable && !(await checkField(key))) { parts.input.focus(); return false; }
  }
  return true;
}

function closeOptionMenus() {
  for (const { key } of connectorFields()) toggleOptions(key, false);
}

function anyOptionMenuOpen() {
  return $$('#connector-fields .menu').some(m => !m.classList.contains('hidden'));
}

async function toggleOptions(key, force) {
  const parts = fieldParts(key);
  if (!parts || !parts.menu) return;
  const { connector, field, menu, btn } = parts;
  const open = force !== undefined ? force : menu.classList.contains('hidden');
  menu.classList.toggle('hidden', !open);
  btn.setAttribute('aria-expanded', String(open));
  if (!open) return;
  const pid = $('#f-project').value || '';
  const cacheKey = `${key}@${pid}`;
  if (!state.options[cacheKey]) {
    menu.innerHTML = '<div class="m-empty">Loading…</div>';
    try {
      const q = new URLSearchParams({ connector: connector.id, field: field.name, project_id: pid, date: state.date });
      state.options[cacheKey] = (await api(`/api/connectors/options?${q}`)).options;
    } catch (e) {
      menu.innerHTML = `<div class="m-empty">${esc(e.message)}</div>`;
      return;
    }
  }
  const options = state.options[cacheKey];
  menu.dataset.cache = cacheKey;
  if (!options.length) { menu.innerHTML = `<div class="m-empty">${esc(field.options_empty)}</div>`; return; }
  menu.innerHTML = options.map((o, idx) => `<button type="button" data-idx="${idx}">
    ${o.group ? `<span class="m-inst">${esc(o.group)}</span>` : ''}<span class="m-key">${esc(o.value)}</span>${esc(o.label)}</button>`).join('');
}

function pickOption(key, option) {
  const parts = fieldParts(key);
  if (!parts) return;
  parts.input.value = option.value;
  resetField(key);
  state.checked[key] = { value: option.value, label: option.label };
  setFieldHint(key, 'ok', `✓ ${option.label}`);
  toggleOptions(key, false);
  schedulePreview();
  $('#f-comment').focus();
}

function wireConnectorFields() {
  const host = $('#connector-fields');
  const soon = new Map();  // a debounced check per field
  const keyOf = el => { const box = el.closest('[data-cfield]'); return box && box.dataset.cfield; };
  host.addEventListener('input', e => {
    const key = keyOf(e.target);
    if (!key) return;
    resetField(key);
    if (!soon.has(key)) {
      soon.set(key, debounce(() => {
        const parts = fieldParts(key);
        const v = parts && parts.input.value.trim();
        if (v && (!parts.field.pattern || new RegExp(parts.field.pattern).test(v))) checkField(key);
      }, 650));
    }
    soon.get(key)();
    schedulePreview();
  });
  host.addEventListener('focusout', e => {
    const key = keyOf(e.target);
    const parts = key && e.target.tagName === 'INPUT' && fieldParts(key);
    if (!parts) return;
    parts.input.value = parts.field.uppercase ? parts.input.value.trim().toUpperCase() : parts.input.value.trim();
    if (parts.input.value) checkField(key);
  });
  host.addEventListener('keydown', e => {
    const key = keyOf(e.target);
    const parts = key && fieldParts(key);
    if (!parts || e.target.tagName !== 'INPUT') return;
    if (e.key === '?' && parts.menu) { e.preventDefault(); toggleOptions(key, true); }
    if (e.key === 'Escape' && parts.menu && !parts.menu.classList.contains('hidden')) {
      toggleOptions(key, false);
      e.stopPropagation();  // only close the menu, don't also cancel editing
    }
  });
  host.addEventListener('click', e => {
    const key = keyOf(e.target);
    if (!key) return;
    if (e.target.closest('.c-options')) { toggleOptions(key); return; }
    const b = e.target.closest('.menu button[data-idx]');
    if (b) {
      const menu = b.closest('.menu');
      pickOption(key, state.options[menu.dataset.cache][Number(b.dataset.idx)]);
    }
  });
  document.addEventListener('click', e => {
    const key = keyOf(e.target);
    for (const d of connectorFields()) if (d.key !== key) toggleOptions(d.key, false);
  });
}

/* ---------------- time & preview ---------------- */

function prefillStart() {
  const last = state.day && state.day.last_end;
  const btn = $('#use-last');
  btn.hidden = !last;
  if (last) btn.textContent = `after last · ${last}`;
  const input = $('#f-start');
  if (state.startAuto) input.value = last || '';
}

function renderRulesHint() {
  const r = state.status && state.status.rules;
  if (!r) { $('#rules-hint').textContent = ''; return; }
  const bits = [];
  if (r.rounding_hours) bits.push(`rounded to ${Math.round(r.rounding_hours * 60)} min`);
  if (r.min_minutes) bits.push(`min ${r.min_minutes} min`);
  if (r.max_minutes) bits.push(`max ${fmtDur(r.max_minutes)}`);
  $('#rules-hint').textContent = bits.length ? `Durations are ${bits.join(', ')}.` : '';
}

const schedulePreview = debounce(runPreview, 220);

async function runPreview() {
  const start = $('#f-start').value.trim();
  const end = $('#f-end').value.trim();
  const box = $('#preview');
  const seq = ++state.seq.preview;
  if (!start || !end || !connected()) {
    state.preview = null;
    box.className = 'preview';
    box.innerHTML = '<span class="muted">Enter start and end (e.g. <b>1730</b>) or hours (e.g. <b>1.5</b>).</span>';
    if (state.day) renderTimeline();
    return;
  }
  try {
    const r = await api('/api/duration', {
      method: 'POST',
      body: {
        start, end, date: state.date,
        project_id: $('#f-project').value || null,
        links: readLinks(),
        comment: $('#f-comment').value,
      },
    });
    if (seq !== state.seq.preview) return;
    state.preview = r;
    const overlaps = otherTimedEntries().filter(e => toMinutes(e.start) < toMinutes(r.end) && toMinutes(r.start) < toMinutes(e.end));
    box.className = 'preview';
    box.innerHTML = `<span class="p-main">${r.start} → ${r.end} · ${fmtHours(r.hours)} h</span>
      <span class="p-desc">${esc(r.description)}</span>
      ${overlaps.length ? `<span class="p-warn">⚠ Overlaps ${overlaps.map(o => `${o.start}–${o.end}`).join(', ')}</span>` : ''}
      ${overPlanHint(r)}`;
  } catch (e) {
    if (seq !== state.seq.preview) return;
    state.preview = null;
    box.className = 'preview bad';
    box.textContent = e.message;
  }
  if (state.day) renderTimeline();
}

/** A gentle note when the previewed entry books the project above its plan for the shown day. */
function overPlanHint(r) {
  const day = state.day;
  const pid = $('#f-project').value;
  if (!warnOverPlan() || !day || day.date !== state.date || !pid) return '';
  const plan = (day.planned || []).find(p => String(p.project_id) === pid);
  if (!plan) return '';
  const editedId = state.editing && state.editing.entry.id;
  const booked = day.entries.filter(e => String(e.project_id) === pid && e.id !== editedId).reduce((a, e) => a + (e.hours || 0), 0);
  const over = overPlan(plan.hours, booked + r.hours);
  if (!over) return '';
  const when = state.date === todayISO() ? 'today' : `on ${longDate(state.date, { weekday: 'short', day: 'numeric', month: 'short' })}`;
  return `<span class="p-hint">This brings ${esc(plan.project)} to ${fmtHours(booked + r.hours)} h ${esc(when)}, ${fmtHours(over)} h more than the ${fmtHours(plan.hours)} h planned.</span>`;
}

/* ---------------- achievement ---------------- */

/** True once the day's booked hours reach its planned total; days without planning never count. */
function dayPlanMet(day) {
  return !!(day && day.planned_total > 0 && day.total_hours >= day.planned_total - 1e-6);
}

/** A small burst and badge on the day total when an entry completes the day's planned hours. */
function celebrateDayPlan() {
  const anchor = $('.entries-panel .total');
  if (!anchor) return;
  $$('.achv', anchor).forEach(el => el.remove());
  const host = document.createElement('div');
  host.className = 'achv';
  host.innerHTML = '<span class="achv-badge" role="status"><span class="achv-star" aria-hidden="true">★</span>Planned hours booked</span>';
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
    const n = 16;
    for (let i = 0; i < n; i++) {
      const bit = document.createElement('i');
      const angle = (i / n) * 2 * Math.PI + Math.random() * 0.35;
      const dist = 34 + Math.random() * 30;
      bit.style.setProperty('--dx', `${Math.cos(angle) * dist}px`);
      bit.style.setProperty('--dy', `${Math.sin(angle) * dist}px`);
      bit.style.setProperty('--rot', `${Math.round(Math.random() * 360)}deg`);
      bit.style.background = PALETTE[i % PALETTE.length];
      bit.style.animationDelay = `${Math.round(Math.random() * 90)}ms`;
      host.appendChild(bit);
    }
  }
  anchor.appendChild(host);
  anchor.classList.remove('achieved');
  void anchor.offsetWidth;  // restart the pop if it is already running
  anchor.classList.add('achieved');
  clearTimeout(celebrateDayPlan.timer);
  celebrateDayPlan.timer = setTimeout(() => { host.remove(); anchor.classList.remove('achieved'); }, 3200);
}

/* ---------------- save ---------------- */

function formBody() {
  return {
    date: state.date,
    project_id: $('#f-project').value,
    task_id: $('#f-task').value,
    links: readLinks(),
    comment: $('#f-comment').value.trim(),
    start: $('#f-start').value.trim(),
    end: $('#f-end').value.trim(),
  };
}

/** Checks the form before saving; returns false (after telling the user) if something is missing. */
async function formReady(body) {
  if (!body.project_id || !body.task_id) { toast('Pick a project and a task.', 'error'); return false; }
  if (!body.start) { $('#f-start').focus(); toast('When did you start?', 'error'); return false; }
  if (!body.end) { $('#f-end').focus(); toast('When did you finish?', 'error'); return false; }
  if (!(await checkFields())) return false;
  return true;
}

function saveLabel() { return state.editing ? 'Save changes' : 'Save entry'; }

async function saveEntry(ev) {
  if (ev) ev.preventDefault();
  if (state.saving || !connected()) return;
  if (state.editing) { await updateEntry(); return; }
  const body = formBody();
  if (!(await formReady(body))) return;

  // Remember whether the day's plan was already met, to celebrate only the entry that completes it.
  const before = state.day && state.day.date === body.date ? state.day : null;
  state.saving = true;
  const btn = $('#save-btn');
  btn.disabled = true;
  $('span', btn).textContent = 'Saving…';
  try {
    const r = await api('/api/entries', { method: 'POST', body });
    forgetWeek();
    reportChange(`Saved ${r.start}–${r.end}`, r);
    writeLinks({});
    $('#f-comment').value = '';
    $('#f-end').value = '';
    $('#f-start').value = r.end;
    state.startAuto = true;
    state.options = {};
    state.preview = null;
    if (state.filter && state.filter.key !== String(body.project_id)) state.filter = null;
    await loadDay();
    if (before && !dayPlanMet(before) && state.day && state.day.date === body.date && dayPlanMet(state.day)) celebrateDayPlan();
    loadProjects();
    refreshReminder(true);
    const first = $$('#connector-fields .c-field:not([hidden]) input')[0];
    (first || $('#f-comment')).focus();
  } catch (e) {
    toast(e.message, 'error', 7000);
  } finally {
    state.saving = false;
    btn.disabled = false;
    $('span', btn).textContent = saveLabel();
  }
}

/* ---------------- change & delete ---------------- */

function readForm() {
  return {
    chosen: $('#f-project').dataset.chosen || '', project: $('#f-project').value, task: $('#f-task').value,
    links: readLinks(true), comment: $('#f-comment').value, start: $('#f-start').value, end: $('#f-end').value,
    startAuto: state.startAuto, showAllProjects: state.showAllProjects,
  };
}

/** Fills the form; the project list is re-rendered so a hidden project can be shown. */
function writeForm(f) {
  state.showAllProjects = f.showAllProjects;
  $('#f-project').dataset.chosen = f.project;
  if (state.projects) renderProjects();
  if ($$('#f-task option').some(o => o.value === String(f.task))) $('#f-task').value = String(f.task);
  $('#f-project').dataset.chosen = f.chosen;
  writeLinks(f.links);
  $('#f-comment').value = f.comment;
  $('#f-start').value = f.start;
  $('#f-end').value = f.end;
  state.startAuto = f.startAuto;
}

function renderFormMode() {
  const ed = state.editing;
  $('#entry-form').classList.toggle('editing', !!ed);
  $('#form-title').textContent = ed ? 'Change entry' : 'New entry';
  const day = longDate(state.date, { weekday: 'short', day: 'numeric', month: 'short' });
  $('#form-date').textContent = ed && ed.entry.start ? `${ed.entry.start}–${ed.entry.end} · ${day}` : `for ${day}`;
  $('#edit-actions').hidden = !ed;
  $('span', $('#save-btn')).textContent = saveLabel();
  disarmDelete();
}

function startEdit(id) {
  const e = state.day && state.day.entries.find(x => String(x.id) === String(id));
  if (!e || state.saving) return;
  if (e.locked) { toast(`This entry can't be changed: ${e.locked}`, 'warn'); return; }
  if (!state.projects) { toast('Projects are still loading. Try again in a moment.', 'warn'); return; }
  const project = state.projects.projects.find(p => p.id === e.project_id);
  if (!project) {
    toast(`${e.project} is no longer open for booking in Moco, so this entry can't be changed here. Change it in Moco.`, 'error', 7000);
    return;
  }
  const draft = state.editing ? state.editing.draft : readForm();
  state.editing = { entry: e, draft };
  writeForm({
    chosen: String(project.id), project: String(project.id), task: String(e.task_id ?? ''),
    links: entryLinks(e), comment: e.comment,
    start: e.start || '', end: e.end || (e.hours ? String(e.hours) : ''),
    startAuto: false, showAllProjects: state.showAllProjects || !!project.hidden,
  });
  if (e.task_id != null && $('#f-task').value !== String(e.task_id)) {
    toast(`The task "${e.task}" isn't available for booking anymore. Pick another task.`, 'warn', 7000);
  }
  checkFilledFields();
  renderFormMode();
  renderDay();
  schedulePreview();
  $('#f-comment').focus();
}

/** Leaves edit mode and brings back what was in the new-entry form before. */
function endEdit() {
  const ed = state.editing;
  if (!ed) return;
  state.editing = null;
  writeForm(ed.draft);
  if (state.startAuto) prefillStart();
  checkFilledFields();
  state.preview = null;
  renderFormMode();
  if (state.day && state.day.date === state.date) renderDay();
  schedulePreview();
}

function disarmDelete() {
  const btn = $('#delete-btn');
  clearTimeout(disarmDelete.timer);
  btn.classList.remove('confirm');
  btn.textContent = 'Delete entry';
}

/** Shows what the connector fields hold, e.g. the summary of the entry's JIRA ticket. */
function checkFilledFields() {
  for (const { field, key } of connectorFields()) {
    const parts = fieldParts(key);
    if (field.checkable && parts && !parts.box.hidden && parts.input.value.trim()) checkField(key);
  }
}

/** Results of a save, change or delete: a toast with what was done, and any connector (e.g. JIRA) warning. */
function reportChange(done, r) {
  if (r.warning) toast(`${done} in Moco, but: ${r.warning}`, 'warn', 9000);
  else toast([`${done} in Moco`, ...(r.notes || [])].join(' · '));
}

async function afterChange(dayISO, before) {
  forgetWeek();
  endEdit();
  state.options = {};
  await loadDay();
  if (before && !dayPlanMet(before) && state.day && state.day.date === dayISO && dayPlanMet(state.day)) celebrateDayPlan();
  loadProjects();
  refreshReminder(true);
}

async function updateEntry() {
  const ed = state.editing;
  const body = { ...formBody(), id: ed.entry.id };
  if (!(await formReady(body))) return;
  const before = state.day && state.day.date === body.date ? state.day : null;
  state.saving = true;
  const btn = $('#save-btn');
  btn.disabled = true;
  $('span', btn).textContent = 'Saving…';
  try {
    const r = await api('/api/entries/update', { method: 'POST', body });
    reportChange(`Updated ${r.start}–${r.end}`, r);
    if (state.filter && state.filter.key !== String(body.project_id)) state.filter = null;
    await afterChange(body.date, before);
  } catch (e) {
    toast(e.message, 'error', 7000);
  } finally {
    state.saving = false;
    btn.disabled = false;
    $('span', btn).textContent = saveLabel();
  }
}

async function deleteEntry() {
  const ed = state.editing;
  if (!ed || state.saving || !connected()) return;
  const btn = $('#delete-btn');
  if (!btn.classList.contains('confirm')) {
    // Deleting can't be undone: ask for a second click.
    btn.classList.add('confirm');
    const undo = (ed.entry.links || []).map(l => l.undo);
    btn.textContent = undo.length ? `Delete, with ${undo.join(' and ')}?` : 'Click again to delete';
    clearTimeout(disarmDelete.timer);
    disarmDelete.timer = setTimeout(disarmDelete, 4000);
    return;
  }
  disarmDelete();
  state.saving = true;
  btn.disabled = true;
  $('#save-btn').disabled = true;
  try {
    const r = await api('/api/entries/delete', { method: 'POST', body: { id: ed.entry.id } });
    const e = ed.entry;
    reportChange(`Deleted ${e.start ? `${e.start}–${e.end}` : 'the entry'}`, r);
    await afterChange(state.date, null);
  } catch (e) {
    toast(e.message, 'error', 7000);
  } finally {
    state.saving = false;
    btn.disabled = false;
    $('#save-btn').disabled = false;
  }
}

/* ---------------- week view ---------------- */

async function loadWeek() {
  const seq = ++state.seq.week;
  // Already have this week? Show it right away and refresh it quietly, like the day view does.
  const shown = !!state.week && state.week.from <= state.date && state.date <= state.week.to;
  if (shown) renderWeek();
  else $('#week-grid').innerHTML = '<div class="skeleton" style="height:220px"></div>';
  try {
    const data = await api(`/api/week?date=${state.date}`);
    if (seq !== state.seq.week) return;
    state.week = data;
    renderWeek();
  } catch (e) {
    if (seq !== state.seq.week) return;
    if (shown) toast(`Could not refresh the week: ${e.message}`, 'warn', 7000);
    else $('#week-grid').innerHTML = `<div class="empty"><strong>Could not load the week</strong>${esc(e.message)}</div>`;
  }
}

/** Drop the stored week after an entry changed, so the week view never shows outdated hours. */
function forgetWeek() {
  state.week = null;
  state.seq.week++;  // a week load still in flight may predate the change: ignore its result
}

/** Tooltip for one project on one day: header line, then its entries (the day view has the full details). */
function weekCellTip(p, d, hours, entries, planned = 0) {
  const head = `${p.project}${p.customer ? ` · ${p.customer}` : ''} · ${longDate(d.date, { weekday: 'short', day: 'numeric', month: 'short' })} · ${fmtHours(hours)} h${planned ? ` of ${fmtHours(planned)} h planned` : ''}`;
  const MAX = 8;
  const lines = entries.slice(0, MAX).map(e => {
    const when = e.start ? `${e.start}–${e.end}` : `${fmtHours(e.hours)} h`;
    const labels = (e.links || []).map(l => `${l.label} `).join('');
    return `${when}  ${labels}${trunc(e.comment, 60)}`;
  });
  if (entries.length > MAX) lines.push(`… and ${entries.length - MAX} more`);
  return [head, ...lines].join('\n');
}

/** Tooltip for a day's Booked cell: total, first start to last end, entry count. */
function weekDayTip(d) {
  const plan = d.planned_hours ? `\nPlanned ${fmtHours(d.planned_hours)} h` : '';
  if (!d.entries.length) return `Nothing booked${plan}`;
  const timed = d.entries.filter(e => e.start && e.end);
  const span = timed.length
    ? ` · ${fromMinutes(Math.min(...timed.map(e => toMinutes(e.start))))}–${fromMinutes(Math.max(...timed.map(e => toMinutes(e.end))))}`
    : '';
  return `Booked ${fmtHours(d.total_hours)} h${span} · ${d.entries.length} ${d.entries.length === 1 ? 'entry' : 'entries'}${plan}`;
}

function renderWeek() {
  const w = state.week;
  const f = fromISO(w.from), t = fromISO(w.to);
  $('#week-title').textContent = `${f.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })} – ${t.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })}`;
  const thisMonday = addDays(todayISO(), -((new Date().getDay() + 6) % 7));
  const weeksAgo = Math.round((fromISO(thisMonday) - f) / (7 * 86400000));
  $('#week-sub').textContent = weeksAgo === 0 ? 'This week' : weeksAgo === 1 ? 'Last week' : weeksAgo > 0 ? `${weeksAgo} weeks ago` : `In ${-weeksAgo} weeks`;
  $('#week-total').textContent = fmtHours(w.total_hours);
  const of = $('#week-total-of');
  of.textContent = w.planned_total ? `of ${fmtHours(w.planned_total)} planned` : '';
  of.title = w.planning_error ? `Moco planning could not be loaded: ${w.planning_error}` : '';

  const today = todayISO();
  const maxH = Math.max(8, ...w.days.map(d => d.total_hours));
  const totals = withPlanned(projectTotals(w.days.map(d => d.entries)), w.planned, w.days.length);
  const dayCls = (d, i) => `${d.date === today ? ' today' : ''}${i >= 5 ? ' weekend' : ''}`;
  const dash = '<span class="muted">–</span>';

  const headDays = w.days.map((d, i) => `<th scope="col" class="num day-col${dayCls(d, i)}">
    <button type="button" class="wk-day" data-day="${d.date}" title="Open ${esc(longDate(d.date))}">
      <span class="wk-name">${esc(fromISO(d.date).toLocaleDateString(undefined, { weekday: 'short' }))}</span>
      <span class="wk-date">${esc(fromISO(d.date).toLocaleDateString(undefined, { day: 'numeric', month: 'short' }))}</span>
    </button></th>`).join('');

  const booked = w.days.map((d, i) => {
    const missing = d.date < today && i < 5 && !d.total_hours;
    const bar = projectTotals([d.entries]).map(p =>
      `<span style="--c:${p.color};flex-grow:${p.hours}" title="${esc(`${p.project} · ${fmtHours(p.hours)} h`)}"></span>`).join('');
    return `<td class="num${dayCls(d, i)}${missing ? ' missing' : ''}" data-day="${d.date}" title="${esc(weekDayTip(d))}">
      ${d.total_hours ? fmtHours(d.total_hours) : '–'}
      <div class="wbar"><div style="width:${(d.total_hours / maxH) * 100}%">${bar}</div></div></td>`;
  }).join('');

  const rows = totals.length ? totals.map(p => `<tr style="--c:${p.color}">
    <th scope="row"><span class="pt-dot"></span><span class="pt-name"><span class="pt-project">${esc(p.project)}</span>${p.customer ? `<span class="pt-customer">${esc(p.customer)}</span>` : ''}</span></th>
    ${p.perDay.map((h, i) => {
      const d = w.days[i];
      return h
        ? `<td class="num has${dayCls(d, i)}" data-day="${d.date}" data-project="${esc(p.key)}" title="${esc(`${weekCellTip(p, d, h, p.perDayEntries[i], p.plannedPerDay[i])}\n\nClick to open this day for this project only`)}">${fmtHours(h)}</td>`
        : p.plannedPerDay[i]
          ? `<td class="num${dayCls(d, i)}" title="${esc(`Planned ${fmtHours(p.plannedPerDay[i])} h · nothing booked`)}">${dash}</td>`
          : `<td class="num${dayCls(d, i)}">${dash}</td>`;
    }).join('')}
    <td class="num total-col" title="${esc(planTip(p.hours, p.planned))}">${bookedVsPlanned(p.hours, p.planned)}</td></tr>`).join('')
    : '<tr><td colspan="9" class="muted wk-empty">Nothing booked or planned this week</td></tr>';

  $('#week-grid').innerHTML = `<div class="table-scroll"><table class="ptable wtable">
    <colgroup><col class="c-proj"><col class="c-day" span="7"><col class="c-total"></colgroup>
    <thead>
      <tr><th scope="col">Project</th>${headDays}<th scope="col" class="num total-col"><span class="wk-name">Week</span><span class="wk-date">booked / plan</span></th></tr>
      <tr class="wk-booked"><th scope="row">Booked</th>${booked}<td class="num total-col" title="${esc(planTip(w.total_hours, w.planned_total))}">${bookedVsPlanned(w.total_hours, w.planned_total)}</td></tr>
    </thead>
    <tbody>${rows}</tbody>
  </table></div>`;
}

/* ---------------- settings ---------------- */

// Each connector declares its settings form (see connectors/base.py: SettingsForm); this renders it.
// A repeatable form (e.g. JIRA) holds several named items, e.g. one per instance.

const SECRET_SAVED = '•••••••• saved — leave blank to keep';

function settingInput(f, value, idPrefix) {
  const id = `${idPrefix}-${f.name}`;
  const type = { secret: 'password', email: 'email', url: 'url' }[f.kind] || 'text';
  const secret = f.kind === 'secret';
  const placeholder = secret && value && value[`${f.name}_set`] ? SECRET_SAVED : (f.placeholder || (secret ? f.label : ''));
  return `<div class="field">
      <label for="${id}">${esc(f.label)}${f.required ? '' : ' <span class="optional">optional</span>'}</label>
      <input id="${id}" data-k="${esc(f.name)}" type="${type}" spellcheck="false" autocomplete="off"
        placeholder="${esc(placeholder)}" value="${secret ? '' : esc((value || {})[f.name] || '')}">
      ${f.hint ? `<div class="hint">${esc(f.hint)}</div>` : ''}
    </div>`;
}

function settingItem(c, item = {}) {
  const form = c.form;
  settingItem.n = (settingItem.n || 0) + 1;
  const uid = `s-${c.id}-${settingItem.n}`;
  const name = form.repeatable ? `<div class="field">
      <label for="${uid}-name">Name</label>
      <input id="${uid}-name" data-k="name" spellcheck="false" placeholder="${esc(form.name_placeholder)}" value="${esc(item.name || '')}">
    </div>` : '';
  const drop = form.repeatable ? `<div class="field align-end">
      <button type="button" class="btn ghost danger" data-drop-item>Remove ${esc(form.item_label)}</button></div>` : '';
  return `<div class="c-setting-item"><div class="grid-2">${name}${form.fields.map(f => settingInput(f, item, uid)).join('')}${drop}</div></div>`;
}

function connectorPanel(c, value) {
  const items = c.form.repeatable
    ? (value && value.length ? value : [{}]).map(i => settingItem(c, i)).join('')
    : settingItem(c, value || {});
  return `<div class="panel" data-connector="${esc(c.id)}">
      <div class="panel-row">
        <div>
          <h2>${esc(c.name)}</h2>
          ${c.form.description ? `<p class="muted small">${esc(c.form.description)}</p>` : ''}
        </div>
        <div class="panel-actions">
          ${c.form.repeatable ? `<button type="button" class="btn ghost" data-add-item>Add ${esc(c.form.item_label)}</button>` : ''}
          <button type="button" class="btn ghost danger" data-remove-connector title="Removes ${esc(c.name)} and its saved settings, tokens included, when you save">Remove</button>
        </div>
      </div>
      <div class="c-setting-items">${items}</div>
    </div>`;
}

/** Ids of the connectors that have a panel, i.e. are (or will be, once saved) in use. */
function shownConnectors() {
  return $$('#connector-panels [data-connector]').map(p => p.dataset.connector);
}

/** "Add connector": offers the connectors that aren't in use; says which ones will be removed on save. */
function renderConnectorAdd() {
  const list = state.connectorSettings || [];
  const shown = shownConnectors();
  const available = list.filter(c => !shown.includes(c.id));
  const removing = list.filter(c => c.configured && !shown.includes(c.id));
  const host = $('#connector-add');
  host.hidden = !available.length;
  host.innerHTML = available.length ? `<div class="panel-row">
      <div>
        <h2>Add a connector</h2>
        <p class="muted small">Book entries in another system as well. Only the connectors you add here are used.</p>
        ${removing.length ? `<p class="hint bad">${esc(removing.map(c => c.name).join(', '))} will be removed, with its saved settings, when you save.</p>` : ''}
      </div>
      <div class="panel-actions">
        <select id="connector-add-pick" aria-label="Connector to add">${available.map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('')}</select>
        <button type="button" class="btn ghost" data-add-connector>Add</button>
      </div>
    </div>` : '';
}

function renderConnectorSettings(list) {
  state.connectorSettings = list;
  $('#connector-panels').innerHTML = list.filter(c => c.configured).map(c => connectorPanel(c, c.value)).join('');
  renderConnectorAdd();
}

/** What the connector panels hold: { connectorId: [items] (repeatable) or {values} }. Removed ones are left out. */
function readConnectorSettings() {
  const out = {};
  for (const c of state.connectorSettings || []) {
    const panel = $$('#connector-panels [data-connector]').find(p => p.dataset.connector === c.id);
    if (!panel) continue;
    const items = $$('.c-setting-item', panel).map(node => {
      const o = {};
      for (const input of $$('[data-k]', node)) o[input.dataset.k] = input.value.trim();
      return o;
    });
    out[c.id] = c.form.repeatable ? items : (items[0] || {});
  }
  return out;
}

function wireConnectorSettings() {
  $('#connector-settings').addEventListener('click', e => {
    if (e.target.closest('[data-add-connector]')) {
      const c = state.connectorSettings.find(x => x.id === $('#connector-add-pick').value);
      if (!c) return;
      // A connector added back before saving gets its saved settings again.
      $('#connector-panels').insertAdjacentHTML('beforeend', connectorPanel(c, c.configured ? c.value : null));
      renderConnectorAdd();
      const panel = $$('#connector-panels [data-connector]').find(p => p.dataset.connector === c.id);
      $('input', panel).focus();
      return;
    }
    const panel = e.target.closest('[data-connector]');
    if (!panel) return;
    if (e.target.closest('[data-remove-connector]')) {
      panel.remove();
      renderConnectorAdd();
      return;
    }
    const drop = e.target.closest('[data-drop-item]');
    if (drop) { drop.closest('.c-setting-item').remove(); return; }
    if (e.target.closest('[data-add-item]')) {
      const c = state.connectorSettings.find(x => x.id === panel.dataset.connector);
      $('.c-setting-items', panel).insertAdjacentHTML('beforeend', settingItem(c));
      $('.c-setting-items .c-setting-item:last-child input', panel).focus();
    }
  });
}

async function loadSettings() {
  $('#settings-status').textContent = '';
  try {
    const [s, r] = await Promise.all([api('/api/settings'), api('/api/reminder')]);
    $('#s-moco-subdomain').value = s.moco_subdomain;
    $('#s-moco-key').value = '';
    $('#s-moco-key').placeholder = s.moco_api_key_set ? '•••••••• saved — leave blank to keep' : 'Your Moco API key';
    renderConnectorSettings(s.connectors || []);
    $('#s-default-task').value = s.default_task_name;
    $('#s-task-filter').value = s.task_filter_regex;
    $('#s-hide-unplanned').checked = !!s.hide_unplanned_projects;
    $('#s-warn-over-plan').checked = !!s.warn_over_plan;
    $('#s-min').value = s.min_duration_minutes;
    $('#s-max').value = s.max_duration_minutes;
    $('#s-rounding').value = s.duration_rounding_increment;
    $('#s-rules').value = s.project_duration_rules && s.project_duration_rules !== '{}' ? s.project_duration_rules : '';
    state.reminder = r;
    $('#r-enabled').checked = !!r.enabled;
    $('#r-threshold').value = r.threshold_minutes;
  } catch (e) {
    $('#settings-status').textContent = e.message;
  }
}

async function saveSettings(ev) {
  ev.preventDefault();
  const body = {
    moco_subdomain: $('#s-moco-subdomain').value.trim(),
    moco_api_key: $('#s-moco-key').value.trim(),
    connectors: readConnectorSettings(),
    default_task_name: $('#s-default-task').value.trim(),
    task_filter_regex: $('#s-task-filter').value.trim(),
    hide_unplanned_projects: $('#s-hide-unplanned').checked,
    warn_over_plan: $('#s-warn-over-plan').checked,
    min_duration_minutes: $('#s-min').value.trim(),
    max_duration_minutes: $('#s-max').value.trim(),
    duration_rounding_increment: $('#s-rounding').value.trim(),
    project_duration_rules: $('#s-rules').value.trim(),
  };
  const btn = $('#settings-save');
  btn.disabled = true;
  $('#settings-status').textContent = 'Saving and reconnecting…';
  state.status = { ...(state.status || {}), connecting: true };
  renderConn();
  try {
    const st = await api('/api/settings', { method: 'POST', body });
    state.status = st;
    state.projects = null;
    state.options = {};
    forgetWeek();  // the settings may point at another Moco account
    renderConn();
    if (st.connected) {
      $('#settings-status').textContent = '';
      toast('Settings saved. Connected.');
      hideBanner();
      loadSettings();
      loadProjects();
      refreshReminder(true);
      if (!state.started) pollStatus();
    } else {
      $('#settings-status').textContent = `Saved, but: ${st.error}`;
    }
  } catch (e) {
    $('#settings-status').textContent = e.message;
    pollStatus();
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- reminder ---------------- */

async function refreshReminder(check = false) {
  try {
    state.reminder = await api(check ? '/api/reminder/check' : '/api/reminder', { method: check ? 'POST' : 'GET' });
    renderReminder();
  } catch (_) { /* not critical */ }
}

function renderReminder() {
  const pill = $('#reminder-pill');
  const r = state.reminder;
  pill.classList.remove('overdue');
  if (!r || !connected() || ['offline', 'error', 'unknown'].includes(r.state)) { pill.classList.add('hidden'); return; }
  pill.classList.remove('hidden');
  if (r.state === 'no_entries') { pill.textContent = 'Nothing logged today'; return; }
  if (!r.last_end) { pill.classList.add('hidden'); return; }
  const since = toMinutes(nowHHMM()) - toMinutes(r.last_end);
  if (since <= 0) { pill.textContent = `Logged until ${r.last_end}`; return; }
  pill.textContent = `Last entry ended ${since < 90 ? `${since} min` : fmtDur(since)} ago`;
  if (since > r.threshold_minutes) pill.classList.add('overdue');
}

async function updateReminder(values) {
  try {
    state.reminder = await api('/api/reminder', { method: 'POST', body: values });
    renderReminder();
  } catch (e) { toast(e.message, 'error'); }
}

/* ---------------- wiring ---------------- */

function bind() {
  for (const b of $$('.seg')) b.addEventListener('click', () => switchView(b.dataset.view));
  $('#prev').addEventListener('click', () => step(-1));
  $('#next').addEventListener('click', () => step(1));
  $('#today').addEventListener('click', () => setDate(todayISO()));
  $('#date').addEventListener('change', e => setDate(e.target.value));
  $('#conn-pill').addEventListener('click', reconnect);

  $('#f-project').addEventListener('change', e => {
    if (e.target.value === SHOW_ALL || e.target.value === ONLY_PLANNED) {
      state.showAllProjects = e.target.value === SHOW_ALL;
      renderProjects();  // keeps the previous choice when it is still listed
      e.target.focus();
      return;
    }
    e.target.dataset.chosen = e.target.value;
    renderTasks(true);
    schedulePreview();
  });
  $('#f-start').addEventListener('input', () => { state.startAuto = false; schedulePreview(); });
  $('#f-end').addEventListener('input', schedulePreview);
  $('#f-comment').addEventListener('input', schedulePreview);
  $('#use-last').addEventListener('click', () => {
    if (state.day && state.day.last_end) { $('#f-start').value = state.day.last_end; state.startAuto = true; schedulePreview(); $('#f-end').focus(); }
  });
  $('#use-now').addEventListener('click', () => { $('#f-end').value = nowHHMM(); schedulePreview(); });

  wireConnectorFields();

  $('#view-day').addEventListener('click', e => {
    if (e.target.closest('[data-clear-filter]')) { setFilter(null); return; }
    const row = e.target.closest('#day-projects [data-project]');
    if (row) {
      const key = row.dataset.project;
      const p = dayProjectRows().find(x => x.key === key);
      setFilter(state.filter && state.filter.key === key ? null
        : p ? { key: p.key, project: p.project, customer: p.customer, color: p.color } : null);
    }
  });
  $('#entries').addEventListener('click', e => {
    const row = e.target.closest('li.entry.can-edit');
    if (row) {
      const ed = state.editing;
      if (ed && String(ed.entry.id) === row.dataset.id) endEdit();  // a second click stops editing
      else startEdit(row.dataset.id);
      return;
    }
    const b = e.target.closest('[data-fill]');
    if (!b) return;
    if (state.editing) endEdit();
    const [s, en] = b.dataset.fill.split('-');
    $('#f-start').value = s;
    $('#f-end').value = en;
    state.startAuto = false;
    schedulePreview();
    $('#f-comment').focus();
  });
  $('#week-grid').addEventListener('click', e => {
    const b = e.target.closest('[data-day]');
    if (!b) return;
    // A project cell opens the day filtered to that project; a day header or Booked cell shows all projects.
    let filter = null;
    if (b.dataset.project) {
      const entry = state.week.days.flatMap(d => d.entries).find(x => projectKey(x) === b.dataset.project);
      if (entry) filter = filterFromEntry(entry);
    }
    state.filter = filter;
    setDate(b.dataset.day);
    switchView('day');
  });

  $('#entry-form').addEventListener('submit', saveEntry);
  $('#cancel-edit').addEventListener('click', endEdit);
  $('#delete-btn').addEventListener('click', deleteEntry);
  $('#settings-form').addEventListener('submit', saveSettings);
  wireConnectorSettings();
  $('#r-enabled').addEventListener('change', e => updateReminder({ enabled: e.target.checked }));
  $('#r-threshold').addEventListener('change', e => updateReminder({ threshold_minutes: e.target.value }));
  $('#r-test').addEventListener('click', async () => {
    try { await api('/api/reminder/test', { method: 'POST' }); toast('Test notification sent.'); }
    catch (e) { toast(e.message, 'error'); }
  });

  document.addEventListener('keydown', e => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && state.view === 'day') { e.preventDefault(); saveEntry(); return; }
    if (e.key === 'Escape' && state.view === 'day' && state.editing && !state.saving) { e.preventDefault(); endEdit(); return; }
    if (isTyping(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
    if (state.view === 'settings') return;
    if (e.key === 'Escape' && anyOptionMenuOpen()) { closeOptionMenus(); return; }
    if (e.key === 'Escape' && state.view === 'day' && state.filter) { setFilter(null); return; }
    if (e.key === 'ArrowLeft') step(-1);
    else if (e.key === 'ArrowRight') step(1);
    else if (e.key === 't' || e.key === 'T') setDate(todayISO());
    else if (e.key === 'n' || e.key === 'N') { e.preventDefault(); switchView('day'); $('#f-project').focus(); }
  });

  // Keep "today" correct and the now-marker moving when the app stays open.
  setInterval(() => { if (state.view === 'day' && state.day) renderTimeline(); }, 60000);
}

bind();
setDate(state.date);
$('#preview').innerHTML = '<span class="muted">Enter start and end (e.g. <b>1730</b>) or hours (e.g. <b>1.5</b>).</span>';
pollStatus();
// Never trap the user behind the launch screen: after a while, show the app (its banner says what's still going on).
setTimeout(hideSplash, 15000);
