'use strict';
/* Екрани Studio. Кожен екран: render() → HTML, mount() → таблиці й завантаження, on[ключ] → реакція на зміну поля. */

const SCREENS = {};
let tables = {};

// ================================================================== ПЕРЕКЛАД
const trFolder = () => (ui('translations', {})[game().id]) || (S.defaults && S.defaults.translations[String(game().id)]) || '';
const LANG_OPTIONS = Array.from({ length: 22 }, (_, i) => String(i + 2));
const LANG_NOTE = { 7: t('7 — український переклад'), 2: t('2 — англійський оригінал') };

SCREENS.text = {
  title: t('Переклад'),
  render() {
    const g = game();
    return `<div class="screen">
      ${head(t('ЛОКАЛІЗАЦІЯ · CORE.PSARC'), t('Переклад тексту'), t('Витягни текст гри у TXT, переклади кожен рядок під оригіналом і збери новий core.psarc. Оригінальні файли гри не змінюються.'),
        `<button class="btn ghost" data-action="open-translations">${icon('folder')}${t('Відкрити папку перекладу')}</button>`)}
      <ol class="route" id="text-route"></ol>
      <div class="grid2">
        <section class="card">
          <div class="card-head"><h2>${t('Параметри збірки')}</h2></div>
          ${pathField(t('Папка перекладу'), 'tr', { kind: 'folder', value: trFolder() })}
          <div class="row" style="align-items:flex-end;flex-wrap:nowrap">
            <label class="field" style="width:240px;flex:none"><span class="k-label">${t('Мовний слот гри')}</span>
              <select class="select" data-bind="lang">${LANG_OPTIONS.map(v => `<option value="${v}" ${ui('lang', '7') === v ? 'selected' : ''}>${LANG_NOTE[v] || v}</option>`).join('')}</select></label>
            <div class="field" style="flex:1"><span class="k-label">core.psarc · ${esc(g.dir)}</span><div id="core-status" class="status-pill">${t('Перевірка…')}</div></div>
          </div>
          <div class="toggles">
            ${toggleRow('strict', t('Вимагати переклад кожного рядка'), t('Збірка зупиниться, якщо хоч один рядок лишився без перекладу'))}
            ${toggleRow('lookalikes', t('Схожі літери → латиниця'), t('Під час пакування <span class="mono" style="color:var(--brass-text)">ЕеОоРрСсВАНХхІіКМ</span> стають латинськими. TXT лишаються українськими.'), true)}
            ${toggleRow('install', t('Встановити в гру після збірки'), t('Без цього — лише окрема збірка в папці результатів гри'))}
          </div>
        </section>
        <section class="card">
          <div class="card-head"><h2>${t('Файли перекладу')}</h2><span class="small mono">${t('text · слот')} ${esc(ui('lang', '7'))}</span></div>
          <div id="text-summary"></div>
          <ul class="file-list" id="text-files"></ul>
          <div class="callout plain">${icon('info', 16, '#9A9486')}<span>${t('Модуль «Шрифти» бере набір символів із цих TXT — збери core.psarc перед генерацією шрифту.')}</span></div>
        </section>
      </div>
      <div class="actions">
        <span class="note mono" id="text-result"></span>
        <button class="btn lg" data-action="text-export" data-busy-lock>${icon('download')}${t('Отримати TXT: EN + UK')}</button>
        <button class="btn primary" data-action="text-build" data-busy-lock>${icon('archive')}${t('Зібрати core.psarc')}</button>
      </div>
    </div>`;
  },
  mount() { this.refreshCore(); this.refreshFiles(); this.route(); },
  on: {
    tr(v) { const m = Object.assign({}, ui('translations', {})); if (v) m[game().id] = v; else delete m[game().id]; setUi('translations', m); SCREENS.text.refreshFiles(); },
    lang() { SCREENS.text.refreshCore(); },
    install() { SCREENS.text.route(); },
  },
  async refreshCore() {
    const el = $('#core-status'); if (!el) return;
    if (!S.ready) return;
    const r = await safeCall('resolveArchive', { location: gameDir(), game: game().id, kind: 'core.psarc' }, t('Пошук core.psarc'));
    if (!r || !$('#core-status')) return;
    S.text.core = r;
    el.className = 'status-pill ' + (r.error ? 'bad' : 'ok');
    el.title = r.error || r.path;
    el.innerHTML = r.error ? `${icon('warn', 16, '#E8915F')}<span>${t('Не знайдено — вкажи папку гри')}</span>` : `${icon('check', 16, '#79BFAE')}<span class="mono">${esc(r.path)}</span>`;
    const out = $('#text-result');
    if (out) out.textContent = t('Результат: ') + join(outputDir(), game().dir, 'build', 'core.psarc');
  },
  async refreshFiles() {
    const folder = trFolder();
    const r = folder ? await safeCall('textFiles', { folder }, t('Файли перекладу')) : { files: [], exists: false };
    if (!r) return;
    S.text.files = r.files; S.text.exists = r.exists;
    const total = r.files.reduce((a, f) => a + (f.entries || 0), 0);
    const done = r.files.reduce((a, f) => a + (f.translated || 0), 0);
    const pct = total ? Math.floor(1000 * done / total) / 10 : 0;
    setHTML('text-summary', total ? `<div class="row" style="align-items:flex-end;gap:16px"><div class="big-num">${String(pct).replace('.', ',')}%</div>
        <div style="padding-bottom:4px"><div style="font-weight:600">${t('рядків перекладено')}</div><div class="small">${fmtInt(done)} ${t('з')} ${fmtInt(total)}</div></div></div>
        <div class="bar" style="margin-top:12px"><div style="width:${pct}%"></div></div>` : '');
    const DESC = { common: t('Інтерфейс, меню, підказки'), subtitles: t('Субтитри катсцен і діалогів') };
    setHTML('text-files', r.files.length ? r.files.map(f => {
      const p = f.entries ? Math.floor(100 * f.translated / f.entries) : 0;
      const key = Object.keys(DESC).find(k => f.name.toLowerCase().startsWith(k));
      return `<li class="file-item">${icon('text', 18, '#B9B09E')}<div style="flex:1;min-width:0"><div class="n">${esc(f.name)}</div>
        <div class="small">${f.error ? `<span class="err">${esc(f.error)}</span>` : `${esc(DESC[key] || f.source || '')} · ${fmtInt(f.translated)} / ${fmtInt(f.entries)}`}</div>
        ${f.error ? '' : `<div class="bar" style="margin-top:6px;height:4px"><div style="width:${p}%"></div></div>`}</div>
        <span class="pct">${f.error ? '' : p + '%'}</span>
        <button class="btn sm ghost" data-action="open-path" data-path="${esc(f.path)}">${t('Відкрити')}</button></li>`;
    }).join('') : `<li class="empty">${r.exists ? t('У папці ще немає TXT.') : t('Папки перекладу ще немає.')}<br>${t('Натисни «Отримати TXT: EN + UK».')}</li>`);
    this.route();
  },
  route() {
    const files = S.text.files.filter(f => f.entries);
    const total = files.reduce((a, f) => a + f.entries, 0), done = files.reduce((a, f) => a + f.translated, 0);
    const steps = [
      { t: t('01 · Отримати TXT'), d: t('EN зі слоту 2 + поточна UK у папку перекладу'), done: files.length > 0 },
      { t: t('02 · Перекласти'), d: t('Пиши переклад під кожним рядком оригіналу у будь-якому редакторі'), done: total > 0 && done >= total },
      { t: t('03 · Зібрати core.psarc'), d: t('TXT мають пріоритет над JSON'), done: !!S.text.built[game().id] },
      { t: t('04 · Встановити в гру'), d: t('Необов’язково — копія core.psarc у папку гри'), done: !!S.text.installed[game().id], optional: true },
    ];
    let now = steps.findIndex(s => !s.done);
    if (now === 3 && !ui('install', false)) now = -1;
    setHTML('text-route', steps.map((s, i) => {
      const st = s.done ? 'done' : i === now ? 'now' : '';
      const label = s.done ? t('Готово') : i === now ? t('Зараз тут') : s.optional ? t('Необов’язково') : t('Далі');
      return `<li class="step ${st}"><div class="top"><span class="num">${s.done ? icon('check', 14) : i + 1}</span><span class="st">${label}</span></div>
        <div class="t">${esc(s.t)}</div><div class="d">${esc(s.d)}</div></li>`;
    }).join(''));
  },
};

