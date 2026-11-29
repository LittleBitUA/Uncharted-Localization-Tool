'use strict';
/* Оболонка: запуск, навігація, перемикач гри, прив’язка полів, ⌘K, гарячі клавіші, налаштування. */

const NAV = [
  { group: t('ЛОКАЛІЗАЦІЯ'), items: [{ id: 'text', label: t('Переклад'), icon: 'text' }, { id: 'fonts', label: t('Шрифти'), icon: 'font' }] },
  { group: t('РЕСУРСИ'), items: [{ id: 'archives', label: t('Архіви PSARC'), icon: 'archive' }, { id: 'pak', label: t('Текстури PS3'), icon: 'grid' }, { id: 'tstrm', label: t('Текстури PS4'), icon: 'image' }] },
];
const NAV_GA = [{ group: 'PS VITA · PROJECT NATIV', items: [{ id: 'abyss', label: t('Переклад і встановлення'), icon: 'compass' }] }];
const navItems = () => (isGA() ? NAV_GA : NAV).flatMap(g => g.items);
const screenId = () => {
  const ids = navItems().map(i => i.id);
  const cur = ui('screen', 'text');
  return ids.includes(cur) ? cur : ids[0];
};

// ----------------------------------------------------------------- chrome
function renderChrome() {
  const g = game();
  setHTML('game-switch', `<button class="game-btn" data-action="game-menu" aria-haspopup="listbox"><span class="game-mark">${g.mark}</span>
    <span class="meta"><span class="eyebrow-s">${t('Поточна гра')}</span><span class="t">${esc(g.short)}</span><span class="p">${esc(g.plat)}</span></span>
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#D4A657" stroke-width="2" stroke-linecap="round"><path d="m7 10 5 5 5-5"/></svg></button>`);
  let k = 0;
  const groups = isGA() ? NAV_GA : NAV;
  setHTML('nav', groups.map(gr => `<div class="nav-group"><div class="nav-label">${gr.group}</div>
    ${gr.items.map(it => `<button class="nav-item" data-action="nav" data-id="${it.id}" ${it.id === screenId() ? 'aria-current="page"' : ''}>${icon(it.icon, 18)}<span>${esc(it.label)}</span><kbd>${MOD()}${++k}</kbd></button>`).join('')}</div>`).join('')
    + (isGA() ? t('<p class="nav-note">Для Golden Abyss шрифти генеруються автоматично, тому модулі PSARC і текстур приховано.</p>') : ''));
  const gd = isGA() ? t('Project Nativ (автопошук)') : gameDir(), od = outputDir();
  const pg = $('#path-game'), po = $('#path-out');
  const short = p => { const parts = String(p || '').split(/[\\/]/).filter(Boolean); return parts.length > 2 ? '…/' + parts.slice(-2).join('/') : (p || '—'); };
  pg.textContent = isGA() ? gd : short(gd); pg.title = gd; po.textContent = short(od); po.title = od;
  const scr = SCREENS[screenId()];
  setHTML('crumbs', `<b>Uncharted Studio</b><span>/</span><span>${esc(g.full)}</span><span>/</span><span class="cur">${esc(scr ? scr.title : '')}</span>`);
  $('#coords').textContent = g.coords;
  $('#st-game').textContent = isGA() ? 'PCSA00029 · Nativ' : `${g.dir} ${t('· слот')} ${ui('lang', '7')}`;
  $('#st-py').textContent = S.info && S.info.python ? t('Бекенд: Python ') + S.info.python : '';
  $('#journal').classList.toggle('hidden', !ui('journal', true));
  $('#tb-journal').classList.toggle('on', ui('journal', true));
}

