'use strict';
// Uncharted Studio — головний процес Electron.
// Запускає Python-міст (bridge/studio_bridge.py), який викликає ті самі функції Studio,
// що й старе вікно tkinter. Тут немає логіки локалізації — лише вікно, діалоги та IPC.
const { app, BrowserWindow, ipcMain, dialog, shell, clipboard, nativeTheme } = require('electron');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');
const readline = require('readline');

const IS_MAC = process.platform === 'darwin';
const IS_WIN = process.platform === 'win32';
let win = null;
let bridge = null;
let bridgeReady = null;
let pending = new Map();
let nextId = 1;
let busy = false;
let quitting = false;

// ------------------------------------------------------------- settings
const settingsFile = () => path.join(app.getPath('userData'), 'settings.json');
function loadSettings() {
  try { return JSON.parse(fs.readFileSync(settingsFile(), 'utf8')); } catch { return {}; }
}
function saveSettings(values) {
  fs.mkdirSync(path.dirname(settingsFile()), { recursive: true });
  const tmp = settingsFile() + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(values, null, 2), 'utf8');
  fs.renameSync(tmp, settingsFile());
}
let settings = {};

function isStudioDir(dir) {
  try {
    if (!dir || !fs.statSync(dir).isDirectory()) return false;
    const names = fs.readdirSync(dir);
    return names.some(n => /^Uncharted_Studio_Collection.*\.py$/.test(n)) && names.includes('nd_tstrm_tex.py');
  } catch { return false; }
}
const appRoot = () => (app.isPackaged ? path.dirname(process.execPath) : __dirname);
function bundledPython() {
  const exe = path.join(appRoot(), 'python', IS_WIN ? 'python.exe' : path.join('bin', 'python3'));
  return fs.existsSync(exe) ? exe : '';
}
function findStudioDir() {
  const here = appRoot();
  const candidates = [settings.studioDir, process.env.UNCHARTED_STUDIO_DIR,
    path.join(here, 'studio'), path.resolve(here, '..'), path.resolve(here, '..', 'Uncharted Studio'),
    path.resolve(here, '..', 'Uncharted'), path.resolve(here, '..', 'Uncharted_Studio_Redesign_src')];
  return candidates.find(isStudioDir) || '';
}
function pythonCommand() {
  if (settings.python) return [settings.python, []];
  if (bundledPython()) return [bundledPython(), []];
  if (IS_WIN) return ['py', ['-3']];
  return ['python3', []];
}
function bridgeScript() {
  const inside = path.join(__dirname, 'bridge', 'studio_bridge.py');
  return inside.replace('app.asar' + path.sep, 'app.asar.unpacked' + path.sep);
}

// ------------------------------------------------------------- language
// uk → Ukrainian, anything else → English; an explicit choice in Settings wins over the Windows language.
function systemLang() {
  const list = [...(app.getPreferredSystemLanguages ? app.getPreferredSystemLanguages() : []), app.getSystemLocale ? app.getSystemLocale() : '', app.getLocale()];
  return /^uk/i.test(list.find(Boolean) || '') ? 'uk' : 'en';   // the Windows display language
}
const currentLang = () => (settings.lang === 'uk' || settings.lang === 'en' ? settings.lang : systemLang());
const MSG = {
  uk: {
    noStudio: 'Не знайдено теку Studio (Uncharted_Studio_Collection*.py + nd_tstrm_tex.py). Вкажи її в налаштуваннях.',
    noPython: (cmd, err) => `Не вдалося запустити Python (${cmd}): ${err}\nВстанови Python 3.9+ або вкажи шлях до python у налаштуваннях.`,
    exited: 'Python-бекенд завершився', restarted: 'Бекенд перезапущено', notRunning: 'Python-бекенд не запущено',
    busyTitle: 'Операція триває', busyMsg: 'Зараз виконується операція.', busyDetail: 'Якщо закрити вікно, файли результату можуть лишитися незавершеними.',
    wait: 'Зачекати', closeAnyway: 'Закрити все одно', empty: 'Шлях порожній', missing: 'Шлях не існує: ',
  },
  en: {
    noStudio: 'The Studio folder was not found (Uncharted_Studio_Collection*.py + nd_tstrm_tex.py). Set it in Settings.',
    noPython: (cmd, err) => `Could not start Python (${cmd}): ${err}\nInstall Python 3.9+ or set the path to python in Settings.`,
    exited: 'The Python backend exited', restarted: 'Backend restarted', notRunning: 'The Python backend is not running',
    busyTitle: 'Operation in progress', busyMsg: 'An operation is running.', busyDetail: 'If you close the window, the output files may be left unfinished.',
    wait: 'Wait', closeAnyway: 'Close anyway', empty: 'The path is empty', missing: 'The path does not exist: ',
  },
};
const M = () => MSG[currentLang()];

