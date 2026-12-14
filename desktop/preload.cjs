// Bridge exposed to the web app as window.desktop (only exists in the
// desktop app — js/desktop/bridge.js checks for it; the web build ignores it).

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('desktop', {
  // notebook file mirror (~/Documents/MyWhiteBoard)
  listFiles: () => ipcRenderer.invoke('nb:list'),
  readFile: (id) => ipcRenderer.invoke('nb:read', id),
  saveFile: (nb) => ipcRenderer.invoke('nb:save', nb),
  trashFile: (id) => ipcRenderer.invoke('nb:trash', id),
  saveFolders: (folders) => ipcRenderer.invoke('nb:folders', folders),
  getFolders: () => ipcRenderer.invoke('nb:get-folders'),
  notebooksDir: () => ipcRenderer.invoke('nb:dir'),

  // main -> renderer
  onOpenFile: (cb) => ipcRenderer.on('file:open', (_e, f) => cb(f)),
  onMenu: (cb) => ipcRenderer.on('menu', (_e, action) => cb(action)),
  onFlush: (cb) => ipcRenderer.on('app:flush', async () => {
    try { await cb(); } finally { ipcRenderer.send('app:flushed'); }
  }),
  ready: () => ipcRenderer.send('app:ready'),
});
