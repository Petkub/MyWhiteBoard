// MyWhiteBoard desktop app (Electron main process).
//
//  - serves the web app from disk on a private origin  mwb://app/  (no server,
//    no port); index.html is tagged <html data-app="local"> -> LOCAL_APP, so
//    the quiz feature is hidden, exactly like the old local build
//  - fully offline: https:// requests whose URL is in vendor/manifest.json
//    (CDN libs + fonts snapshotted by vendor.mjs) are answered from disk
//  - notebooks are mirrored as real files: ~/Documents/MyWhiteBoard/*.whiteboard
//    (renderer pushes records via IPC; deleted ones go to .trash/)
//  - open files from the desktop: argv / second instance / File > Open
//  - native polish: app menu, window state, native export save dialogs

const { app, BrowserWindow, Menu, dialog, ipcMain, net, protocol, session, shell } = require('electron');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');

const SCHEME = 'mwb';
const ORIGIN = `${SCHEME}://app`;
const WEB_ROOT = app.isPackaged ? path.join(__dirname, 'web') : path.resolve(__dirname, '..');
const VENDOR = path.join(__dirname, 'vendor');
const OPENABLE = /\.(whiteboard|json|pdf|png|jpe?g|webp|gif|bmp|svg)$/i;

app.setName('MyWhiteBoard');
// test/dev overrides: isolated profile + notebooks folder
if (process.env.MWB_USER_DATA) app.setPath('userData', process.env.MWB_USER_DATA);
const DEBUG = !!process.env.MWB_DEBUG;
protocol.registerSchemesAsPrivileged([{
  scheme: SCHEME,
  privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true, codeCache: true },
}]);

// ---------- small persisted settings (window bounds, last export dir) ----------
const SETTINGS = path.join(app.getPath('userData'), 'desktop-settings.json');
let settings = {};
try { settings = JSON.parse(fs.readFileSync(SETTINGS, 'utf8')); } catch { /* first run */ }
const saveSettings = () => { try { fs.writeFileSync(SETTINGS, JSON.stringify(settings, null, 1)); } catch { /* ignore */ } };

// ---------- static files ----------
const MIME = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript',
  '.css': 'text/css', '.json': 'application/json', '.webmanifest': 'application/manifest+json',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
  '.gif': 'image/gif', '.webp': 'image/webp', '.ico': 'image/x-icon',
  '.woff2': 'font/woff2', '.woff': 'font/woff', '.ttf': 'font/ttf',
};

async function serveApp(request) {
  const { pathname } = new URL(request.url);
  const rel = decodeURIComponent(pathname === '/' ? '/index.html' : pathname);
  const file = path.normalize(path.join(WEB_ROOT, rel));
  if (!file.startsWith(WEB_ROOT + path.sep)) return new Response('forbidden', { status: 403 });
  try {
    let body = await fsp.readFile(file);
    if (rel === '/index.html') body = Buffer.from(body.toString('utf8').replace('<html', '<html data-app="local"'));
    return new Response(body, {
      headers: { 'Content-Type': MIME[path.extname(file).toLowerCase()] || 'application/octet-stream', 'Cache-Control': 'no-cache' },
    });
  } catch {
    return new Response('not found', { status: 404 });
  }
}

let vendorManifest = {};
try { vendorManifest = JSON.parse(fs.readFileSync(path.join(VENDOR, 'manifest.json'), 'utf8')); } catch { /* not vendored: online only */ }

async function serveHttps(request) {
  const hit = vendorManifest[request.url];
  if (hit) {
    if (DEBUG) console.log('[vendor]', request.url);
    try {
      const body = await fsp.readFile(path.join(VENDOR, 'files', hit.file));
      return new Response(body, { headers: { 'Content-Type': hit.type, 'Access-Control-Allow-Origin': '*' } });
    } catch { /* fall through to network */ }
  }
  return net.fetch(request, { bypassCustomProtocolHandlers: true });
}