function rerender() {
  const host = $('#screen');
  const id = screenId();
  tables = {};
  if (!S.ready) { host.innerHTML = notReadyHTML(); return; }
  const scr = SCREENS[id];
  const scroll = $('#content').scrollTop;
  host.innerHTML = scr.render();
  if (rerender._last === id) $('#content').scrollTop = scroll; else $('#content').scrollTop = 0;
  rerender._last = id;
  setStatus();
  Promise.resolve(scr.mount && scr.mount()).catch(e => fail(scr.title, e));
}
function navigate(id) {
  if (!navItems().some(i => i.id === id)) return;
  setUi('screen', id);
  renderChrome(); rerender();
}
function switchGame(id) {
  setUi('game', id);
  if (id === 'ga') setUi('screen', 'abyss');
  else if (ui('screen') === 'abyss') setUi('screen', 'text');
  S.text.core = null; S.arc.rows = []; S.arc.found = null; S.font.fonts = []; S.font.preview = null;
  renderChrome(); rerender();
}
function notReadyHTML() {
  const i = S.info || {};
  return `<div class="screen">${head(t('ЕКСПЕДИЦІЯ НЕ ПОЧАЛАСЯ'), S.info ? t('Бекенд Studio недоступний') : t('Запуск бекенду…'), S.info ? t('Electron-інтерфейс викликає функції зі скрипта Uncharted Studio через Python. Вкажи теку Studio та інтерпретатор Python.') : t('Завантаження Python-бекенду Studio.'))}
    ${S.info ? `<section class="card"><div class="callout warn">${icon('warn', 16, '#E8915F')}<span class="mono" style="white-space:pre-wrap">${esc((i.error || '').trim().split('\n').slice(0, 12).join('\n'))}</span></div>
      <dl class="dl"><dt>${t('Тека Studio')}</dt><dd class="mono">${esc(i.studioDir || '—')}</dd><dt>Python</dt><dd class="mono">${esc(i.executable || '—')} ${esc(i.python || '')}</dd></dl>
      <div class="actions"><button class="btn" data-action="restart">${t('Перезапустити бекенд')}</button><button class="btn primary" data-action="settings">${t('Налаштування')}</button></div></section>` : ''}</div>`;
}

// --------------------------------------------------------- field binding
function bindValue(key, value) {
  if (key.startsWith('ga.')) { setUi('ga', Object.assign({}, ui('ga', {}), { [key.slice(3)]: value })); }
  else if (key !== 'tr') setUi(key, value);
  const scr = SCREENS[screenId()];
  if (scr && scr.on && scr.on[key]) scr.on[key](value);
}
document.addEventListener('change', e => {
  const el = e.target.closest('[data-bind]');
  if (el) bindValue(el.dataset.bind, el.value.trim());
});
document.addEventListener('click', async e => {
  const el = e.target.closest('[data-toggle],[data-seg] [data-val],[data-pick],[data-action]');
  if (!el || el.disabled) return;
  if (el.dataset.toggle) {
    const v = el.getAttribute('aria-checked') !== 'true';
    el.setAttribute('aria-checked', v); bindValue(el.dataset.toggle, v); return;
  }
  const segEl = el.closest('[data-seg]');
  if (segEl && el.dataset.val !== undefined && !el.dataset.action) {
    $$('[data-val]', segEl).forEach(b => b.setAttribute('aria-checked', b === el));
    bindValue(segEl.dataset.seg, el.dataset.val); return;
  }
  if (el.dataset.pick) {
    const input = el.parentElement.querySelector('input');
    const kind = el.dataset.kind || 'file';
    const cur = input && input.value;
    const r = await pick(kind, { filter: el.dataset.filter, defaultPath: cur || undefined });
    if (r && input) { input.value = r; input.dispatchEvent(new Event('change', { bubbles: true })); }
    return;
  }
  const fn = ACTIONS[el.dataset.action];
  if (fn) { try { await fn(el, e); } catch (err) { fail(t('Дія'), err); } }
});

// ---------------------------------------------------------------- actions
ACTIONS.nav = el => navigate(el.dataset.id);
ACTIONS.journal = () => { setUi('journal', !ui('journal', true)); renderChrome(); };
ACTIONS['log-clear'] = () => { logLines = []; $('#log').innerHTML = ''; };
ACTIONS['log-copy'] = () => { api.copy(logLines.map(l => `${l.tm} ${LV_LABEL[l.level]} ${l.text}`).join('\n')); toast(t('Журнал скопійовано'), `${logLines.length} ${t('рядків')}`); };
ACTIONS['open-last'] = () => { if (S.lastOutput) api.openPath(S.lastOutput); else if (outputDir()) api.openPath(outputDir()); };
ACTIONS['open-path'] = el => api.openPath(el.dataset.path).then(err => err && toast(t('Не вдалося відкрити'), err, 'err'));
ACTIONS.cancel = () => { api.call('job.cancel', {}); log('warn', t('Запит на скасування надіслано…')); };
ACTIONS.restart = async () => { S.ready = false; S.info = null; rerender(); setStatus(); onReady(await api.restart()); };
ACTIONS['game-menu'] = el => {
  const box = $('#game-switch');
  const open = box.querySelector('.game-menu');
  if (open) { open.remove(); return; }
  const menu = document.createElement('div');
  menu.className = 'game-menu'; menu.setAttribute('role', 'listbox');
  menu.innerHTML = GAMES.map(g => `<button class="game-opt" role="option" aria-selected="${g.id === game().id}" data-action="game-pick" data-id="${g.id}"><span class="game-mark">${g.mark}</span><span><span class="t">${esc(g.full)}</span><br><span class="p">${esc(g.plat)}</span></span></button>`).join('');
  box.appendChild(menu);
  setTimeout(() => document.addEventListener('mousedown', function off(ev) { if (!box.contains(ev.target)) { menu.remove(); document.removeEventListener('mousedown', off); } }), 0);
};
ACTIONS['game-pick'] = el => { const id = el.dataset.id === 'ga' ? 'ga' : +el.dataset.id; $('.game-menu')?.remove(); if (id !== game().id) switchGame(id); };