// --------------------------------------------------------------- bridge
function send(channel, payload) {
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload);
}
function startBridge() {
  stopBridge();
  const studioDir = findStudioDir();
  let readyResolve;
  bridgeReady = new Promise(r => { readyResolve = r; });
  if (!studioDir) {
    const info = { loaded: false, error: M().noStudio, studioDir: '' };
    readyResolve(info);
    send('bridge:ready', info);
    return;
  }
  let [cmd, args] = pythonCommand();
  const env = Object.assign({}, process.env, { PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' });
  const tryStart = (command, extra, fallback) => {
    const child = spawn(command, [...extra, '-u', bridgeScript(), '--studio', studioDir, '--lang', currentLang()], { cwd: studioDir, env, windowsHide: true });
    bridge = child;
    let started = false;
    child.on('error', err => {
      if (!started && fallback) { fallback(); return; }
      const info = { loaded: false, error: M().noPython(command, err.message), studioDir };
      readyResolve(info); send('bridge:ready', info);
    });
    child.on('spawn', () => { started = true; });
    const rl = readline.createInterface({ input: child.stdout, crlfDelay: Infinity });
    rl.on('line', line => {
      let msg;
      try { msg = JSON.parse(line); } catch { send('bridge:event', { event: 'log', text: line }); return; }
      if (msg.event === 'ready') { readyResolve(msg.info); send('bridge:ready', msg.info); return; }
      if (msg.event) {
        if (msg.event === 'job') busy = msg.state === 'start';
        send('bridge:event', msg);
        return;
      }
      const p = pending.get(msg.id);
      if (p) { pending.delete(msg.id); p(msg); }
    });
    const err = readline.createInterface({ input: child.stderr, crlfDelay: Infinity });
    err.on('line', line => { if (line.trim()) send('bridge:event', { event: 'log', text: line, stream: 'stderr' }); });
    child.on('exit', (code, signal) => {
      if (bridge !== child) return;
      bridge = null; busy = false;
      for (const [, p] of pending) p({ ok: false, error: M().exited });
      pending.clear();
      if (!quitting) send('bridge:exit', { code, signal });
    });
  };
  if (!settings.python && !bundledPython() && IS_WIN) tryStart('py', ['-3'], () => tryStart('python', [], null));
  else tryStart(cmd, args, null);
}
function stopBridge() {
  if (bridge) {
    const old = bridge; bridge = null;
    try { old.stdin.end(); } catch {}
    setTimeout(() => { try { old.kill(); } catch {} }, 600);
  }
  for (const [, p] of pending) p({ ok: false, error: M().restarted });
  pending.clear(); busy = false;
}
function call(method, params) {
  return new Promise(resolve => {
    if (!bridge) { resolve({ ok: false, error: M().notRunning }); return; }
    const id = nextId++;
    pending.set(id, resolve);
    try { bridge.stdin.write(JSON.stringify({ id, method, params: params || {} }) + '\n'); }
    catch (e) { pending.delete(id); resolve({ ok: false, error: e.message }); }
  });
}

// --------------------------------------------------------------- window
function createWindow() {
  const bounds = settings.bounds || {};
  win = new BrowserWindow({
    width: bounds.width || 1480, height: bounds.height || 940, x: bounds.x, y: bounds.y,
    minWidth: 1060, minHeight: 680, show: false, backgroundColor: '#11181B',
    title: 'Uncharted Studio',
    titleBarStyle: IS_MAC ? 'hiddenInset' : 'hidden',
    trafficLightPosition: { x: 16, y: 14 },
    titleBarOverlay: IS_MAC ? undefined : { color: '#0B1012', symbolColor: '#D4A657', height: 43 },
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, nodeIntegration: false, sandbox: true, spellcheck: false },
  });
  if (settings.maximized) win.maximize();
  win.loadFile(path.join(__dirname, 'renderer', 'index.html'));
  win.once('ready-to-show', () => win.show());
  win.webContents.setWindowOpenHandler(({ url }) => { if (/^https?:/.test(url)) shell.openExternal(url); return { action: 'deny' }; });
  win.webContents.on('will-navigate', e => e.preventDefault());
  win.on('close', e => {
    settings.bounds = win.getNormalBounds(); settings.maximized = win.isMaximized();
    try { saveSettings(settings); } catch {}
    if (busy && !quitting) {
      const choice = dialog.showMessageBoxSync(win, { type: 'warning', buttons: [M().wait, M().closeAnyway], defaultId: 0, cancelId: 0,
        title: M().busyTitle, message: M().busyMsg, detail: M().busyDetail });
      if (choice === 0) { e.preventDefault(); return; }
    }
    quitting = true;
  });
  if (process.argv.includes('--dev')) win.webContents.openDevTools({ mode: 'detach' });
}

// ------------------------------------------------------------------ IPC
ipcMain.on('app:lang', e => { e.returnValue = currentLang(); });
ipcMain.handle('app:set-lang', (_e, lang) => {
  settings.lang = lang === 'uk' || lang === 'en' ? lang : '';
  saveSettings(settings);
  startBridge();
  if (win && !win.isDestroyed()) win.webContents.reload();
  return currentLang();
});
ipcMain.handle('bridge:call', (_e, method, params) => call(method, params));
ipcMain.handle('bridge:info', () => bridgeReady);
ipcMain.handle('bridge:restart', () => { startBridge(); return bridgeReady; });
ipcMain.handle('settings:get', () => settings);
ipcMain.handle('settings:set', (_e, values) => {
  const restart = ('studioDir' in values && values.studioDir !== settings.studioDir) || ('python' in values && values.python !== settings.python);
  settings = Object.assign({}, settings, values);
  saveSettings(settings);
  return { restart };
});
ipcMain.handle('dialog:open', async (_e, o = {}) => {
  const props = [o.folder ? 'openDirectory' : 'openFile'];
  if (o.multi) props.push('multiSelections');
  if (o.folder) props.push('createDirectory');
  const r = await dialog.showOpenDialog(win, { title: o.title, defaultPath: o.defaultPath || undefined, filters: o.filters, properties: props });
  return r.canceled ? null : (o.multi ? r.filePaths : r.filePaths[0]);
});
ipcMain.handle('dialog:save', async (_e, o = {}) => {
  const r = await dialog.showSaveDialog(win, { title: o.title, defaultPath: o.defaultPath || undefined, filters: o.filters });
  return r.canceled ? null : r.filePath;
});
ipcMain.handle('shell:open', async (_e, target) => {
  if (!target) return M().empty;
  if (!fs.existsSync(target)) {
    const parent = path.dirname(target);
    if (fs.existsSync(parent)) return shell.openPath(parent);
    return M().missing + target;
  }
  return shell.openPath(target);
});
ipcMain.handle('shell:reveal', (_e, target) => { if (target && fs.existsSync(target)) shell.showItemInFolder(target); });
ipcMain.handle('fs:exists', (_e, target) => { try { return target ? (fs.statSync(target).isDirectory() ? 'dir' : 'file') : false; } catch { return false; } });
ipcMain.handle('clipboard:write', (_e, text) => { clipboard.writeText(String(text || '')); return true; });
ipcMain.handle('app:meta', () => ({ systemLang: systemLang(), lang: currentLang(), platform: process.platform, version: app.getVersion(), electron: process.versions.electron, studioDir: findStudioDir(), userData: app.getPath('userData') }));

// ------------------------------------------------------------ lifecycle
app.setName('Uncharted Studio');
nativeTheme.themeSource = 'dark';
if (!app.requestSingleInstanceLock()) app.quit();
app.on('second-instance', () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });
app.whenReady().then(() => {
  settings = loadSettings();
  startBridge();
  createWindow();
});
app.on('before-quit', () => { quitting = true; });
app.on('window-all-closed', () => { stopBridge(); app.quit(); });
