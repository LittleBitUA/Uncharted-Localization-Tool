'use strict';
/* Спільні частини інтерфейсу: стан, міст, журнал, операції, таблиці, модальні вікна. */
const api = window.studio;
const ACTIONS = {};
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmtInt = n => Number(n || 0).toLocaleString('uk-UA');
function fmtBytes(n) {
  n = Number(n || 0);
  if (n < 1024) return n + t(' Б');
  const u = [t('КБ'), t('МБ'), t('ГБ')]; let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
  return (n >= 100 ? n.toFixed(0) : n.toFixed(1)).replace('.', ',') + ' ' + u[i];
}
const base = p => String(p || '').split(/[\\/]/).filter(Boolean).pop() || '';
const join = (a, ...b) => [String(a || '').replace(/[\\/]+$/, ''), ...b].join(/\\/.test(a) && !/\//.test(a) ? '\\' : '/');

const GAMES = [
  { id: 1, mark: 'I', short: 'Drake’s Fortune', full: 'Uncharted: Drake’s Fortune', plat: 'PS4 · Nathan Drake Collection', dir: 'u1', atlas: '256×128', font: 'game3', coords: '7°41′ S · 112°35′ E' },
  { id: 2, mark: 'II', short: 'Among Thieves', full: 'Uncharted 2: Among Thieves', plat: 'PS4 · Nathan Drake Collection', dir: 'u2', atlas: '256×128', font: 'main', coords: '27°42′ N · 85°19′ E' },
  { id: 3, mark: 'III', short: 'Drake’s Deception', full: 'Uncharted 3: Drake’s Deception', plat: 'PS4 · Nathan Drake Collection', dir: 'u3', atlas: '256×256', font: 'main', coords: '20°30′ N · 51°00′ E' },
  { id: 'ga', mark: 'GA', short: 'Golden Abyss', full: 'Uncharted: Golden Abyss', plat: 'PS Vita · Project Nativ', dir: 'golden_abyss', atlas: t('авто'), font: '', coords: '8°58′ N · 79°32′ W' },
];

const S = {
  meta: {}, info: null, defaults: null, ui: {}, busy: null, lastOutput: '', ready: false,
  text: { files: [], exists: false, built: {}, installed: {}, core: null },
  font: { fonts: [], preview: null, report: null },
  arc: { rows: [], view: [], sel: -1, archive: '', total: 0, textures: 0, found: null, resolved: null },
  pak: { rows: [], view: [], sel: -1, snap: '', preview: null },
  tex: { rows: [], view: [], loaded: new Set(), states: {}, modified: 0, sources: [], dictNear: '', error: '', restored: false, preview: null, probe: null },
  ga: { values: null, candidates: [], library: '', release: false, stats: null, error: '' },
};
const ui = (k, d) => (S.ui[k] === undefined ? d : S.ui[k]);
let persistTimer = 0;
function setUi(k, v) {
  S.ui[k] = v;
  clearTimeout(persistTimer);
  persistTimer = setTimeout(() => api.settings.set({ ui: S.ui }), 250);
}
const game = () => GAMES.find(g => g.id === ui('game', 3)) || GAMES[2];
const isGA = () => game().id === 'ga';
const outputDir = () => ui('output', '') || (S.defaults && S.defaults.output) || '';
const gameDir = () => ui('gameDir', '') || (S.defaults && S.defaults.gameDir) || '';
const MOD = () => (S.meta.platform === 'darwin' ? '⌘' : 'Ctrl+');

// ------------------------------------------------------------------ bridge
async function call(method, params) {
  const r = await api.call(method, params || {});
  if (!r || !r.ok) {
    const e = new Error((r && r.error) || t('Невідома помилка'));
    e.trace = r && r.trace;
    throw e;
  }
  return r.result;
}
async function safeCall(method, params, label) {
  try { return await call(method, params); }
  catch (e) { fail(label || method, e); return null; }
}

// ----------------------------------------------------------------- journal
const LOG_MAX = 3000;
let logLines = [];
function levelOf(text) {
  if (/помилк|error|traceback|exception|не вдалося|fail\b/i.test(text)) return 'err';
  if (/⚠|увага|warning|попередж|пропущено|бракує/i.test(text)) return 'warn';
  if (/готово|pass\b|✓|успішно|встановлено|збережено/i.test(text)) return 'ok';
  return 'info';
}
const LV_LABEL = { info: 'INFO', ok: 'OK', warn: 'WARN', err: 'ERR' };
function log(level, text) {
  const now = new Date();
  const tm = now.toTimeString().slice(0, 8);
  String(text).split('\n').forEach((line, i) => {
    if (!line.trim() && i) return;
    const entry = { tm, level: level || levelOf(line), text: line };
    logLines.push(entry);
    const ol = $('#log');
    if (ol) {
      const li = document.createElement('li');
      li.innerHTML = `<span class="tm">${tm}</span><span class="lv ${entry.level}">${LV_LABEL[entry.level]}</span><span class="msg">${esc(line)}</span>`;
      const stick = ol.scrollTop + ol.clientHeight >= ol.scrollHeight - 30;
      ol.appendChild(li);
      while (ol.children.length > LOG_MAX) ol.firstChild.remove();
      if (stick) ol.scrollTop = ol.scrollHeight;
    }
  });
  if (logLines.length > LOG_MAX) logLines = logLines.slice(-LOG_MAX);
}
function fail(label, e) {
  const msg = (e && e.message) || String(e);
  log('err', `${label}: ${msg}`);
  const tr = e && e.trace ? e.trace.trim().split('\n') : [];
  if (tr.length && !/^(ValueError|FileNotFoundError|FileExistsError|RuntimeError|PermissionError):/.test(tr[tr.length - 1])) log('err', tr.slice(-6).join('\n'));
  toast(label, msg, 'err');
}

// ------------------------------------------------------------------ toasts
function toast(title, detail, kind = '') {
  const box = $('#toasts');
  const el = document.createElement('div');
  el.className = 'card tight toast ' + kind;
  el.innerHTML = `<div class="t">${esc(title)}</div>${detail ? `<div class="d">${esc(detail)}</div>` : ''}`;
  el.addEventListener('click', () => el.remove());
  box.appendChild(el);
  setTimeout(() => el.remove(), kind === 'err' ? 9000 : 5200);
  while (box.children.length > 4) box.firstChild.remove();
}

// ------------------------------------------------------------------ modals
function overlay(html, { onKey, cls = 'modal' } = {}) {
  const root = $('#overlay-root');
  const ov = document.createElement('div');
  ov.className = 'overlay';
  ov.innerHTML = `<div class="card strong ${cls}" role="dialog" aria-modal="true">${html}</div>`;
  root.appendChild(ov);
  const close = () => { ov.remove(); document.removeEventListener('keydown', key, true); };
  const key = e => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); ov.dispatchEvent(new CustomEvent('cancel')); }
    else if (onKey) onKey(e);
  };
  document.addEventListener('keydown', key, true);
  ov.addEventListener('mousedown', e => { if (e.target === ov) ov.dispatchEvent(new CustomEvent('cancel')); });
  return { el: ov, box: ov.firstChild, close };
}
function confirmBox(title, text, { ok = t('Продовжити'), cancel = t('Скасувати'), danger = false } = {}) {
  return new Promise(resolve => {
    const m = overlay(`<h2>${esc(title)}</h2><p class="body-text">${esc(text)}</p>
      <div class="buttons"><button class="btn ghost" data-r="0">${esc(cancel)}</button>
      <button class="btn ${danger ? 'danger' : 'primary'}" data-r="1">${esc(ok)}</button></div>`, {
      onKey: e => { if (e.key === 'Enter') { e.preventDefault(); done(true); } },
    });
    const done = v => { m.close(); resolve(v); };
    m.el.addEventListener('cancel', () => done(false));
    m.box.addEventListener('click', e => { const b = e.target.closest('[data-r]'); if (b) done(b.dataset.r === '1'); });
    setTimeout(() => m.box.querySelector('[data-r="1"]').focus(), 10);
  });
}
function alertBox(title, text, { output, kind } = {}) {
  return new Promise(resolve => {
    const m = overlay(`<div class="eyebrow" style="color:${kind === 'err' ? 'var(--red)' : kind === 'ok' ? 'var(--jade)' : 'var(--brass)'}">${kind === 'err' ? t('ПОМИЛКА') : kind === 'ok' ? t('ГОТОВО') : t('ПОВІДОМЛЕННЯ')}</div>
      <h2>${esc(title)}</h2><p class="body-text mono" style="font-size:12.5px">${esc(text)}</p>
      <div class="buttons">${output ? t('<button class="btn ghost" data-r="open">Відкрити папку</button>') : ''}
      <button class="btn ghost" data-r="copy">${t('Копіювати')}</button><button class="btn primary" data-r="ok">${t('Гаразд')}</button></div>`, {
      onKey: e => { if (e.key === 'Enter') { e.preventDefault(); done(); } },
    });
    const done = () => { m.close(); resolve(); };
    m.el.addEventListener('cancel', done);
    m.box.addEventListener('click', e => {
      const b = e.target.closest('[data-r]'); if (!b) return;
      if (b.dataset.r === 'open') api.openPath(output);
      else if (b.dataset.r === 'copy') { api.copy(text); toast(t('Скопійовано'), ''); }
      else done();
    });
    setTimeout(() => m.box.querySelector('[data-r="ok"]').focus(), 10);
  });
}
function chooseBox(title, text, options) {
  return new Promise(resolve => {
    const m = overlay(`<h2>${esc(title)}</h2><p class="body-text">${esc(text)}</p>
      <ul class="file-list">${options.map((o, i) => `<li><button class="file-item" style="width:100%;text-align:left" data-i="${i}"><span class="n" style="overflow-wrap:anywhere">${esc(o)}</span></button></li>`).join('')}</ul>
      <div class="buttons"><button class="btn ghost" data-i="-1">${t('Скасувати')}</button></div>`);
    const done = v => { m.close(); resolve(v); };
    m.el.addEventListener('cancel', () => done(null));
    m.box.addEventListener('click', e => { const b = e.target.closest('[data-i]'); if (b) done(+b.dataset.i < 0 ? null : options[+b.dataset.i]); });
  });
}