// ---------------------------------------------------------------- language
async function setLanguage(lang) {
  if (S.busy) { toast(t('Операція вже триває'), S.busy.label, 'err'); return; }
  clearTimeout(persistTimer);
  await api.settings.set({ ui: S.ui });
  await api.setLang(lang);   // main restarts the backend with the new language and reloads this window
}
ACTIONS['lang-toggle'] = () => setLanguage(LANG === 'uk' ? 'en' : 'uk');

// ---------------------------------------------------------------- settings
ACTIONS.settings = async () => {
  const st = await api.settings.get();
  const meta = await api.meta();
  const i = S.info || {};
  const deps = i.deps || {};
  const m = overlay(`<div class="eyebrow">${t('ПРОЄКТ')}</div><h2>${t('Налаштування')}</h2>
    <div class="settings-grid">
      <span class="k-label">${t('Мова інтерфейсу')}</span><span><select class="select" id="set-lang" style="width:100%">
        <option value="" ${!st.lang ? 'selected' : ''}>${t('Як у системі')} (${esc(meta.systemLang === 'uk' ? 'Українська' : 'English')})</option>
        <option value="uk" ${st.lang === 'uk' ? 'selected' : ''}>Українська</option><option value="en" ${st.lang === 'en' ? 'selected' : ''}>English</option></select>
        ${LANG === 'en' ? `<span class="small">${t('Повідомлення самого бекенду Studio лишаються українською.')}</span>` : ''}</span>
      <span class="k-label">${t('Папка гри')}</span><span class="path"><input class="input" id="set-game" value="${esc(ui('gameDir', '') || (S.defaults && S.defaults.gameDir) || '')}" spellcheck="false"><button class="btn" data-p="set-game" data-k="folder">${t('Вибрати…')}</button></span>
      <span class="k-label">${t('Результати')}</span><span class="path"><input class="input" id="set-out" value="${esc(outputDir())}" spellcheck="false"><button class="btn" data-p="set-out" data-k="folder">${t('Вибрати…')}</button></span>
      <span class="k-label">${t('Тека Studio')}</span><span class="path"><input class="input" id="set-studio" value="${esc(st.studioDir || '')}" placeholder="${esc(meta.studioDir || t('автопошук'))}" spellcheck="false"><button class="btn" data-p="set-studio" data-k="folder">${t('Вибрати…')}</button></span>
      <span class="k-label">Python</span><span class="path"><input class="input" id="set-py" value="${esc(st.python || '')}" placeholder="${meta.platform === 'win32' ? t('py -3 / python (автоматично)') : t('python3 (автоматично)')}" spellcheck="false"><button class="btn" data-p="set-py" data-k="file">${t('Вибрати…')}</button></span>
    </div>
    <div class="deps">${Object.entries(deps).map(([k, v]) => `<span class="tag ${v ? 'ok' : 'bad'}">${esc(k)} ${v ? '✓' : '—'}</span>`).join('')}
      <span class="tag">${esc(i.python ? 'Python ' + i.python : 'Python ?')}</span><span class="tag">Electron ${esc(meta.electron)}</span>
      <span class="tag ${i.gaRelease ? 'ok' : ''}">${t('GA реліз')} ${i.gaRelease ? '✓' : '—'}</span></div>
    <div class="small mono" style="overflow-wrap:anywhere">${esc(i.studioMain || '')}</div>
    ${deps.texconv === false ? t('<div class="small">texconv потрібен лише для деяких DDS-форматів; поклади texconv(.exe) у теку Studio.</div>') : ''}
    <div class="buttons"><button class="btn ghost" data-r="restart">${t('Перезапустити бекенд')}</button><button class="btn ghost" data-r="cancel">${t('Скасувати')}</button><button class="btn primary" data-r="save">${t('Зберегти')}</button></div>`);
  m.el.addEventListener('cancel', m.close);
  m.box.addEventListener('click', async e => {
    const p = e.target.closest('[data-p]');
    if (p) { const inp = $('#' + p.dataset.p); const r = await pick(p.dataset.k, { defaultPath: inp.value || undefined }); if (r) inp.value = r; return; }
    const b = e.target.closest('[data-r]'); if (!b) return;
    if (b.dataset.r === 'cancel') return m.close();
    if (b.dataset.r === 'restart') { m.close(); return ACTIONS.restart(); }
    const gd = $('#set-game').value.trim(), od = $('#set-out').value.trim();
    const outChanged = od !== outputDir();
    setUi('gameDir', gd === (S.defaults && S.defaults.gameDir) ? '' : gd);
    setUi('output', od === (S.defaults && S.defaults.output) ? '' : od);
    const lang = $('#set-lang').value;
    const res = await api.settings.set({ studioDir: $('#set-studio').value.trim(), python: $('#set-py').value.trim(), ui: S.ui });
    m.close();
    if (lang !== (st.lang || '')) return setLanguage(lang);
    if (res.restart) return ACTIONS.restart();
    if (outChanged && S.ready) { S.defaults = await safeCall('defaults', { output: outputDir() }) || S.defaults; S.ga.values = null; }
    renderChrome(); rerender();
    toast(t('Налаштування збережено'), '', 'ok');
  });
};

