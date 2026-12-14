// Desktop-app glue (Electron, desktop/preload.cjs exposes window.desktop).
// No-op on the web: initDesktop() returns immediately when window.desktop is
// missing, and nothing else in the app imports this module's internals.
//
//  - notebook files: every IndexedDB notebook is mirrored to
//    ~/Documents/MyWhiteBoard/<title>.whiteboard (debounced); deletes go to
//    .trash/. At boot, files whose notebook is missing from IndexedDB
//    (reinstall, new machine, file copied in) are restored.
//  - open files: double-click / "Open with" / File > Open / drag & drop.
//  - app menu actions (new, import, save, export, theme, library).

import { setMirror, getNotebook, putNotebook, allNotebookIds, allFolders, putFolder } from '../store/db.js';
import { state, toRecord } from '../state.js';
import { flush as flushSave } from '../store/autosave.js';
import { createNotebookFromPages } from '../library/library.js';
import { renderFileToPages, importFileAsPages } from '../import/pageImport.js';
import { insertImageFile } from '../ui/insert.js';
import { exportPagePNG } from '../export/png.js';
import { exportNotebookPDF } from '../export/pdf.js';
import { exportNotebookJSON } from '../export/json.js';
import { goEditor, goLibrary } from '../router.js';
import { modalAlert } from '../ui/modal.js';

