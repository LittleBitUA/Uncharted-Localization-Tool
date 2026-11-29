'use strict';
const { contextBridge, ipcRenderer } = require('electron');

const listeners = { event: new Set(), ready: new Set(), exit: new Set() };
ipcRenderer.on('bridge:event', (_e, m) => listeners.event.forEach(f => f(m)));
ipcRenderer.on('bridge:ready', (_e, m) => listeners.ready.forEach(f => f(m)));
ipcRenderer.on('bridge:exit', (_e, m) => listeners.exit.forEach(f => f(m)));
const sub = kind => fn => { listeners[kind].add(fn); return () => listeners[kind].delete(fn); };

contextBridge.exposeInMainWorld('studio', {
  lang: ipcRenderer.sendSync('app:lang'),
  setLang: lang => ipcRenderer.invoke('app:set-lang', lang),
  call: (method, params) => ipcRenderer.invoke('bridge:call', method, params),
  info: () => ipcRenderer.invoke('bridge:info'),
  restart: () => ipcRenderer.invoke('bridge:restart'),
  onEvent: sub('event'), onReady: sub('ready'), onExit: sub('exit'),
  settings: { get: () => ipcRenderer.invoke('settings:get'), set: v => ipcRenderer.invoke('settings:set', v) },
  openDialog: o => ipcRenderer.invoke('dialog:open', o),
  saveDialog: o => ipcRenderer.invoke('dialog:save', o),
  openPath: p => ipcRenderer.invoke('shell:open', p),
  reveal: p => ipcRenderer.invoke('shell:reveal', p),
  exists: p => ipcRenderer.invoke('fs:exists', p),
  copy: t => ipcRenderer.invoke('clipboard:write', t),
  meta: () => ipcRenderer.invoke('app:meta'),
});