// ---------------------------------------------------------- palette (⌘K)
function commands() {
  const list = [];
  navItems().forEach((it, i) => list.push({ t: t('Перейти: ') + it.label, h: MOD() + (i + 1), run: () => navigate(it.id) }));
  GAMES.forEach(g => g.id !== game().id && list.push({ t: t('Гра: ') + g.full, h: g.plat, run: () => switchGame(g.id) }));
  const act = (title, screen, action, h = '') => list.push({ t: title, h, run: () => { if (screen && screenId() !== screen) navigate(screen); setTimeout(() => ACTIONS[action]({ dataset: {} }), 60); } });
  if (isGA()) {
    act(t('Зібрати й встановити українізатор'), 'abyss', 'ga-oneclick');
    list.push({ t: t('Перевірити all_text.txt'), run: () => ACTIONS['ga-run']({ dataset: { mode: 'check' } }) });
    list.push({ t: t('Лише зібрати патч'), run: () => ACTIONS['ga-run']({ dataset: { mode: 'build' } }) });
    if (S.ga.release) list.push({ t: t('Створити реліз для гравців (.zip)'), run: () => ACTIONS['ga-run']({ dataset: { mode: 'release' } }) });
    act(t('Знайти gamedata.bin у Nativ'), 'abyss', 'ga-find');
  } else {
    act(t('Отримати TXT: EN + UK'), 'text', 'text-export');
    act(t('Зібрати core.psarc'), 'text', 'text-build');
    act(t('Відкрити папку перекладу'), null, 'open-translations');
    act(t('Створити шрифт і data.psarc'), 'fonts', 'font-build');
    act(t('Знайти всі PSARC'), 'archives', 'arc-scan');
    act(t('Переглянути склад архіву'), 'archives', 'arc-list');
    act(t('Текстури PS4: додати PAK'), 'tstrm', 'tex-add');
    act(t('Текстури PS4: вставити змінені'), 'tstrm', 'tex-inject');
    act(t('Текстури PS4: перевірити PAK'), 'tstrm', 'tex-verify');
    act(t('Текстури PS3: додати PAK'), 'pak', 'pak-add');
  }
  list.push({ t: t('Відкрити останній результат'), h: MOD() + 'O', run: ACTIONS['open-last'] });
  list.push({ t: t('Відкрити папку результатів'), run: () => api.openPath(outputDir()) });
  list.push({ t: t('Журнал експедиції'), h: MOD() + 'D', run: ACTIONS.journal });
  list.push({ t: t('Налаштування проєкту'), h: MOD() + ',', run: ACTIONS.settings });
  list.push({ t: t('Перезапустити бекенд'), run: ACTIONS.restart });
  return list;
}
ACTIONS.palette = () => {
  if ($('.palette')) return;
  const all = commands();
  let sel = 0, shown = all;
  const m = overlay(`<input placeholder="${t('Знайти дію…')}" spellcheck="false"><ul></ul>`, { cls: 'palette' });
  const input = m.box.querySelector('input'), ul = m.box.querySelector('ul');
  const paint = () => {
    ul.innerHTML = shown.map((c, i) => `<li class="${i === sel ? 'sel' : ''}" data-i="${i}">${esc(c.t)}<span class="h">${esc(c.h || '')}</span></li>`).join('') || t('<li class="small">Нічого не знайдено</li>');
    const s = ul.querySelector('.sel'); if (s) s.scrollIntoView({ block: 'nearest' });
  };
  const run = i => { const c = shown[i]; m.close(); if (c) c.run(); };
  input.addEventListener('input', () => {
    const q = input.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
    shown = all.filter(c => q.every(w => (c.t + ' ' + (c.h || '')).toLowerCase().includes(w))); sel = 0; paint();
  });
  input.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); sel = Math.min(shown.length - 1, sel + 1); paint(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); sel = Math.max(0, sel - 1); paint(); }
    else if (e.key === 'Enter') { e.preventDefault(); run(sel); }
  });
  ul.addEventListener('mousedown', e => { const li = e.target.closest('[data-i]'); if (li) { e.preventDefault(); run(+li.dataset.i); } });
  m.el.addEventListener('cancel', m.close);
  paint(); input.focus();
};