// -------------------------------------------------------------------- jobs
const jobWaiters = new Map();
const earlyJobs = new Map();
async function runJob(kind, params, label) {
  if (S.busy) { toast(t('Операція вже триває'), S.busy.label, 'err'); return null; }
  log('info', '▸ ' + label + '…');
  S.busy = { id: null, kind, label, done: 0, total: 0, name: '' };
  setStatus();
  const r = await api.call('job.start', { kind, params });
  if (!r || !r.ok) {
    S.busy = null; setStatus();
    fail(label, Object.assign(new Error((r && r.error) || t('не вдалося запустити')), { trace: r && r.trace }));
    return null;
  }
  const id = r.result.job;
  S.busy.id = id;
  return new Promise(resolve => {
    jobWaiters.set(id, { resolve, label });
    if (earlyJobs.has(id)) { const m = earlyJobs.get(id); earlyJobs.delete(id); finishJob(m); }
  });
}
function finishJob(m) {
  const w = jobWaiters.get(m.job);
  if (!w) { earlyJobs.set(m.job, m); return; }
  jobWaiters.delete(m.job);
  S.busy = null;
  if (m.state === 'done') {
    const res = m.result || {};
    if (res.output) S.lastOutput = String(res.output);
    log('ok', '✓ ' + w.label + (res.message ? ': ' + res.message : ''));
    setStatus('ok', w.label + t(' — готово'));
    w.resolve(res);
  } else {
    setStatus('err', w.label + t(' — помилка'));
    fail(w.label, Object.assign(new Error(m.error), { trace: m.trace }));
    w.resolve(null);
  }
}
function onBridgeEvent(m) {
  if (m.event === 'log') { log(m.stream === 'stderr' ? (levelOf(m.text) === 'info' ? 'warn' : levelOf(m.text)) : null, m.text); return; }
  if (m.event === 'progress') {
    if (S.busy && (S.busy.id === m.job || S.busy.id == null)) { Object.assign(S.busy, { done: m.done, total: m.total, name: m.name }); setStatus(); }
    return;
  }
  if (m.event === 'job' && (m.state === 'done' || m.state === 'error')) finishJob(m);
}