ACTIONS['open-translations'] = () => { const f = trFolder(); if (f) api.openPath(f).then(e => e && toast(t('Папка ще не створена'), t('Спершу отримай TXT.'), 'err')); };
ACTIONS['text-export'] = async () => {
  const folder = trFolder();
  if (!folder) return toast(t('Вкажи папку перекладу'), '', 'err');
  const r = await runJob('text.export', { location: gameDir(), game: game().id, folder, lang: ui('lang', '7') }, t('Отримання TXT (') + game().dir + ')');
  if (r) { toast(t('TXT готові'), r.message, 'ok'); SCREENS.text.refreshFiles(); }
};
ACTIONS['text-build'] = async () => {
  const folder = trFolder();
  if (!folder) return toast(t('Вкажи папку перекладу'), '', 'err');
  const install = ui('install', false);
  if (install && !await confirmBox(t('Встановити в гру?'), `${t('Після збірки core.psarc буде скопійовано в папку гри із заміною:\n')}${S.text.core && !S.text.core.error ? S.text.core.path : gameDir()}${t('\n\nЗроби резервну копію оригіналу, якщо ще не маєш.')}`, { ok: t('Зібрати й встановити') })) return;
  const r = await runJob('text.build', { location: gameDir(), game: game().id, folder, output: outputDir(), lang: ui('lang', '7'), strict: ui('strict', false), install, lookalikes: ui('lookalikes', true) }, t('Збірка core.psarc (') + game().dir + ')');
  if (!r) return;
  S.text.built[game().id] = true;
  if (install && r.installed_to && !r.installation_error) S.text.installed[game().id] = true;
  if (r.installation_error) toast(t('Не встановлено в гру'), r.installation_error, 'err');
  SCREENS.text.route();
  alertBox(t('core.psarc зібрано'), r.message || '', { output: r.output, kind: 'ok' });
};