// --------------------------------------------------------------- keyboard
document.addEventListener('keydown', e => {
  const mod = S.meta.platform === 'darwin' ? e.metaKey : e.ctrlKey;
  if (!mod || e.altKey) return;
  if ($('.overlay') && e.key.toLowerCase() !== 'k') return;
  const k = e.key.toLowerCase();
  if (/^[1-9]$/.test(k)) { const it = navItems()[+k - 1]; if (it) { e.preventDefault(); navigate(it.id); } }
  else if (k === 'k') { e.preventDefault(); if ($('.palette')) $('.palette').parentElement.dispatchEvent(new CustomEvent('cancel')); else ACTIONS.palette(); }
  else if (k === 'd') { e.preventDefault(); ACTIONS.journal(); }
  else if (k === 'o') { e.preventDefault(); ACTIONS['open-last'](); }
  else if (k === ',') { e.preventDefault(); ACTIONS.settings(); }
});

// ---------------------------------------------------------------- startup
async function onReady(info) {
  S.info = info;
  S.ready = !!(info && info.loaded);
  if (S.ready) {
    log('ok', `${t('Бекенд готовий · Python')} ${info.python} · ${base(info.studioMain)}`);
    const missing = Object.entries(info.deps || {}).filter(([k, v]) => !v && k !== 'texconv').map(([k]) => k);
    if (missing.length) log('warn', t('Не встановлено: ') + missing.join(', ') + ' — python -m pip install -r requirements.txt');
    try { S.defaults = await call('defaults', { output: ui('output', '') }); }
    catch (e) { fail(t('Типові шляхи'), e); S.ready = false; }
    S.ga.values = null; S.tex.restored = false;
  } else if (info) log('err', t('Бекенд недоступний: ') + String(info.error || '').split('\n')[0]);
  renderChrome(); rerender(); setStatus();
}
(async function init() {
  S.meta = await api.meta();
  document.body.classList.add('platform-' + S.meta.platform);
  const st = await api.settings.get();
  S.ui = st.ui || {};
  translateStatic();
  $('#tb-lang').textContent = LANG === 'uk' ? 'UA' : 'EN';
  if (S.meta.platform !== 'darwin') { $('#kbd-k').textContent = 'Ctrl+K'; $('#kbd-o').textContent = 'Ctrl+O'; }
  api.onEvent(onBridgeEvent);
  api.onReady(info => onReady(info));
  api.onExit(m => {
    S.ready = false; S.busy = null;
    for (const [id, w] of jobWaiters) { w.resolve(null); jobWaiters.delete(id); }
    log('err', `${t('Python-бекенд завершився (код')} ${m.code ?? m.signal}${t('). Перезапусти його в налаштуваннях.')}`);
    setStatus('err', t('Бекенд зупинився')); rerender();
  });
  renderChrome(); rerender(); setStatus();
  onReady(await api.info());
})();