// -------------------------------------------------------------- status bar
let statusTimer = 0;
function setStatus(kind, text) {
  const dot = $('#st-dot'), stText = $('#st-text'), bar = $('#st-bar'), pct = $('#st-pct'), name = $('#st-progress-name'), cancel = $('#st-cancel');
  if (S.busy) {
    dot.className = 'dot busy';
    stText.textContent = S.busy.label + '…';
    bar.classList.remove('hidden');
    const has = S.busy.total > 0;
    bar.classList.toggle('indet', !has);
    bar.firstElementChild.style.width = has ? (100 * S.busy.done / S.busy.total).toFixed(1) + '%' : '';
    pct.textContent = has ? `${fmtInt(S.busy.done)} / ${fmtInt(S.busy.total)}` : '';
    name.textContent = S.busy.name || '';
    cancel.classList.toggle('hidden', !/^tstrm\.(extract|inject)$/.test(S.busy.kind));
    $$('[data-busy-lock]').forEach(b => { b.disabled = true; });
  } else {
    bar.classList.add('hidden'); pct.textContent = ''; name.textContent = ''; cancel.classList.add('hidden');
    $$('[data-busy-lock]').forEach(b => { b.disabled = b.dataset.busyLock === 'off'; });
    if (kind) {
      dot.className = 'dot ' + kind; stText.textContent = text;
      clearTimeout(statusTimer);
      statusTimer = setTimeout(() => { if (!S.busy) { dot.className = 'dot ' + (S.ready ? 'ok' : 'err'); stText.textContent = S.ready ? t('Готово') : t('Бекенд недоступний'); } }, 8000);
    } else if (!text) {
      dot.className = 'dot ' + (S.ready ? 'ok' : 'err');
      if (!/—/.test(stText.textContent)) stText.textContent = S.ready ? t('Готово') : t('Бекенд недоступний');
    }
  }
  $('#st-last').textContent = S.lastOutput ? t('Останній результат: ') + S.lastOutput : '';
  $('#st-last').title = S.lastOutput;
}