// ---------- notebooks as files: ~/Documents/MyWhiteBoard ----------
const NB_DIR = process.env.MWB_NOTEBOOKS_DIR || path.join(app.getPath('documents'), 'MyWhiteBoard');
const TRASH = path.join(NB_DIR, '.trash');
const INDEX = path.join(NB_DIR, '.index.json');
// index: { notebooks: { id: { file, updated, title } }, folders: [...] }
let index = { notebooks: {}, folders: [] };
let writeChain = Promise.resolve(); // serialize all file writes (rename/collision safety)
const queue = (fn) => (writeChain = writeChain.then(fn, fn));

const safeTitle = (s) => (String(s || 'Untitled').replace(/[\\/:*?"<>|\x00-\x1f]+/g, '_').trim().slice(0, 80) || 'Untitled');

async function writeAtomic(file, data) {
  const tmp = file + '.tmp-' + process.pid;
  await fsp.writeFile(tmp, data);
  await fsp.rename(tmp, file);
}
const saveIndex = () => writeAtomic(INDEX, JSON.stringify(index));

async function loadIndex() {
  await fsp.mkdir(NB_DIR, { recursive: true });
  try { index = { notebooks: {}, folders: [], ...JSON.parse(await fsp.readFile(INDEX, 'utf8')) }; } catch { /* fresh */ }
  // drop entries whose file vanished; pick up .whiteboard files dropped in by hand
  const names = new Set((await fsp.readdir(NB_DIR)).filter((n) => /\.whiteboard$/i.test(n)));
  for (const [id, e] of Object.entries(index.notebooks)) if (!names.has(e.file)) delete index.notebooks[id];
  const known = new Set(Object.values(index.notebooks).map((e) => e.file));
  for (const name of names) {
    if (known.has(name)) continue;
    try {
      const doc = JSON.parse(await fsp.readFile(path.join(NB_DIR, name), 'utf8'));
      const nb = doc.notebook || doc;
      if (nb && nb.id && nb.pages && !index.notebooks[nb.id]) {
        index.notebooks[nb.id] = { file: name, updated: nb.updated || 0, title: nb.title || '' };
      }
    } catch { /* not ours / corrupt: leave it alone */ }
  }
  await saveIndex();
}

// "<title>.whiteboard", or "<title> (2).whiteboard"… when another notebook
// (or a foreign file) already has that name
function freeName(base, id) {
  const own = index.notebooks[id]?.file;
  const taken = new Set(Object.entries(index.notebooks).filter(([k]) => k !== id).map(([, e]) => e.file));
  for (let n = 1; ; n++) {
    const name = n === 1 ? `${base}.whiteboard` : `${base} (${n}).whiteboard`;
    if (taken.has(name)) continue;
    if (name !== own && fs.existsSync(path.join(NB_DIR, name))) continue;
    return name;
  }
}

function saveNotebookFile(nb) {
  return queue(async () => {
    const prev = index.notebooks[nb.id];
    const base = safeTitle(nb.title);
    const keep = prev && prev.file.replace(/( \(\d+\))?\.whiteboard$/i, '') === base;
    const name = keep ? prev.file : freeName(base, nb.id);
    await writeAtomic(path.join(NB_DIR, name), JSON.stringify({ format: 'mywhiteboard/v1', exported: Date.now(), notebook: nb }));
    if (prev && prev.file !== name) await fsp.rm(path.join(NB_DIR, prev.file), { force: true }); // renamed
    index.notebooks[nb.id] = { file: name, updated: nb.updated || Date.now(), title: nb.title || '' };
    await saveIndex();
  });
}

function trashNotebookFile(id) {
  return queue(async () => {
    const e = index.notebooks[id];
    if (!e) return;
    await fsp.mkdir(TRASH, { recursive: true });
    const t = new Date(), z = (n) => String(n).padStart(2, '0');
    const stamp = `${t.getFullYear()}-${z(t.getMonth() + 1)}-${z(t.getDate())} ${z(t.getHours())}.${z(t.getMinutes())}.${z(t.getSeconds())}`;
    await fsp.rename(path.join(NB_DIR, e.file), path.join(TRASH, e.file.replace(/\.whiteboard$/i, ` ${stamp}.whiteboard`))).catch(() => {});
    delete index.notebooks[id];
    await saveIndex();
  });
}

async function readNotebookFile(id) {
  const e = index.notebooks[id];
  if (!e) return null;
  const doc = JSON.parse(await fsp.readFile(path.join(NB_DIR, e.file), 'utf8'));
  return doc.notebook || doc;
}

ipcMain.handle('nb:list', () => Object.entries(index.notebooks).map(([id, e]) => ({ id, ...e })));
ipcMain.handle('nb:read', (_e, id) => readNotebookFile(id));
ipcMain.handle('nb:save', (_e, nb) => saveNotebookFile(nb));
ipcMain.handle('nb:trash', (_e, id) => trashNotebookFile(id));
ipcMain.handle('nb:folders', (_e, folders) => queue(async () => { index.folders = folders || []; await saveIndex(); }));
ipcMain.handle('nb:get-folders', () => index.folders || []);
ipcMain.handle('nb:dir', () => NB_DIR);

// ---------- open files (argv, second instance, File > Open, drops handled in renderer) ----------
let win = null;
let rendererReady = false;
const pendingOpen = [];

async function openPaths(paths) {
  for (const p of paths) {
    try {
      const data = await fsp.readFile(p);
      const msg = { name: path.basename(p), path: p, data: new Uint8Array(data) };
      if (rendererReady && win) win.webContents.send('file:open', msg); else pendingOpen.push(msg);
    } catch (err) {
      dialog.showErrorBox('Could not open file', `${p}\n\n${err.message}`);
    }
  }
}

const filesFromArgv = (argv) => argv
  .slice(app.isPackaged ? 1 : 2)
  .filter((a) => !a.startsWith('-') && OPENABLE.test(a))
  .map((a) => path.resolve(a))
  .filter((a) => fs.existsSync(a));

async function openDialog() {
  const r = await dialog.showOpenDialog(win, {
    title: 'Open notebook or import file',
    defaultPath: settings.lastOpenDir || NB_DIR,
    properties: ['openFile', 'multiSelections'],
    filters: [
      { name: 'Notebooks, PDFs and images', extensions: ['whiteboard', 'json', 'pdf', 'png', 'jpg', 'jpeg', 'webp', 'gif'] },
      { name: 'All files', extensions: ['*'] },
    ],
  });
  if (r.canceled || !r.filePaths.length) return;
  settings.lastOpenDir = path.dirname(r.filePaths[0]); saveSettings();
  openPaths(r.filePaths);
}

ipcMain.on('app:ready', () => {
  rendererReady = true;
  for (const msg of pendingOpen.splice(0)) win.webContents.send('file:open', msg);
});

// ---------- menu ----------
const send = (action) => () => win && win.webContents.send('menu', action);

function buildMenu() {
  const template = [
    { label: '&File', submenu: [
      { label: 'New Notebook…', accelerator: 'CmdOrCtrl+N', click: send('new-notebook') },
      { label: 'Open…', accelerator: 'CmdOrCtrl+O', click: openDialog },
      { label: 'Import PDF / Image into Notebook…', accelerator: 'CmdOrCtrl+I', click: send('import-pages') },
      { type: 'separator' },
      { label: 'Save Now', accelerator: 'CmdOrCtrl+S', click: send('save') },
      { label: 'Export', submenu: [
        { label: 'Page as PNG…', accelerator: 'CmdOrCtrl+Shift+P', click: send('export-png') },
        { label: 'Notebook as PDF…', accelerator: 'CmdOrCtrl+Shift+E', click: send('export-pdf') },
        { label: 'Notebook as .whiteboard…', click: send('export-json') },
      ] },
      { type: 'separator' },
      { label: 'Show Notebooks Folder', click: () => shell.openPath(NB_DIR) },
      { type: 'separator' },
      { role: 'quit', accelerator: 'CmdOrCtrl+Q' },
    ] },
    { label: '&View', submenu: [
      { label: 'Library', accelerator: 'CmdOrCtrl+Shift+L', click: send('library') },
      { label: 'Toggle Dark Theme', accelerator: 'CmdOrCtrl+Shift+D', click: send('toggle-theme') },
      { type: 'separator' },
      { role: 'togglefullscreen', accelerator: 'F11' },
      { type: 'separator' },
      { role: 'reload', accelerator: 'CmdOrCtrl+R' },
      { role: 'toggleDevTools', accelerator: 'CmdOrCtrl+Shift+I' },
    ] },
    { label: '&Help', submenu: [
      { label: 'About MyWhiteBoard', click: () => dialog.showMessageBox(win, {
        type: 'info', title: 'About MyWhiteBoard',
        message: `MyWhiteBoard ${app.getVersion()}`,
        detail: `Handwriting notebooks — desktop app.\nElectron ${process.versions.electron} · Chromium ${process.versions.chrome}\n\nNotebooks folder:\n${NB_DIR}`,
      }) },
    ] },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

// ---------- window ----------
function createWindow() {
  const b = settings.bounds || {};
  win = new BrowserWindow({
    width: b.width || 1280, height: b.height || 860, x: b.x, y: b.y,
    minWidth: 640, minHeight: 480,
    title: 'MyWhiteBoard',
    icon: path.join(__dirname, 'icon.png'),
    backgroundColor: '#efe9dc',
    autoHideMenuBar: true, // Alt shows the menu; shortcuts always work
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true, sandbox: true, nodeIntegration: false, spellcheck: false,
      backgroundThrottling: false, // PDF import/export keep going while minimized
    },
  });
  if (settings.maximized) win.maximize();
  win.once('ready-to-show', () => win.show());

  const remember = () => {
    if (win.isDestroyed()) return;
    settings.maximized = win.isMaximized();
    if (!settings.maximized && !win.isFullScreen()) settings.bounds = win.getBounds();
  };
  win.on('resize', remember); win.on('move', remember);

  // stay inside the app; real links open in the system browser
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (e, url) => {
    if (!url.startsWith(ORIGIN + '/')) { e.preventDefault(); if (/^https?:/.test(url)) shell.openExternal(url); }
  });

  // closing: let the renderer flush autosave + file mirror first (max 5s)
  let flushed = false;
  win.on('close', (e) => {
    saveSettings();
    if (flushed || !rendererReady) return;
    e.preventDefault();
    const done = () => { if (flushed) return; flushed = true; if (!win.isDestroyed()) win.close(); };
    ipcMain.once('app:flushed', done);
    setTimeout(done, 5000);
    win.webContents.send('app:flush');
  });
  win.on('closed', () => { win = null; rendererReady = false; });
  win.webContents.on('did-start-navigation', (_e, _url, isInPlace, isMainFrame) => {
    if (isMainFrame && !isInPlace) rendererReady = false; // reload: wait for app:ready again
  });

  win.loadURL(ORIGIN + '/#lib');
}

// exports (PNG/PDF/.whiteboard are <a download> blobs) -> native save dialog
function wireDownloads(ses) {
  ses.on('will-download', (_e, item) => {
    item.setSaveDialogOptions({
      title: 'Export',
      defaultPath: path.join(settings.lastExportDir || app.getPath('documents'), item.getFilename()),
    });
    item.once('done', (_ev, state) => {
      if (state === 'completed') { settings.lastExportDir = path.dirname(item.getSavePath()); saveSettings(); }
    });
  });
}

// ---------- boot ----------
if (!app.requestSingleInstanceLock()) {
  app.quit(); // the running instance gets our argv via 'second-instance'
} else {
  app.on('second-instance', (_e, argv) => {
    if (win) { if (win.isMinimized()) win.restore(); win.focus(); }
    openPaths(filesFromArgv(argv));
  });

  app.whenReady().then(async () => {
    await loadIndex();
    protocol.handle(SCHEME, serveApp);
    protocol.handle('https', serveHttps);
    wireDownloads(session.defaultSession);
    buildMenu();
    createWindow();
    openPaths(filesFromArgv(process.argv));
  });

  app.on('window-all-closed', () => app.quit());
  // don't exit mid-write
  let writesDone = false;
  app.on('will-quit', (e) => {
    if (writesDone) return;
    e.preventDefault();
    writeChain.finally(() => { writesDone = true; app.quit(); });
  });
}