const d = typeof window !== 'undefined' ? window.desktop : null;
const MIRROR_MS = 4000; // file writes trail autosave; whole-notebook JSON can be big
const uid = () => (crypto.randomUUID ? crypto.randomUUID() : 'id-' + Date.now());
const MIME = { pdf: 'application/pdf', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', gif: 'image/gif', bmp: 'image/bmp', svg: 'image/svg+xml' };
const extOf = (name) => (name.match(/\.([^.]+)$/) || [])[1]?.toLowerCase() || '';
const baseOf = (name) => name.replace(/\.[^.]+$/, '') || 'Imported';
const editorOpen = () => document.getElementById('editor').style.display !== 'none' && !!state.notebookId;

// ---------------- file mirror ----------------
const pending = new Map(); // id -> { nb, timer }
let foldersTimer = null;

function sendNotebook(id) {
  const p = pending.get(id);
  if (!p) return Promise.resolve();
  clearTimeout(p.timer);
  pending.delete(id);
  return d.saveFile(p.nb).catch((e) => console.error('[desktop] file save failed', e));
}

const mirror = {
  notebookSaved(nb) {
    const p = pending.get(nb.id);
    if (p) clearTimeout(p.timer);
    pending.set(nb.id, { nb, timer: setTimeout(() => sendNotebook(nb.id), MIRROR_MS) });
  },
  notebookDeleted(id) {
    const p = pending.get(id);
    if (p) { clearTimeout(p.timer); pending.delete(id); }
    d.trashFile(id).catch((e) => console.error('[desktop] trash failed', e));
  },
  foldersChanged() {
    clearTimeout(foldersTimer);
    foldersTimer = setTimeout(sendFolders, 500);
  },
};
const sendFolders = async () => { foldersTimer = null; await d.saveFolders(await allFolders()); };

async function flushAll() {
  const jobs = [...pending.keys()].map(sendNotebook);
  if (foldersTimer) { clearTimeout(foldersTimer); jobs.push(sendFolders()); }
  await Promise.all(jobs);
}

async function restoreAndSeed() {
  const [files, ids, folders] = await Promise.all([d.listFiles(), allNotebookIds(), d.getFolders()]);
  const have = new Set(ids);
  // files -> IndexedDB (missing notebooks only; IndexedDB stays the live copy)
  for (const f of files) {
    if (have.has(f.id)) continue;
    try {
      const nb = await d.readFile(f.id);
      if (nb && Array.isArray(nb.pages)) await putNotebook(nb);
    } catch (e) { console.warn('[desktop] could not restore', f.file, e); }
  }
  const haveFolders = new Set((await allFolders()).map((x) => x.id));
  for (const f of folders || []) if (f && f.id && !haveFolders.has(f.id)) await putFolder(f);
  setMirror(mirror); // from here on every save/delete reaches the files
  // IndexedDB -> files (notebooks that predate the mirror), in the background
  const onDisk = new Set(files.map((f) => f.id));
  (async () => {
    for (const id of ids) {
      if (onDisk.has(id)) continue;
      const nb = await getNotebook(id);
      if (nb) await d.saveFile(nb).catch(() => {});
    }
    await sendFolders();
  })();
}

// ---------------- toast (import / save status) ----------------
let toastEl = null, toastTimer = null;
function toast(text, ms = 0) {
  if (!toastEl) {
    toastEl = document.createElement('div');
    toastEl.style.cssText = 'position:fixed;left:50%;bottom:28px;translate:-50% 0;z-index:3000;'
      + 'padding:9px 16px;border-radius:10px;background:var(--ink);color:var(--paper);'
      + 'font:500 13px var(--font-ui);box-shadow:0 6px 24px rgba(0,0,0,.25);pointer-events:none;'
      + 'transition:opacity .2s;opacity:0';
    document.body.append(toastEl);
  }
  clearTimeout(toastTimer);
  toastEl.textContent = text;
  toastEl.style.opacity = '1';
  if (ms) toastTimer = setTimeout(() => { toastEl.style.opacity = '0'; }, ms);
}
const toastDone = (text) => toast(text, 2200);

// ---------------- opening files ----------------
async function openNotebookDoc(text, name) {
  const doc = JSON.parse(text);
  const nb = doc.notebook || doc;
  if (!nb || !Array.isArray(nb.pages)) throw new Error('not a .whiteboard notebook file');
  if (nb.id && await getNotebook(nb.id)) { goEditor(nb.id); return; } // already in the library
  const t = Date.now();
  const folders = new Set((await allFolders()).map((f) => f.id));
  const rec = {
    ...nb,
    id: nb.id || uid(),
    title: nb.title || baseOf(name),
    folderId: folders.has(nb.folderId) ? nb.folderId : null,
    tags: nb.tags || [], created: nb.created || t, updated: t, current: nb.current || 0,
  };
  await putNotebook(rec);
  goEditor(rec.id);
}

// mode 'open'  : File > Open / double-click / argv -> open or create a notebook
// mode 'drop'  : drag & drop -> inside the editor, images land on the page and
//                PDFs append pages; in the library everything opens/creates
async function handleFile(file, mode) {
  const ext = extOf(file.name);
  try {
    if (ext === 'whiteboard' || ext === 'json') {
      await openNotebookDoc(await file.text(), file.name);
    } else if (!MIME[ext]) {
      modalAlert({ title: 'Cannot open file', message: `${file.name}: unsupported file type.` });
    } else if (mode === 'drop' && editorOpen() && ext !== 'pdf') {
      await insertImageFile(file);
    } else if (mode === 'drop' && editorOpen()) {
      await importFileAsPages(file, toast);
      toastDone(`added pages from ${file.name}`);
    } else {
      toast(`importing ${file.name}…`);
      const pages = await renderFileToPages(file, toast);
      const nb = await createNotebookFromPages(baseOf(file.name), pages, null);
      goEditor(nb.id);
      toastDone(`opened ${file.name}`);
    }
  } catch (err) {
    toast('', 1);
    modalAlert({ title: 'Could not open file', message: `${file.name}: ${err.message}` });
  }
}

const fileFromMsg = ({ name, data }) => new File([data], name, { type: MIME[extOf(name)] || '' });

function wireDrop() {
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
  window.addEventListener('dragover', (e) => { if (hasFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; } });
  window.addEventListener('drop', async (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    for (const f of e.dataTransfer.files) await handleFile(f, 'drop');
  });
}

// ---------------- menu ----------------
function pickFile(accept) {
  return new Promise((resolve) => {
    const input = Object.assign(document.createElement('input'), { type: 'file', accept });
    input.addEventListener('change', () => resolve(input.files[0] || null), { once: true });
    input.click();
  });
}

const needNotebook = () => {
  if (editorOpen()) return true;
  modalAlert({ title: 'No notebook open', message: 'Open a notebook first.' });
  return false;
};

const ACTIONS = {
  'new-notebook': () => { goLibrary(); document.querySelector('#library .lib-new')?.click(); },
  'import-pages': async () => {
    if (!needNotebook()) return;
    const f = await pickFile('application/pdf,image/*');
    if (f) await handleFile(f, 'drop');
  },
  save: async () => {
    await flushSave(); await flushAll();
    toastDone(`saved · ${await d.notebooksDir()}`);
  },
  'export-png': () => { if (needNotebook()) exportPagePNG(state.pages[state.current], state.title, state.current + 1); },
  'export-pdf': async () => {
    if (!needNotebook()) return;
    await exportNotebookPDF(state.pages, state.title, toast);
    toastDone('PDF ready');
  },
  'export-json': () => { if (needNotebook()) exportNotebookJSON(toRecord()); },
  library: () => goLibrary(),
  'toggle-theme': () => document.querySelector('#library .lib-theme')?.click(),
};

// ---------------- entry ----------------
export async function initDesktop() {
  if (!d) return;
  document.documentElement.dataset.desktop = '1';
  try { await restoreAndSeed(); } catch (e) { console.error('[desktop] file mirror init failed', e); }
  wireDrop();
  d.onOpenFile((msg) => handleFile(fileFromMsg(msg), 'open'));
  d.onMenu((action) => ACTIONS[action]?.());
  d.onFlush(async () => { await flushSave(); await flushAll(); });
  d.ready(); // main delivers files queued from argv now
}