// ---------------------------------------------------------- virtual table
class VTable {
  constructor(host, { columns, rowHeight = 34, multi = false, onSelect, onOpen, empty = t('Порожньо'), rowClass }) {
    Object.assign(this, { columns, rh: rowHeight, multi, onSelect, onOpen, emptyText: empty, rowClass });
    this.rows = []; this.sel = new Set(); this.focus = -1; this.anchor = -1;
    const tpl = columns.map(c => c.width || '1fr').join(' ');
    this.tpl = tpl;
    host.classList.add('vt');
    host.innerHTML = `<div class="vt-head" style="grid-template-columns:${tpl}">${columns.map(c => `<div class="${c.right ? 'r' : ''}" style="${c.right ? 'text-align:right' : ''}">${esc(c.label)}</div>`).join('')}</div>
      <div class="vt-body" tabindex="0"><div class="vt-spacer"></div><div class="vt-rows"></div><div class="vt-empty hidden"></div></div>`;
    this.body = host.querySelector('.vt-body');
    this.spacer = host.querySelector('.vt-spacer');
    this.layer = host.querySelector('.vt-rows');
    this.emptyEl = host.querySelector('.vt-empty');
    let raf = 0;
    this.body.addEventListener('scroll', () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(() => this.paint()); });
    new ResizeObserver(() => this.paint()).observe(this.body);
    this.body.addEventListener('mousedown', e => {
      const row = e.target.closest('.vt-row'); if (!row) return;
      this.click(+row.dataset.i, e);
    });
    this.body.addEventListener('dblclick', e => { const row = e.target.closest('.vt-row'); if (row && this.onOpen) this.onOpen(this.rows[+row.dataset.i], +row.dataset.i); });
    this.body.addEventListener('keydown', e => this.key(e));
  }
  setRows(rows, keep = false) {
    this.rows = rows;
    if (!keep) { this.sel.clear(); this.focus = -1; this.anchor = -1; this.body.scrollTop = 0; }
    else { for (const i of [...this.sel]) if (i >= rows.length) this.sel.delete(i); if (this.focus >= rows.length) this.focus = -1; }
    this.spacer.style.height = rows.length * this.rh + 'px';
    this.emptyEl.classList.toggle('hidden', rows.length > 0);
    this.emptyEl.textContent = this.emptyText;
    this.paint();
  }
  setEmpty(text) { this.emptyText = text; this.emptyEl.textContent = text; }
  paint() {
    const h = this.body.clientHeight || 400;
    const start = Math.max(0, Math.floor(this.body.scrollTop / this.rh) - 6);
    const end = Math.min(this.rows.length, Math.ceil((this.body.scrollTop + h) / this.rh) + 6);
    let html = '';
    for (let i = start; i < end; i++) {
      const r = this.rows[i];
      const cls = ['vt-row', i % 2 ? 'odd' : '', this.sel.has(i) ? 'sel' : '', this.rowClass ? this.rowClass(r) : ''].join(' ');
      html += `<div class="${cls}" data-i="${i}" style="top:${i * this.rh}px;height:${this.rh}px;grid-template-columns:${this.tpl}">`;
      for (const c of this.columns) {
        const v = c.get(r, i);
        html += `<div class="${c.cls || ''}${c.right ? ' r' : ''}" title="${c.title ? esc(v) : ''}">${c.html ? v : esc(v)}</div>`;
      }
      html += '</div>';
    }
    this.layer.innerHTML = html;
  }
  click(i, e) {
    if (this.multi && e.shiftKey && this.anchor >= 0) {
      if (!(e.metaKey || e.ctrlKey)) this.sel.clear();
      const [a, b] = this.anchor < i ? [this.anchor, i] : [i, this.anchor];
      for (let k = a; k <= b; k++) this.sel.add(k);
    } else if (this.multi && (e.metaKey || e.ctrlKey)) {
      this.sel.has(i) ? this.sel.delete(i) : this.sel.add(i);
      this.anchor = i;
    } else { this.sel.clear(); this.sel.add(i); this.anchor = i; }
    this.focus = i;
    this.paint();
    this.changed();
  }
  key(e) {
    if (!this.rows.length) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'a' && this.multi) {
      e.preventDefault(); this.rows.forEach((_, i) => this.sel.add(i)); this.paint(); this.changed(); return;
    }
    let d = 0;
    if (e.key === 'ArrowDown') d = 1; else if (e.key === 'ArrowUp') d = -1;
    else if (e.key === 'PageDown') d = Math.floor(this.body.clientHeight / this.rh); else if (e.key === 'PageUp') d = -Math.floor(this.body.clientHeight / this.rh);
    else if (e.key === 'Home') d = -1e9; else if (e.key === 'End') d = 1e9;
    else if (e.key === 'Enter' && this.focus >= 0 && this.onOpen) { this.onOpen(this.rows[this.focus], this.focus); return; }
    else return;
    e.preventDefault();
    const i = Math.max(0, Math.min(this.rows.length - 1, (this.focus < 0 ? -1 : this.focus) + d));
    if (this.multi && e.shiftKey) {
      if (this.anchor < 0) this.anchor = i;
      this.sel.clear();
      const [a, b] = this.anchor < i ? [this.anchor, i] : [i, this.anchor];
      for (let k = a; k <= b; k++) this.sel.add(k);
    } else { this.sel.clear(); this.sel.add(i); this.anchor = i; }
    this.focus = i;
    const top = i * this.rh;
    if (top < this.body.scrollTop) this.body.scrollTop = top;
    else if (top + this.rh > this.body.scrollTop + this.body.clientHeight) this.body.scrollTop = top + this.rh - this.body.clientHeight;
    this.paint();
    this.changed();
  }
  selected() { return [...this.sel].sort((a, b) => a - b).map(i => this.rows[i]); }
  changed() { if (this.onSelect) this.onSelect(this.focus >= 0 ? this.rows[this.focus] : null, this.selected()); }
}