// ==================================================================== ШРИФТИ
const FONT_MODES = [['ttf', 'TTF / OTF'], ['ready', t('Готові FNT + TGA')], ['ps3', 'PS3: FNT + PAK']];
const FONT_HINT = {
  ttf: t('Uncharted 1: game3 (256×128); Uncharted 2: main (256×128); Uncharted 3: main (256×256). Розмір визначається з оригінального FNT/TGA. Перед генерацією шрифту збери core.psarc.'),
  ready: t('Вибери FNT. Його TGA має лежати поруч, із назвою, вказаною в page. Потрібен готовий лінійний атлас із символами у RGB-каналах.'),
  ps3: t('Вибери game3.fnt та debugrendering6.pak. Підтримано перевірений PS3-профіль; свіззл і орієнтація виправляються автоматично.'),
};
let fontFaceId = 0;
SCREENS.fonts = {
  title: t('Шрифти'),
  render() {
    const mode = ui('fontMode', 'ttf'), g = game();
    const names = Array.from(new Set(['main', 'game3', ...S.font.fonts, ui('fontName', g.font)]));
    return `<div class="screen">
      ${head(t('ЛОКАЛІЗАЦІЯ · DATA.PSARC'), t('Шрифти'), t('TTF/OTF або готовий FNT + TGA → новий data.psarc з українськими гліфами. Атлас підганяється під оригінальний розмір гри.'))}
      <div class="grid2">
        <section class="card">
          <div class="card-head"><h2>${t('Джерело')}</h2></div>
          ${seg('fontMode', FONT_MODES, 'ttf')}
          ${pathField(mode === 'ttf' ? t('Файл шрифту TTF / OTF') : t('Файл FNT'), mode === 'ttf' ? 'fontTtf' : 'fontFnt', { filter: mode === 'ttf' ? 'font' : 'fnt' })}
          ${mode === 'ps3' ? pathField(t('PS3 PAK з атласом'), 'fontPak', { filter: 'pak' }) : ''}
          <div class="row" style="align-items:flex-end;flex-wrap:nowrap">
            <label class="field" style="flex:1"><span class="k-label">${t('Шрифт гри, який замінюємо')}</span>
              <span class="path"><select class="select" style="flex:1" data-bind="fontName">${names.map(n => `<option ${ui('fontName', g.font) === n ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select>
              <button class="btn" data-action="font-scan">${icon('search')}${t('Знайти в data.psarc')}</button></span></label>
          </div>
          <div class="row" style="flex-wrap:nowrap;align-items:flex-end">
            ${mode === 'ttf' ? `<div class="field" style="width:170px"><span class="k-label">${t('Кегль, px')}</span><div class="stepper"><button data-action="font-size" data-d="-1">−</button><input data-bind="fontSize" value="${esc(ui('fontSize', 34))}" inputmode="numeric"><button data-action="font-size" data-d="1">+</button></div></div>` : ''}
            <div class="field"><span class="k-label">${t('Атлас')}</span><div class="status-pill ok" style="font-family:var(--mono)"><span>${esc(g.atlas)} ${t('· з оригіналу')}</span></div></div>
          </div>
          <div class="toggles">
            ${mode === 'ttf' ? toggleRow('fontFit', t('Автопідбір кегля'), t('Зменшити розмір, якщо всі гліфи не вміщаються в атлас'), true) : ''}
            ${toggleRow('fontInstall', t('Встановити в гру після збірки'), t('data.psarc буде скопійовано в папку гри із заміною'))}
          </div>
          <div class="callout">${icon('info', 16, '#D4A657')}<span>${esc(FONT_HINT[mode])}</span></div>
        </section>
        <div style="display:flex;flex-direction:column;gap:22px">
          <section class="card">
            <div class="card-head"><h2>${t('Прев’ю')}</h2><span class="small" id="font-prev-src"></span></div>
            <div class="font-sample" id="font-sample"></div>
            <div class="row small" id="font-report"></div>
          </section>
          <section class="card tight">
            <table class="plain"><caption>${t('ОРИГІНАЛЬНІ ШРИФТИ КОЛЕКЦІЇ')}</caption>
              <thead><tr><th>${t('Гра')}</th><th>${t('Ресурс')}</th><th>${t('Атлас')}</th></tr></thead>
              <tbody>${GAMES.filter(x => x.id !== 'ga').map(x => `<tr class="${x.id === g.id ? 'hl' : ''}"><td>${esc(x.short)}</td><td class="mono">${x.font}.fnt + ${x.font}_00.tga</td><td class="mono">${x.atlas}</td></tr>`).join('')}</tbody></table>
            <div class="small">${t('Шрифт збирається лише для вибраної гри.')}</div>
          </section>
        </div>
      </div>
      <div class="actions"><span class="note mono">${t('Результат:')} ${esc(join(outputDir(), g.dir, 'build', 'data.psarc'))}</span>
        <button class="btn primary" data-action="font-build" data-busy-lock>${icon('font')}${t('Створити шрифт і data.psarc')}</button></div>
    </div>`;
  },
  mount() { this.preview(); },
  on: {
    fontMode() { S.font.preview = null; rerender(); },
    fontTtf() { S.font.preview = null; SCREENS.fonts.preview(); },
    fontFnt() { S.font.preview = null; SCREENS.fonts.preview(); },
    fontSize() { SCREENS.fonts.preview(); },
  },
  async preview() {
    const box = $('#font-sample'); if (!box) return;
    const src = $('#font-prev-src');
    if (S.font.preview) {
      box.innerHTML = `<img src="${S.font.preview}" alt="${t('Атлас шрифту')}">`;
      src.textContent = t('атлас зібраного шрифту');
      const r = S.font.report || {};
      setHTML('font-report', [r.font_size ? `<span class="tag">${t('Кегль')} ${r.font_size} px</span>` : '', r.unicode_characters ? `<span class="tag">${t('Символів:')} ${r.unicode_characters}</span>` : '',
        (r.missing_characters || []).length ? `<span class="tag bad">${t('Бракує:')} ${r.missing_characters.map(c => c.character).join(' ')}</span>` : t('<span class="tag ok">Усі символи перекладу вміщено</span>')].join(''));
      return;
    }
    const lines = `<div class="l1">Дрейк знайшов карту: «Шукай Шамбалу»</div><div class="l2">АБВГҐДЕЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЬЮЯ<br>абвгґдеєжзиіїйклмнопрстуфхцчшщьюя ’ « » — 0–9</div>`;
    const ttf = ui('fontMode', 'ttf') === 'ttf' ? ui('fontTtf', '') : '';
    setHTML('font-report', '');
    if (ttf && await api.exists(ttf) === 'file') {
      const fam = 'StudioPreview' + (++fontFaceId);
      try {
        const face = new FontFace(fam, `url("${encodeURI('file://' + ttf.replace(/\\/g, '/')).replace(/#/g, '%23')}")`);
        await face.load(); document.fonts.add(face);
        box.innerHTML = lines; box.style.fontFamily = `"${fam}", serif`;
        const px = Math.max(10, Math.min(72, +ui('fontSize', 34) || 34));
        box.querySelector('.l1').style.fontSize = px + 'px';
        src.textContent = base(ttf) + t(' · живий перегляд');
        return;
      } catch (e) { src.textContent = t('шрифт не відкрився: ') + e.message; }
    } else src.textContent = ttf ? t('файл не знайдено') : t('вибери TTF/OTF');
    box.style.fontFamily = ''; box.innerHTML = lines;
  },
};
ACTIONS['font-size'] = el => { const v = Math.max(8, Math.min(96, (+ui('fontSize', 34) || 34) + +el.dataset.d)); setUi('fontSize', v); const i = $('[data-bind="fontSize"]'); if (i) i.value = v; SCREENS.fonts.preview(); };
ACTIONS['font-scan'] = async () => {
  const r = await safeCall('scanFonts', { location: gameDir(), game: game().id }, t('Пошук шрифтів у data.psarc'));
  if (!r) return;
  S.font.fonts = r.fonts;
  log('ok', t('Шрифти в data.psarc: ') + r.fonts.join(', '));
  if (!r.fonts.includes(ui('fontName', game().font))) setUi('fontName', r.fonts.includes(game().font) ? game().font : r.fonts[0]);
  rerender();
};
ACTIONS['font-build'] = async () => {
  const mode = ui('fontMode', 'ttf');
  const source = mode === 'ttf' ? ui('fontTtf', '') : ui('fontFnt', '');
  if (!source) return toast(t('Вибери файл шрифту'), mode === 'ttf' ? t('TTF або OTF') : 'FNT', 'err');
  if (mode === 'ps3' && !ui('fontPak', '')) return toast(t('Вибери PS3 PAK з атласом'), '', 'err');
  const install = ui('fontInstall', false);
  if (install && !await confirmBox(t('Встановити в гру?'), t('Після збірки data.psarc буде скопійовано в папку гри із заміною.'), { ok: t('Зібрати й встановити') })) return;
  const r = await runJob('font.build', { location: gameDir(), game: game().id, source, output: outputDir(), translations: trFolder() || null, lang: ui('lang', '7'), mode,
    size: +ui('fontSize', 34) || 34, fit: ui('fontFit', true), pak: mode === 'ps3' ? ui('fontPak', '') : null, fontName: ui('fontName', game().font), install }, t('Збірка шрифту (') + game().dir + ')');
  if (!r) return;
  S.font.preview = r.preview_image || null; S.font.report = r;
  SCREENS.fonts.preview();
  alertBox(t('Шрифт і data.psarc готові'), r.message || '', { output: r.output, kind: 'ok' });
};

// ================================================================ АРХІВИ PSARC
const ARC_KINDS = [['core.psarc', 'core.psarc'], ['data.psarc', 'data.psarc'], ['file', t('Файл .psarc')]];
SCREENS.archives = {
  title: t('Архіви PSARC'),
  render() {
    const kind = ui('arcKind', 'core.psarc'), mode = ui('arcMode', 'extract');
    return `<div class="screen">
      ${head(t('РЕСУРСИ · БУДЬ-ЯКИЙ PSARC'), t('Архіви PSARC'), t('Переглянь склад архіву, витягни файли з повними шляхами або запакуй назад лише змінені ресурси.'))}
      <section class="card">
        <div class="row" style="flex-wrap:nowrap;align-items:flex-end">
          <div class="field" style="flex:none"><span class="k-label">${t('Архів гри')}</span>${seg('arcKind', ARC_KINDS, 'core.psarc')}</div>
          ${kind === 'file' ? `<div style="flex:1">${pathField(t('Файл .psarc'), 'arcFile', { filter: 'psarc' })}</div>`
            : `<div class="field" style="flex:1"><span class="k-label">${t('Шлях')}</span><div class="status-pill" id="arc-resolved">…</div></div>`}
          <button class="btn" data-action="arc-scan">${icon('search')}${t('Знайти всі PSARC')}</button>
        </div>
        <div id="arc-found"></div>
        <div class="row" style="justify-content:space-between">
          <div class="row">${seg('arcMode', [['extract', t('Розпакувати')], ['repack', t('Запакувати із замінами')]], 'extract')}
            ${mode === 'extract' ? check('arcTexOnly', t('Лише текстури')) : ''}</div>
          <span class="small">${mode === 'extract' ? t('Файли витягуються без перекодування; окрема папка для кожної гри.') : t('Заміняться лише змінені ресурси, решта — з оригіналу. Невідомі файли блокують пакування.')}</span>
        </div>
        ${mode === 'repack' ? pathField(t('Файли змін (папка з тими самими шляхами, що в PSARC)'), 'arcFolder', { kind: 'folder' }) : ''}
      </section>
      <div class="split">
        <section class="card flush grow" style="display:flex;flex-direction:column">
          <div class="table-tools">
            <label class="search">${icon('search', 15, '#8E897C')}<input id="arc-filter" placeholder="${t('Фільтр за шляхом')}" value="${esc(ui('arcFilter', ''))}" spellcheck="false"></label>
            <button class="btn sm" data-action="arc-list" data-busy-lock>${icon('archive', 15)}${t('Переглянути склад')}</button>
          </div>
          <div class="tall" id="arc-table"></div>
          <div class="table-foot"><span class="grow" id="arc-count">${t('Склад архіву ще не прочитано')}</span></div>
        </section>
        <section class="card side" id="arc-side"></section>
      </div>
      <div class="actions"><span class="note mono">${t('Результати:')} ${esc(join(outputDir(), game().dir))}</span>
        <button class="btn primary" data-action="arc-run" data-busy-lock>${icon(mode === 'extract' ? 'download' : 'upload')}${mode === 'extract' ? (ui('arcTexOnly', false) ? t('Витягти текстури') : t('Розпакувати архів')) : t('Запакувати із замінами')}</button></div>
    </div>`;
  },
  mount() {
    tables.arc = new VTable($('#arc-table'), {
      columns: [{ label: t('Шлях усередині PSARC'), width: 'minmax(0,1fr)', get: r => r.name, cls: 'm', title: true },
        { label: t('Розмір'), width: '110px', get: r => fmtBytes(r.bytes), right: true }, { label: t('Тип'), width: '120px', get: r => r.kind }],
      empty: t('Натисни «Переглянути склад», щоб прочитати список файлів'),
      onSelect: r => { S.arc.sel = r; this.side(); },
    });
    $('#arc-filter').addEventListener('input', e => { setUi('arcFilter', e.target.value); this.filter(); });
    this.filter(); this.side(); this.resolve(); this.found();
  },
  on: { arcKind() { S.arc.rows = []; rerender(); }, arcMode: () => rerender(), arcTexOnly() { rerender(); }, arcFile() { S.arc.rows = []; SCREENS.archives.filter(); } },
  async resolve() {
    const el = $('#arc-resolved'); if (!el || !S.ready) return;
    const r = await safeCall('resolveArchive', { location: gameDir(), game: game().id, kind: ui('arcKind', 'core.psarc') });
    if (!r || !$('#arc-resolved')) return;
    S.arc.resolved = r;
    el.className = 'status-pill ' + (r.error ? 'bad' : 'ok'); el.title = r.error || r.path;
    el.innerHTML = `${icon(r.error ? 'warn' : 'check', 16, r.error ? '#E8915F' : '#79BFAE')}<span class="mono">${esc(r.error ? t('Не знайдено: ') + r.path : r.path)}</span>`;
  },
  found() {
    const f = S.arc.found;
    setHTML('arc-found', f && Object.keys(f).length ? `<div class="chips">${Object.entries(f).map(([label, p]) => `<button class="chip-toggle" aria-pressed="${ui('arcKind') === 'file' && ui('arcFile') === p}" data-action="arc-use" data-path="${esc(p)}">${esc(label)}</button>`).join('')}</div>` : '');
  },
  filter() {
    if (!tables.arc) return;
    const q = ui('arcFilter', '').toLowerCase().trim(), tex = ui('arcTexOnly', false) && ui('arcMode', 'extract') === 'extract';
    S.arc.view = S.arc.rows.filter(r => (!q || r.name.toLowerCase().includes(q)) && (!tex || r.texture));
    tables.arc.setRows(S.arc.view);
    $('#arc-count').textContent = S.arc.rows.length ? `${t('Показано')} ${fmtInt(S.arc.view.length)} ${t('з')} ${fmtInt(S.arc.total)} ${t('· текстурних кандидатів')} ${fmtInt(S.arc.textures)} · ${base(S.arc.archive)}` : t('Склад архіву ще не прочитано');
    S.arc.sel = null; this.side();
  },
  side() {
    const r = S.arc.sel;
    setHTML('arc-side', `<div class="eyebrow">${t('ВИБРАНИЙ РЕСУРС')}</div>
      ${r ? `<div class="mono" style="font-size:13px;overflow-wrap:anywhere">${esc(r.name)}</div>
      <dl class="dl"><dt>${t('Розмір')}</dt><dd>${fmtBytes(r.bytes)}</dd><dt>${t('Тип')}</dt><dd>${esc(r.kind)}</dd><dt>${t('Індекс')}</dt><dd class="mono">${r.index}</dd></dl>` : t('<div class="small">Вибери файл у списку.</div>')}
      <button class="btn" data-action="arc-one" data-busy-lock ${r ? '' : 'disabled data-busy-lock="off"'}>${icon('download')}${t('Витягти вибраний файл')}</button>
      <button class="btn ghost" data-action="arc-all" data-busy-lock>${icon('archive')}${t('Витягти всі файли')}</button>
      <div class="callout plain">${icon('info', 16, '#9A9486')}<span>${t('«Витягти всі» ігнорує фільтр текстур. Не кожен .PNG у грі справді є PNG.')}</span></div>`);
  },
};
async function archivePath() {
  if (ui('arcKind', 'core.psarc') === 'file') {
    const f = ui('arcFile', '');
    if (!f) throw new Error(t('Вибери файл .psarc'));
    return f;
  }
  const r = await call('resolveArchive', { location: gameDir(), game: game().id, kind: ui('arcKind', 'core.psarc') });
  if (r.error) throw new Error(r.error);
  return r.path;
}
ACTIONS['arc-scan'] = async () => {
  const r = await safeCall('scanPsarc', { location: gameDir(), game: game().id }, t('Пошук PSARC'));
  if (!r) return;
  S.arc.found = r.archives; log('ok', `${t('Знайдено PSARC:')} ${Object.keys(r.archives).length}`);
  SCREENS.archives.found();
};
ACTIONS['arc-use'] = el => { setUi('arcKind', 'file'); setUi('arcFile', el.dataset.path); S.arc.rows = []; rerender(); };
ACTIONS['arc-list'] = async () => {
  let path; try { path = await archivePath(); } catch (e) { return fail(t('Архів'), e); }
  const r = await runJob('archive.list', { path, game: game().id }, t('Читання складу ') + base(path));
  if (!r) return;
  Object.assign(S.arc, { rows: r.rows || [], total: r.total, textures: r.textures, archive: r.archive });
  SCREENS.archives.filter();
};
ACTIONS['arc-one'] = async () => {
  const r0 = S.arc.sel; if (!r0) return;
  let path; try { path = await archivePath(); } catch (e) { return fail(t('Архів'), e); }
  const r = await runJob('archive.extractOne', { path, game: game().id, output: outputDir(), name: r0.name }, t('Витягування ') + base(r0.name));
  if (r) toast(t('Готово'), r.message, 'ok');
};
ACTIONS['arc-all'] = async () => {
  let path; try { path = await archivePath(); } catch (e) { return fail(t('Архів'), e); }
  const r = await runJob('archive.extractAll', { path, game: game().id, output: outputDir() }, t('Витягування всього ') + base(path));
  if (r) alertBox(t('Архів розпаковано'), r.message || '', { output: r.output, kind: 'ok' });
};
ACTIONS['arc-run'] = async () => {
  let path; try { path = await archivePath(); } catch (e) { return fail(t('Архів'), e); }
  const mode = ui('arcMode', 'extract');
  if (mode === 'repack' && !ui('arcFolder', '')) return toast(t('Вкажи папку зі змінами'), '', 'err');
  const r = await runJob('archive.run', { path, game: game().id, output: outputDir(), mode, folder: ui('arcFolder', ''), texturesOnly: ui('arcTexOnly', false) },
    (mode === 'extract' ? t('Розпакування ') : t('Пакування ')) + base(path));
  if (r) alertBox(mode === 'extract' ? t('Розпаковано') : t('Запаковано'), r.message || '', { output: r.output, kind: 'ok' });
};

// ================================================================ ТЕКСТУРИ PS3
const PAK_LAYOUTS = [['morton', t('Morton (PS3 BC-блоки) — рекомендовано')], ['linear', t('Лінійна (без swizzle)')], ['compare', t('Порівняти (обидва)')]];
const SIGN_RE = /(sign|label|logo|title|letter|intro|font|poster|decal|text)/i;
SCREENS.pak = {
  title: t('Текстури PS3'),
  render() {
    return `<div class="screen">
      ${head(t('РЕСУРСИ · UNCHARTED 1 (PS3)'), t('Текстури PS3'), t('Перегляд і витягування текстур із PAK, лише читання. Профіль 0xA79: 0x47/0x48 = BC1, 0x53 = BC5. Тут переважно зменшені mip до 64×64.'))}
      <div class="split">
        <section class="card side">
          <div class="eyebrow">${t('АРХІВИ .PAK')}</div>
          <ul class="file-list" id="pak-sources"></ul>
          <div class="row"><button class="btn sm" data-action="pak-add">${t('+ Додати PAK…')}</button><button class="btn sm ghost danger" data-action="pak-remove">${t('Вилучити')}</button></div>
          <label class="field"><span class="k-label">${t('Розкладка BC')}</span><select class="select" data-bind="pakLayout">${PAK_LAYOUTS.map(([v, l]) => `<option value="${v}" ${ui('pakLayout', 'morton') === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          ${check('pakRam', t('Зберігати повні RAM/VRAM-дампи'))}
          <span class="small">${t('значно більше місця на диску')}</span>
          <button class="btn" data-action="pak-export-all" data-busy-lock>${icon('download')}${t('Витягти всі архіви')}</button>
        </section>
        <section class="card flush grow" style="display:flex;flex-direction:column">
          <div class="table-tools">
            <label class="search">${icon('search', 15, '#8E897C')}<input id="pak-filter" placeholder="${t('Пошук ресурсу')}" value="${esc(ui('pakFilter', ''))}" spellcheck="false"></label>
            <button class="chip-toggle" aria-pressed="${ui('pakSigns', false)}" data-action="pak-signs">${t('Лише написи')}</button>
            <span class="small mono" id="pak-count"></span>
          </div>
          <div class="tall" id="pak-table"></div>
        </section>
        <section class="card side" id="pak-preview"></section>
      </div>
    </div>`;
  },
  mount() {
    tables.pak = new VTable($('#pak-table'), {
      columns: [{ label: t('Ресурс'), width: 'minmax(0,1fr)', get: r => r.resource, cls: 'm', title: true }, { label: t('Розмір'), width: '100px', get: r => `${r.width}×${r.height}`, cls: 'm' }, { label: t('Формат'), width: '90px', get: r => r.compression }],
      empty: t('Додай PAK і вибери його у списку зліва'),
      onSelect: r => { S.pak.sel = r; this.preview(); },
    });
    $('#pak-filter').addEventListener('input', e => { setUi('pakFilter', e.target.value); this.filter(); });
    this.sources(); this.filter(); this.preview();
  },
  on: { pakLayout() { SCREENS.pak.preview(); } },
  sources() {
    const list = ui('pakSources', []), cur = ui('pakCurrent', '');
    setHTML('pak-sources', list.length ? list.map(p => `<li><button class="file-item" style="width:100%;text-align:left;${p === cur ? 'border-color:rgba(212,166,87,.65);background:rgba(212,166,87,.1)' : ''}" data-action="pak-open" data-path="${esc(p)}" title="${esc(p)}">
      ${icon('archive', 16, p === cur ? '#D4A657' : '#8E897C')}<span class="n" style="flex:1;overflow:hidden;text-overflow:ellipsis">${esc(base(p))}</span></button></li>`).join('') : t('<li class="empty">Немає доданих PAK</li>'));
  },
  filter() {
    if (!tables.pak) return;
    const q = ui('pakFilter', '').toLowerCase().trim(), signs = ui('pakSigns', false);
    S.pak.view = S.pak.rows.map((r, i) => Object.assign(r, { _i: i })).filter(r => (!q || r.resource.toLowerCase().includes(q)) && (!signs || SIGN_RE.test(r.resource)));
    tables.pak.setRows(S.pak.view);
    $('#pak-count').textContent = S.pak.rows.length ? `${fmtInt(S.pak.view.length)} / ${fmtInt(S.pak.rows.length)}` : '';
  },
  async preview() {
    const r = S.pak.sel;
    setHTML('pak-preview', `<div class="eyebrow">${t('ПРЕВ’Ю')}</div><div class="preview-box" id="pak-img"><div class="note">${r ? t('Завантаження…') : t('Вибери текстуру')}</div></div>
      <div class="mono" style="font-size:12.5px;overflow-wrap:anywhere">${r ? esc(r.resource) : ''}</div><div class="small" id="pak-details"></div>
      <button class="btn" data-action="pak-export-one" data-busy-lock ${r ? '' : 'disabled data-busy-lock="off"'}>${icon('download')}${t('Витягти вибрану')}</button>`);
    if (!r) return;
    const token = (this._token = (this._token || 0) + 1);
    const res = await safeCall('pak.preview', { source: S.pak.snap, index: r._i, layout: ui('pakLayout', 'morton') }, t('Прев’ю PS3'));
    if (token !== this._token || !res) return;
    const box = $('#pak-img'); if (!box) return;
    box.innerHTML = res.error ? `<div class="note">${esc(res.error)}</div>` : `<img class="pixel" src="${res.image}" alt="">`;
    setHTML('pak-details', esc(res.details || ''));
  },
};
ACTIONS['pak-add'] = async () => {
  const files = await pick('file', { filter: 'pak', multi: true, title: 'PS3 PAK' });
  if (!files || !files.length) return;
  const list = Array.from(new Set([...ui('pakSources', []), ...files]));
  setUi('pakSources', list); SCREENS.pak.sources();
  if (!ui('pakCurrent', '') || !list.includes(ui('pakCurrent'))) ACTIONS['pak-open']({ dataset: { path: files[0] } });
};
ACTIONS['pak-remove'] = () => {
  const cur = ui('pakCurrent', ''); if (!cur) return;
  setUi('pakSources', ui('pakSources', []).filter(p => p !== cur)); setUi('pakCurrent', '');
  S.pak.rows = []; S.pak.sel = null; SCREENS.pak.sources(); SCREENS.pak.filter(); SCREENS.pak.preview();
};
ACTIONS['pak-open'] = async el => {
  const path = el.dataset.path;
  setUi('pakCurrent', path); SCREENS.pak.sources();
  const r = await runJob('pak.inspect', { source: path }, t('Читання ') + base(path));
  if (!r) return;
  S.pak.rows = r.pak_rows || []; S.pak.snap = r.pak_source; S.pak.sel = null;
  SCREENS.pak.filter(); SCREENS.pak.preview();
};
ACTIONS['pak-signs'] = el => { const v = !ui('pakSigns', false); setUi('pakSigns', v); el.setAttribute('aria-pressed', v); SCREENS.pak.filter(); };
ACTIONS['pak-export-all'] = async () => {
  const paths = ui('pakSources', []); if (!paths.length) return toast(t('Додай PAK'), '', 'err');
  const layout = ui('pakLayout', 'morton') === 'compare' ? 'morton' : ui('pakLayout', 'morton');
  const r = await runJob('pak.exportAll', { paths, output: outputDir(), ram: ui('pakRam', false), layout }, t('Експорт текстур PS3'));
  if (r) alertBox(t('Текстури PS3 витягнуто'), r.message || '', { output: r.output, kind: 'ok' });
};
ACTIONS['pak-export-one'] = async () => {
  const row = S.pak.sel; if (!row) return;
  const layout = ui('pakLayout', 'morton') === 'compare' ? 'morton' : ui('pakLayout', 'morton');
  const r = await runJob('pak.exportOne', { source: S.pak.snap, output: outputDir(), name: row.resource, layout }, t('Експорт ') + base(row.resource));
  if (r) toast(t('Готово'), r.message, 'ok');
};

// ================================================================ ТЕКСТУРИ PS4
const TEX_FORMATS = [['both', 'PNG + DDS'], ['png', t('лише PNG')], ['dds', t('лише DDS')]];
const C = { dict: 0, src: 1, w: 2, h: 3, fmt: 4, size: 5, mips: 6, id: 7, text: 8, type: 9 };
SCREENS.tstrm = {
  title: t('Текстури PS4'),
  render() {
    const tab = ui('texTab', 'catalog');
    return `<div class="screen">
      <div class="screen-head"><div class="titles"><div class="eyebrow">${t('РЕСУРСИ · PS4 TSTRM')}</div><h1>${t('Текстури PS4')}</h1>${ORNAMENT}</div>
        <ol class="pipeline"><li class="p">PAK</li><li class="a">→</li><li class="p">PNG / DDS</li><li class="a">→</li><li class="p hl">${t('правка')}</li><li class="a">→</li><li class="p">${t('назад у PAK')}</li><li class="a">→</li><li class="p">${t('перевірка')}</li></ol></div>
      <section class="card tight"><div class="row"><span class="k-label">${t('Додані PAK:')}</span><span class="chips" id="tex-sources"></span>
        <button class="btn sm dashed" data-action="tex-add">${t('+ Додати PAK…')}</button><button class="btn sm ghost" data-action="tex-add-folder">${t('Усі PAK із теки…')}</button>
        <span class="small" id="tex-note"></span></div></section>
      <div role="tablist" class="seg sm" style="align-self:flex-start">
        <button role="tab" aria-selected="${tab === 'catalog'}" data-action="tex-tab" data-val="catalog">${t('Каталог текстур')}</button>
        <button role="tab" aria-selected="${tab === 'diag'}" data-action="tex-tab" data-val="diag">${t('Архіви та діагностика')}</button></div>
      ${tab === 'catalog' ? this.catalogHTML() : this.diagHTML()}
    </div>`;
  },
  catalogHTML() {
    return `<div class="split">
        <section class="card flush grow" style="display:flex;flex-direction:column">
          <div class="table-tools">
            <label class="search">${icon('search', 15, '#8E897C')}<input id="tex-filter" placeholder="${t('Шлях, ID або формат')}" value="${esc(ui('texFilter', ''))}" spellcheck="false"></label>
            <select class="select sm" id="tex-scope" style="max-width:220px"></select>
            <button class="chip-toggle" aria-pressed="${ui('texSigns', false)}" data-action="tex-flag" data-key="texSigns">${t('Написи / таблички')}</button>
            <button class="chip-toggle" aria-pressed="${ui('texChanged', false)}" data-action="tex-flag" data-key="texChanged">${t('Лише змінені')}</button>
          </div>
          <div class="tall" id="tex-table"></div>
          <div class="table-foot"><span class="grow" id="tex-count"></span>
            <button class="btn sm ghost" data-action="tex-save-list">${t('Зберегти список')}</button>
            <button class="btn sm ghost" data-action="tex-index" data-busy-lock>${t('Індексувати (CSV)')}</button></div>
        </section>
        <section class="card side" id="tex-side"></section>
      </div>
      <div class="grid2">
        <section class="card">
          <div class="card-head"><h2>${t('Витягти з PAK')}</h2></div>
          <div class="field"><span class="k-label">${t('Формат')}</span>${seg('texFormat', TEX_FORMATS, 'both')}</div>
          <div class="field"><span class="k-label">${t('Що витягати')}</span><div class="seg" role="radiogroup" data-seg="texScope">
            <button role="radio" data-val="sel" aria-checked="${ui('texScope', 'sel') === 'sel'}" id="tex-scope-sel">${t('Вибране / знайдене')}</button>
            <button role="radio" data-val="all" aria-checked="${ui('texScope', 'sel') === 'all'}">${t('Усе з доданих PAK')}</button></div></div>
          <div class="callout">${icon('info', 16, '#D4A657')}<span>${t('PNG перевертаються вертикально, щоб текст читався; DDS — як у PAK. ID із 16 символів має лишатися в назві файлу.')}</span></div>
          <div class="actions"><button class="btn primary" data-action="tex-extract" data-busy-lock>${icon('download')}${t('Витягти з PAK')}</button></div>
        </section>
        <section class="card">
          <div class="card-head"><h2>${t('Назад у PAK')}</h2><span class="small">${t('Копії →')} ${esc(base(outputDir()))}/PS4_TSTRM_MOD</span></div>
          <div class="field"><span class="k-label">${t('Якість')}</span>${seg('texFast', [['0', t('Звичайна')], ['1', t('Швидка')]], '0')}</div>
          <div class="row">${check('texFresh', t('Свіжа копія'))}${check('texInplace', t('В оригінальні PAK (.orig)'), false, 'warn')}${check('texResize', t('Інший розмір · експеримент'), false, 'warn')}</div>
          <div class="actions">
            <button class="btn ghost" data-action="tex-inject-files" data-busy-lock>${t('Вибрати PNG/DDS…')}</button>
            <button class="btn ghost" data-action="tex-verify" data-busy-lock>${icon('shield')}${t('Перевірити PAK…')}</button>
            <button class="btn primary" data-action="tex-inject" data-busy-lock>${icon('upload')}<span id="tex-inject-label">${t('Вставити змінені')}</span></button></div>
        </section>
      </div>`;
  },
  diagHTML() {
    return `<div class="grid2">
      <section class="card">
        <div class="card-head"><h2>${t('Каталог')}</h2></div>
        ${pathField(t('Словник TextureDictionaries.csv'), 'texDict', { filter: 'csv', value: ui('texDict', (S.defaults && S.defaults.dictionary) || ''), hint: t('Без словника каталог будується із заголовків доданих PAK.') })}
        <div class="actions"><button class="btn" data-action="tex-reload">${t('Перечитати каталог')}</button></div>
        <div class="small" id="tex-cat-info"></div>
      </section>
      <section class="card">
        <div class="card-head"><h2>${t('Діагностика')}</h2></div>
        <p class="small" style="margin:0">${t('Звіт про заголовки потоків, профілі та відповідність словнику — для пошуку причин, якщо PAK не відкривається або текстура не знаходиться.')}</p>
        <div class="row"><button class="btn" data-action="tex-probe">${t('Заголовки PAK')}</button>
          <button class="btn" data-action="tex-diag" data-busy-lock>${icon('search')}${t('Діагностичний звіт')}</button>
          <button class="btn ghost" data-action="tex-verify" data-busy-lock>${icon('shield')}${t('Перевірити PAK…')}</button>
          <button class="btn ghost" data-action="open-path" data-path="${esc(join(outputDir(), 'PS4_TSTRM_READY'))}">${icon('folder')}PS4_TSTRM_READY</button></div>
        <pre class="mono small" id="tex-probe" style="white-space:pre-wrap;margin:0;max-height:300px;overflow:auto">${esc(S.tex.probe || '')}</pre>
      </section></div>`;
  },
  async mount() {
    this.sourcesUI();
    if (ui('texTab', 'catalog') === 'catalog') {
      tables.tex = new VTable($('#tex-table'), {
        multi: true, rowHeight: 32,
        columns: [{ label: t('Архів'), width: '150px', get: r => r[C.dict], title: true },
          { label: t('Шлях текстури'), width: 'minmax(0,1fr)', get: r => r[C.src], cls: 'm', title: true },
          { label: t('Розмір'), width: '96px', get: r => `${r[C.w]}×${r[C.h]}`, cls: 'm' },
          { label: t('Формат'), width: '92px', get: r => r[C.fmt] },
          { label: 'Mip', width: '58px', get: r => r[C.mips], right: true },
          { label: t('Стан'), width: '96px', html: true, get: r => stateBadge(r[C.id]) }],
        rowClass: r => (S.tex.loaded.has(r[C.id]) ? '' : 'absent'),
        empty: t('Додай *-tstrm.pak або вкажи TextureDictionaries.csv'),
        onSelect: (r, sel) => { this.side(r); this.scopeLabel(sel.length); },
        onOpen: r => { const st = S.tex.states[r[C.id]]; if (st && st[1]) api.openPath(st[1]); },
      });
      $('#tex-filter').addEventListener('input', e => { setUi('texFilter', e.target.value); clearTimeout(this._ft); this._ft = setTimeout(() => this.filter(), 120); });
      $('#tex-scope').addEventListener('change', e => { setUi('texSrc', e.target.value); this.filter(); });
      this.side(null);
    } else {
      this.catInfo();
    }
    if (!S.tex.restored && S.ready) {
      S.tex.restored = true;
      const saved = ui('texSources', []);
      if (saved.length) { const r = await safeCall('tstrm.add', { paths: saved }, t('Додавання PAK')); if (r) this.applySources(r, true); }
      await this.reloadCatalog();
    } else this.filter();
    this.refreshStates();
  },
  sourcesUI() {
    setHTML('tex-sources', S.tex.sources.length ? S.tex.sources.map(p => `<span class="chip" title="${esc(p)}">${esc(base(p))}<button data-action="tex-remove" data-path="${esc(p)}" aria-label="${t('Вилучити')}">×</button></span>`).join('') : t('<span class="small">ще немає</span>'));
    setHTML('tex-note', S.tex.dictNear && !ui('texDict', '') ? `${t('Поруч знайдено словник:')} <button class="btn sm ghost" data-action="tex-use-dict">${esc(base(S.tex.dictNear))}</button>` : '');
  },
  applySources(r, quiet) {
    S.tex.sources = r.sources; setUi('texSources', r.sources);
    S.tex.dictNear = r.dictionary_near || S.tex.dictNear;
    (r.errors || []).forEach(e => log('err', e));
    if (!quiet) log('ok', `${t('PAK додано:')} ${r.added ?? 0} ${t('· текстур у доданих PAK:')} ${fmtInt(r.textures)}`);
    this.sourcesUI();
  },
  async reloadCatalog() {
    const dictionary = ui('texDict', (S.defaults && S.defaults.dictionary) || '');
    const r = await safeCall('tstrm.catalog', { dictionary }, t('Каталог текстур'));
    if (!r) return;
    S.tex.rows = r.rows; S.tex.loaded = new Set(r.loaded); S.tex.error = r.error;
    if (r.error) log('warn', r.error);
    const dicts = Array.from(new Set(r.rows.map(x => x[C.dict]))).sort();
    const sel = $('#tex-scope');
    if (sel) {
      const cur = ui('texSrc', 'loaded');
      sel.innerHTML = `<option value="loaded">${t('Лише в доданих PAK')}</option><option value="all">${t('Усі архіви')}</option>` + dicts.slice(0, 400).map(d => `<option value="d:${esc(d)}">${esc(d)}</option>`).join('');
      sel.value = [...sel.options].some(o => o.value === cur) ? cur : 'loaded';
    }
    this.filter(); this.catInfo();
  },
  catInfo() {
    setHTML('tex-cat-info', S.tex.rows.length ? `${t('У каталозі')} ${fmtInt(S.tex.rows.length)} ${t('текстур; у доданих PAK —')} ${fmtInt(S.tex.loaded.size)}.${S.tex.error ? '<br>' + esc(S.tex.error) : ''}` : esc(S.tex.error || t('Каталог порожній.')));
  },
  filter() {
    const tbl = tables.tex; if (!tbl || !$('#tex-table')) return;
    const q = ui('texFilter', '').toLowerCase().trim(), signs = ui('texSigns', false), changed = ui('texChanged', false), src = ui('texSrc', 'loaded');
    const dict = src.startsWith('d:') ? src.slice(2) : null;
    const view = [];
    S.tex.rows.forEach((r, i) => {
      if (src === 'loaded' && !S.tex.loaded.has(r[C.id])) return;
      if (dict && r[C.dict] !== dict) return;
      if (signs && !r[C.text]) return;
      if (changed && !(S.tex.states[r[C.id]] && S.tex.states[r[C.id]][0] === 'змінено')) return;
      if (q && !(r[C.src].toLowerCase().includes(q) || String(r[C.id]).toLowerCase().includes(q) || String(r[C.fmt]).toLowerCase().includes(q))) return;
      r._i = i; view.push(r);
    });
    S.tex.view = view;
    tbl.setEmpty(S.tex.rows.length ? t('Нічого не знайдено за фільтром') : t('Додай *-tstrm.pak або вкажи TextureDictionaries.csv'));
    tbl.setRows(view);
    const dictName = base(ui('texDict', (S.defaults && S.defaults.dictionary) || ''));
    $('#tex-count').textContent = `${t('Знайдено')} ${fmtInt(view.length)} ${t('з')} ${fmtInt(S.tex.rows.length)}${dictName ? t(' · словник ') + dictName : t(' · каталог із PAK')}`;
    this.scopeLabel(0); this.side(null);
  },
  scopeLabel(n) {
    const b = $('#tex-scope-sel'); if (b) b.textContent = n ? `${t('Вибране (')}${fmtInt(n)})` : `${t('Знайдене (')}${fmtInt(S.tex.view.length)})`;
    const l = $('#tex-inject-label'); if (l) l.textContent = `${t('Вставити змінені (')}${S.tex.modified})`;
  },
  async refreshStates() {
    const r = await safeCall('tstrm.states', { output: outputDir() });
    if (!r) return;
    S.tex.states = r.states; S.tex.modified = r.modified;
    if (tables.tex && $('#tex-table')) { tables.tex.paint(); this.scopeLabel(tables.tex.sel.size); }
  },
  async side(r) {
    const box = $('#tex-side'); if (!box) return;
    if (!r) { box.innerHTML = `<div class="eyebrow">${t('ПРЕВ’Ю З PAK')}</div><div class="preview-box"><div class="note">${t('Вибери текстуру в каталозі.')}<br><span class="small">Shift/${MOD()}${t('клік — кілька рядків')}</span></div></div>`; return; }
    const st = S.tex.states[r[C.id]];
    box.innerHTML = `<div class="row" style="justify-content:space-between"><span class="eyebrow">${t('ПРЕВ’Ю З PAK')}</span><span class="small">${t('менший mip')}</span></div>
      <div class="preview-box" id="tex-img"><div class="note">${t('Завантаження…')}</div></div>
      <div><div class="mono" style="font-size:12.5px;overflow-wrap:anywhere">${esc(base(r[C.src]))}</div><div class="small mono">ID ${esc(r[C.id])}</div></div>
      <dl class="dl"><dt>${t('Розмір')}</dt><dd>${r[C.w]}×${r[C.h]}</dd><dt>${t('Формат')}</dt><dd>${esc(r[C.fmt])} · ${r[C.mips]} mip</dd><dt>${t('Байтів')}</dt><dd>${fmtInt(r[C.size])}</dd><dt>${t('Стан')}</dt><dd>${stateBadge(r[C.id])}</dd></dl>
      <div class="row"><button class="btn sm" data-action="tex-open" ${st && st[1] ? '' : 'disabled'}>${t('Відкрити')} ${st && /dds$/i.test(st[1]) ? 'DDS' : 'PNG'}</button>
        <button class="btn sm ghost" data-action="tex-copy">${icon('copy', 14)}${t('Копіювати шлях')}</button></div>`;
    box.dataset.id = r[C.id]; box.dataset.src = r[C.src];
    const token = (this._pt = (this._pt || 0) + 1);
    clearTimeout(this._pd);
    this._pd = setTimeout(async () => {
      const res = await call('tstrm.preview', { id: r[C.id] }).catch(e => ({ error: e.message }));
      if (token !== this._pt) return;
      const img = $('#tex-img'); if (!img) return;
      img.innerHTML = res.error ? `<div class="note">${esc(res.error)}</div>` : `<img src="${res.image}" alt="">`;
    }, 120);
  },
};
function stateBadge(id) {
  const st = S.tex.states[id];
  if (st) return `<span class="badge ${st[0] === 'змінено' ? 'changed' : st[0].toLowerCase()}">${esc(t(st[0]))}</span>`;
  return S.tex.loaded.has(id) ? t('<span class="small">у PAK</span>') : '<span class="small">—</span>';
}
ACTIONS['tex-tab'] = el => { setUi('texTab', el.dataset.val); rerender(); };
ACTIONS['tex-flag'] = el => { const k = el.dataset.key, v = !ui(k, false); setUi(k, v); el.setAttribute('aria-pressed', v); SCREENS.tstrm.filter(); };
ACTIONS['tex-add'] = async () => {
  const files = await pick('file', { filter: 'pak', multi: true, title: t('Оригінальні *-tstrm.pak') });
  if (!files || !files.length) return;
  const r = await safeCall('tstrm.add', { paths: files }, t('Додавання PAK'));
  if (r) { SCREENS.tstrm.applySources(r); await SCREENS.tstrm.reloadCatalog(); }
};
ACTIONS['tex-add-folder'] = async () => {
  const folder = await pick('folder', { title: t('Тека з *-tstrm.pak') });
  if (!folder) return;
  const r = await safeCall('tstrm.addFolder', { folder }, t('Пошук PAK у теці'));
  if (r) { SCREENS.tstrm.applySources(r); log('info', `${t('У теці знайдено потоків PS4:')} ${r.scanned}`); await SCREENS.tstrm.reloadCatalog(); }
};
ACTIONS['tex-remove'] = async el => {
  const r = await safeCall('tstrm.remove', { paths: [el.dataset.path] });
  if (r) { SCREENS.tstrm.applySources(r, true); await SCREENS.tstrm.reloadCatalog(); }
};
ACTIONS['tex-use-dict'] = async () => { setUi('texDict', S.tex.dictNear); SCREENS.tstrm.sourcesUI(); await SCREENS.tstrm.reloadCatalog(); };
ACTIONS['tex-reload'] = () => SCREENS.tstrm.reloadCatalog();
ACTIONS['tex-open'] = () => { const id = $('#tex-side').dataset.id, st = S.tex.states[id]; if (st && st[1]) api.openPath(st[1]); };
ACTIONS['tex-copy'] = () => { const box = $('#tex-side'), st = S.tex.states[box.dataset.id]; api.copy(st && st[1] ? st[1] : box.dataset.src); toast(t('Шлях скопійовано'), st && st[1] ? st[1] : box.dataset.src); };
ACTIONS['tex-save-list'] = async () => {
  if (!S.tex.view.length) return toast(t('Список порожній'), '', 'err');
  const sel = tables.tex.selected();
  const rows = sel.length ? sel : S.tex.view;
  const target = await pick('save', { filter: 'csv', title: t('Зберегти список текстур'), defaultPath: join(outputDir(), 'texture_list.csv') });
  if (!target) return;
  const r = await safeCall('tstrm.saveManifest', { indices: rows.map(x => x._i), target }, t('Збереження списку'));
  if (r) toast(t('Список збережено'), `${r.saved} ${t('рядків →')} ${r.target}`, 'ok');
};
ACTIONS['tex-index'] = async () => {
  if (!S.tex.sources.length) return toast(t('Додай PAK'), '', 'err');
  const r = await runJob('tstrm.index', { output: outputDir() }, t('Індексування PAK у CSV'));
  if (r) toast(t('Індекс готовий'), r.message || r.output || '', 'ok');
};
ACTIONS['tex-extract'] = async () => {
  if (!S.tex.sources.length) return toast(t('Додай оригінальні *-tstrm.pak'), '', 'err');
  const f = ui('texFormat', 'both');
  let ids = null;
  if (ui('texScope', 'sel') === 'sel') {
    const sel = tables.tex ? tables.tex.selected() : [];
    ids = (sel.length ? sel : S.tex.view).map(r => r[C.id]).filter(id => id && S.tex.loaded.has(id));
    if (!ids.length) return toast(t('Немає що витягати'), t('Серед вибраних/знайдених немає текстур із доданих PAK.'), 'err');
  }
  const r = await runJob('tstrm.extract', { output: outputDir(), ids, png: f !== 'dds', dds: f !== 'png' }, `${t('Витягування')} ${ids ? fmtInt(ids.length) : t('всіх')} ${t('текстур')}`);
  if (!r) return;
  await SCREENS.tstrm.refreshStates();
  alertBox(t('Текстури витягнуто'), r.message || '', { output: r.output || join(outputDir(), 'PS4_TSTRM_READY'), kind: 'ok' });
};
async function texInject(files) {
  const inplace = ui('texInplace', false);
  const ok = await confirmBox(t('Вставити в PAK?'), `${t('Файлів:')} ${files.length}\n` + (inplace ? t('Запис ПРЯМО в оригінальні PAK (поруч буде створено копію .orig).') : `${t('Нові копії PAK →')} ${join(outputDir(), 'PS4_TSTRM_MOD')}`), { ok: t('Вставити'), danger: inplace });
  if (!ok) return;
  const r = await runJob('tstrm.inject', { output: outputDir(), files, inplace, fast: ui('texFast', '0') === '1', resize: ui('texResize', false), fresh: ui('texFresh', false) }, t('Вставлення текстур у PAK'));
  if (!r) return;
  await SCREENS.tstrm.refreshStates();
  alertBox(t('Текстури вставлено'), (r.message || '') + t('\n\nПеревір PAK кнопкою «Перевірити PAK…» перед копіюванням у гру.'), { output: r.output, kind: 'ok' });
}
ACTIONS['tex-inject'] = async () => {
  const r = await safeCall('tstrm.modified', { output: outputDir() });
  if (!r) return;
  if (!r.files.length) return toast(t('Змінених файлів немає'), t('Відредагуй витягнуті PNG/DDS у PS4_TSTRM_READY або вибери файли вручну.'), 'err');
  texInject(r.files);
};
ACTIONS['tex-inject-files'] = async () => {
  const files = await pick('file', { filter: 'image', multi: true, title: t('PNG / DDS з ID у назві') });
  if (files && files.length) texInject(files);
};
ACTIONS['tex-verify'] = async () => {
  const path = await pick('file', { filter: 'pak', title: t('Зібраний PAK для перевірки'), defaultPath: join(outputDir(), 'PS4_TSTRM_MOD') });
  if (!path) return;
  const r = await runJob('tstrm.verify', { path }, t('Перевірка ') + base(path));
  if (r) alertBox(r.ok ? t('PAK пройшов перевірку') : t('У PAK є проблеми'), r.message || '', { kind: r.ok ? 'ok' : 'err', output: path });
};
ACTIONS['tex-probe'] = async () => {
  if (!S.tex.sources.length) return toast(t('Додай PAK'), '', 'err');
  const r = await safeCall('tstrm.probe', {}, t('Заголовки PAK'));
  if (r) { S.tex.probe = r.lines.join('\n'); setHTML('tex-probe', esc(S.tex.probe)); }
};
ACTIONS['tex-diag'] = async () => {
  if (!S.tex.sources.length) return toast(t('Додай PAK'), '', 'err');
  const r = await runJob('tstrm.diagnostic', { output: outputDir(), dictionary: ui('texDict', (S.defaults && S.defaults.dictionary) || '') }, t('Діагностика TSTRM'));
  if (r) alertBox(t('Діагностичний звіт'), r.message || JSON.stringify(r, null, 1).slice(0, 2000), { output: r.output, kind: 'ok' });
};
SCREENS.tstrm.on = { texDict() { SCREENS.tstrm.reloadCatalog(); }, texScope() {}, texFormat() {} };

// ================================================================ GOLDEN ABYSS
const GA_KEYS = ['txt', 'ttf', 'bold', 'font_dir', 'game_root', 'output', 'target'];
const gaVal = k => (ui('ga', {})[k] !== undefined ? ui('ga', {})[k] : (S.ga.values && S.ga.values[k]) || '');
const gaValues = () => Object.fromEntries(GA_KEYS.map(k => [k, gaVal(k)]));
SCREENS.abyss = {
  title: t('Переклад і встановлення'),
  render() {
    const f = (label, key, opt = {}) => pathField(label, 'ga.' + key, Object.assign({ value: gaVal(key) }, opt));
    return `<div class="screen">
      ${head('PS VITA · PROJECT NATIV', 'Golden Abyss', t('Редагований all_text.txt перечитується при кожному запуску. Патч збирається з чистих файлів гри, шрифти генеруються автоматично.'))}
      ${S.ga.error ? `<div class="callout warn">${icon('warn', 16, '#E8915F')}<span>${esc(S.ga.error)}</span></div>` : ''}
      <div class="grid2">
        <section class="card strong">
          <div id="ga-stats"></div>
          <div class="actions" style="justify-content:flex-start">
            <button class="btn primary xl" data-action="ga-oneclick" data-busy-lock>${icon('play', 18)}${t('Зібрати й встановити')}</button>
            <button class="btn lg" data-action="ga-run" data-mode="check" data-busy-lock>${icon('check')}${t('Перевірити TXT')}</button>
          </div>
          <div class="row">
            <button class="btn" data-action="ga-run" data-mode="build" data-busy-lock>${icon('archive')}${t('Лише зібрати патч')}</button>
            <button class="btn" data-action="ga-run" data-mode="release" data-busy-lock ${S.ga.release ? '' : t('disabled data-busy-lock="off" title="Потрібен ga_nativ_delta.py у games/golden_abyss"')}>${icon('gift')}${t('Реліз для гравців (.zip)')}</button>
            <button class="btn danger" data-action="ga-run" data-mode="restore" data-busy-lock>${icon('undo')}${t('Відновити оригінал')}</button>
          </div>
          <div class="callout plain">${icon('info', 16, '#9A9486')}<span>${t('Перед встановленням закрий гру та Project Nativ. Оригінальний gamedata.bin зберігається як резервна копія.')}${S.ga.release ? t(' «Реліз» створює ZIP з інсталятором <b>Встановити українізатор.exe</b>, який сам знаходить гру в Nativ.') : ''}</span></div>
        </section>
        <section class="card">
          <div class="card-head"><h2>${t('Файли локалізації')}</h2><button class="btn sm ghost" data-action="ga-open-txt">${t('Відкрити TXT')}</button></div>
          ${f(t('Переклад TXT'), 'txt', { filter: 'txt' })}
          ${f(t('Шрифт TTF'), 'ttf', { filter: 'font' })}
          <label class="field" style="width:260px"><span class="k-label">${t('Товщина шрифту')}</span><input class="input" data-bind="ga.bold" value="${esc(gaVal('bold'))}"><span class="small">${t('px · 0 — оригінал · 0.25 — рекомендовано')}</span></label>
          <details ${ui('gaAdvanced', false) ? 'open' : ''} id="ga-adv"><summary class="k-label" style="cursor:pointer;color:var(--brass-text)">${t('Додаткові налаштування')}</summary>
            <div style="display:flex;flex-direction:column;gap:14px;margin-top:14px">
              ${f(t('Шрифти гри (EN)'), 'font_dir', { kind: 'folder' })}
              ${f(t('Чиста гра'), 'game_root', { kind: 'folder' })}
              ${f(t('Тека збірки'), 'output', { kind: 'folder' })}
              ${f(t('gamedata.bin у Nativ'), 'target', { filter: 'bin', extra: t('<button class="btn" data-action="ga-find">Знайти</button>') })}
              <div class="small mono" id="ga-lib"></div>
            </div></details>
        </section>
      </div>
    </div>`;
  },
  async mount() {
    $('#ga-adv').addEventListener('toggle', e => setUi('gaAdvanced', e.target.open));
    if (!S.ga.values && S.ready) {
      try {
        const r = await call('ga.defaults', { output: outputDir() });
        S.ga.values = r.values; S.ga.candidates = r.candidates; S.ga.library = r.library; S.ga.release = r.release; S.ga.error = '';
        return rerender();
      } catch (e) { S.ga.error = e.message; S.ga.values = {}; return rerender(); }
    }
    setHTML('ga-lib', S.ga.library ? t('Бібліотека Nativ: ') + esc(S.ga.library) + (S.ga.candidates.length ? ` ${t('· знайдено:')} ${S.ga.candidates.length}` : t(' · gamedata.bin не знайдено')) : '');
    this.analyze();
  },
  on: { 'ga.txt'() { SCREENS.abyss.analyze(); } },
  async analyze() {
    const txt = gaVal('txt');
    const st = txt ? await call('ga.analyze', { txt }).catch(e => ({ error: e.message })) : { error: t('Вкажи all_text.txt') };
    S.ga.stats = st;
    const total = st.translatable || st.records || 0, done = st.translated || 0;
    const pct = total ? Math.floor(1000 * done / total) / 10 : 0;
    setHTML('ga-stats', st.error ? `<div class="callout warn">${icon('warn', 16, '#E8915F')}<span>${esc(st.error)}</span></div>` : `
      <div class="row" style="align-items:flex-end;gap:16px"><div class="big-num" style="font-size:64px">${String(pct).replace('.', ',')}%</div>
        <div style="padding-bottom:6px"><div style="font-weight:600">${t('готовності перекладу')}</div><div class="small">${fmtInt(done)} ${t('з')} ${fmtInt(total)} ${t('рядків')}</div></div></div>
      <div class="bar"><div style="width:${pct}%"></div></div>
      <dl class="dl" style="grid-template-columns:repeat(3,auto 1fr)"><dt>${t('Перекладено')}</dt><dd>${fmtInt(done)}</dd><dt>${t('Залишилося')}</dt><dd>${fmtInt(Math.max(0, total - done))}</dd>
        <dt>${t('Готові BSP')}</dt><dd>${st.bsp_complete != null ? `${fmtInt(st.bsp_complete)} ${t('з')} ${fmtInt(st.bsp_total)}` : fmtInt(st.bsp_count)}</dd></dl>`);
  },
};
ACTIONS['ga-open-txt'] = () => { const p = gaVal('txt'); if (p) api.openPath(p); };
ACTIONS['ga-find'] = async () => {
  const r = await safeCall('ga.find', {}, t('Пошук gamedata.bin'));
  if (!r) return;
  S.ga.candidates = r.candidates; S.ga.library = r.library;
  let target = r.candidates.length === 1 ? r.candidates[0] : r.candidates.length ? await chooseBox(t('Кілька копій гри'), t('Вибери gamedata.bin, у який встановлювати:'), r.candidates) : null;
  if (!r.candidates.length) toast(t('gamedata.bin не знайдено'), t('Бібліотека Nativ: ') + r.library, 'err');
  if (target) { setUi('ga', Object.assign({}, ui('ga', {}), { target })); rerender(); }
};
async function gaTarget(required) {
  let target = gaVal('target');
  if (target) return target;
  const r = await safeCall('ga.find', {}, t('Пошук gamedata.bin'));
  const c = r ? r.candidates : [];
  if (c.length === 1) target = c[0];
  else if (c.length > 1) target = await chooseBox(t('Кілька копій гри'), t('Вибери gamedata.bin, у який встановлювати:'), c);
  if (target) { setUi('ga', Object.assign({}, ui('ga', {}), { target })); return target; }
  if (required) toast(t('Вкажи gamedata.bin'), t('У бібліотеці Project Nativ гру не знайдено — вибери файл у «Додаткових налаштуваннях».'), 'err');
  return '';
}
async function gaJob(mode, target) {
  const LABEL = { check: t('Перевірка TXT'), build: t('Збірка патча Golden Abyss'), release: t('Створення релізу Golden Abyss'), install: t('Збірка й встановлення в Nativ'), restore: t('Відновлення оригіналу') };
  const r = await runJob('ga', { mode, values: gaValues(), target }, LABEL[mode]);
  if (!r) return;
  if (r.ga) { S.ga.stats = Object.assign({}, S.ga.stats, r.ga); }
  if (mode !== 'restore') SCREENS.abyss.analyze();
  alertBox(LABEL[mode], r.message || '', { output: r.output, kind: 'ok' });
}
ACTIONS['ga-run'] = async el => {
  const mode = el.dataset.mode;
  if (mode === 'restore') {
    const target = await gaTarget(true); if (!target) return;
    if (!await confirmBox(t('Відновити оригінал?'), `${t('Українізатор буде знято з:\n')}${target}${t('\n\nГра та Project Nativ мають бути закриті.')}`, { ok: t('Відновити'), danger: true })) return;
    return gaJob('restore', target);
  }
  if (!gaVal('txt')) return toast(t('Вкажи all_text.txt'), '', 'err');
  const target = mode === 'release' ? await gaTarget(false) : gaVal('target');
  gaJob(mode, target);
};
ACTIONS['ga-oneclick'] = async () => {
  if (!gaVal('txt')) return toast(t('Вкажи all_text.txt'), '', 'err');
  const st = await call('ga.analyze', { txt: gaVal('txt') }).catch(e => fail(t('Перевірка TXT'), e));
  if (!st) return;
  const target = await gaTarget(false);
  if (!target) {
    if (await confirmBox(t('gamedata.bin не знайдено'), t('У бібліотеці Project Nativ гру не знайдено. Зібрати лише патч (PATCH_FILES + HG2), без встановлення?'), { ok: t('Лише зібрати') })) gaJob('build', '');
    return;
  }
  if (!await confirmBox(t('Встановити українізатор?'), `${fmtInt(st.translated)} ${t('перекладених рядків ·')} ${fmtInt(st.bsp_count)} ${t('BSP\n\nКуди:')} ${target}${t('\n\nГра та Project Nativ мають бути закриті. Поточний файл буде збережено як резервну копію.')}`, { ok: t('Зібрати й встановити') })) return;
  gaJob('install', target);
};