// ----------------------------------------------------------------- pickers
const FILTERS = {
  psarc: [{ name: 'PSARC', extensions: ['psarc'] }],
  font: [{ name: t('Шрифт TTF/OTF'), extensions: ['ttf', 'otf'] }],
  fnt: [{ name: 'FNT', extensions: ['fnt'] }],
  pak: [{ name: 'PAK', extensions: ['pak'] }],
  csv: [{ name: 'CSV', extensions: ['csv'] }],
  txt: [{ name: 'TXT', extensions: ['txt'] }],
  bin: [{ name: 'gamedata.bin', extensions: ['bin'] }],
  image: [{ name: 'PNG / DDS', extensions: ['png', 'dds'] }],
};
async function pick(kind, { filter, title, defaultPath, multi } = {}) {
  const filters = filter ? [...(FILTERS[filter] || []), { name: t('Усі файли'), extensions: ['*'] }] : undefined;
  if (kind === 'save') return api.saveDialog({ title, defaultPath, filters });
  return api.openDialog({ folder: kind === 'folder', multi, title, defaultPath, filters });
}

// ------------------------------------------------------------- html bits
const ICON = {
  text: '<path d="M4 6h16M4 12h10M4 18h7"/>',
  font: '<path d="M5 20 11 4h2l6 16M8 14h8"/>',
  archive: '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v10a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9M10 13h4"/>',
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 17-5-5-9 8"/>',
  grid: '<rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/>',
  compass: '<circle cx="12" cy="12" r="9"/><path d="m15.5 8.5-2 5-5 2 2-5z"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  play: '<path d="m7 4 13 8-13 8z"/>',
  download: '<path d="M12 4v11m-5-5 5 5 5-5M5 20h14"/>',
  upload: '<path d="M12 20V9m-5 5 5-5 5 5M5 4h14"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  shield: '<path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z"/><path d="m9 12 2 2 4-4"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
  warn: '<path d="M12 3 2 20h20zM12 10v4M12 17v.5"/>',
  undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
  gift: '<rect x="3" y="8" width="18" height="13" rx="1"/><path d="M12 8v13M3 12h18M12 8S10 3 7.5 4 9 8 12 8zm0 0s2-5 4.5-4S15 8 12 8z"/>',
};
const icon = (name, size = 16, color = 'currentColor') => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[name] || ''}</svg>`;
const ORNAMENT = `<svg class="ornament" width="220" height="12" viewBox="0 0 220 12" aria-hidden="true"><path d="M0 6h92M128 6h92" stroke="#D4A657" stroke-opacity=".55"/><path d="M110 1.5 114.5 6 110 10.5 105.5 6z" fill="none" stroke="#E2B96C"/><circle cx="110" cy="6" r="1.4" fill="#E2B96C"/><circle cx="98" cy="6" r="1.5" fill="#D4A657"/><circle cx="122" cy="6" r="1.5" fill="#D4A657"/></svg>`;
function head(eyebrow, title, lead, right = '') {
  return `<div class="screen-head"><div class="titles"><div class="eyebrow">${esc(eyebrow)}</div><h1>${esc(title)}</h1>${ORNAMENT}${lead ? `<p class="lead">${esc(lead)}</p>` : ''}</div>${right ? `<div class="row">${right}</div>` : ''}</div>`;
}
function pathField(label, key, { kind = 'file', filter, placeholder = '', value, hint, readonly, extra = '' } = {}) {
  const v = value !== undefined ? value : ui(key, '');
  return `<label class="field"><span class="k-label">${esc(label)}</span><span class="path">
    <input class="input" data-bind="${key}" value="${esc(v)}" placeholder="${esc(placeholder)}" spellcheck="false" ${readonly ? 'readonly' : ''}>
    ${readonly ? '' : `<button class="btn" type="button" data-pick="${key}" data-kind="${kind}" ${filter ? `data-filter="${filter}"` : ''}>${t('Вибрати…')}</button>`}${extra}</span>
    ${hint ? `<span class="small">${hint}</span>` : ''}</label>`;
}
function toggleRow(key, title, sub, def = false) {
  return `<div class="toggle-row"><div class="txt"><b>${esc(title)}</b>${sub ? `<span class="small">${sub}</span>` : ''}</div>
    <button class="switch" role="switch" aria-checked="${ui(key, def)}" data-toggle="${key}" aria-label="${esc(title)}"></button></div>`;
}
function seg(key, options, def, cls = '') {
  const cur = ui(key, def);
  return `<div class="seg ${cls}" role="radiogroup" data-seg="${key}">${options.map(([v, l]) => `<button type="button" role="radio" data-val="${esc(v)}" aria-checked="${String(v) === String(cur)}">${esc(l)}</button>`).join('')}</div>`;
}
function check(key, label, def = false, cls = '') {
  return `<button type="button" class="check ${cls}" role="checkbox" aria-checked="${ui(key, def)}" data-toggle="${key}">${esc(label)}</button>`;
}
function setHTML(id, html) { const el = document.getElementById(id); if (el) el.innerHTML = html; return el; }
