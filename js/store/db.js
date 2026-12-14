// IndexedDB persistence (v2).
//   store 'notebooks' keyPath id: { id, title, folderId, tags[], created, updated, pages[], current }
//   store 'folders'   keyPath id: { id, name, parentId, created }

import { DB_NAME, DB_VERSION } from '../config.js';

let dbp = null;

// Optional write observer — the desktop app (js/desktop/bridge.js) mirrors
// notebooks to real files through it. null on the web: zero overhead.
let mirror = null;
export const setMirror = (m) => { mirror = m; };

function open() {
  if (dbp) return dbp;
  dbp = new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = (e) => {
      const db = req.result;
      if (!db.objectStoreNames.contains('notebooks')) {
        db.createObjectStore('notebooks', { keyPath: 'id' });
      }
      if (!db.objectStoreNames.contains('folders')) {
        db.createObjectStore('folders', { keyPath: 'id' });
      }
      if (!db.objectStoreNames.contains('quizzes')) {
        db.createObjectStore('quizzes', { keyPath: 'id' });
      }
      if (!db.objectStoreNames.contains('images')) {
        db.createObjectStore('images', { keyPath: 'id' }); // image collection
      }
      if (!db.objectStoreNames.contains('imgfolders')) {
        db.createObjectStore('imgfolders', { keyPath: 'id' }); // image-collection folders
      }
    };
    req.onsuccess = () => {
      const db = req.result;
      // a NEWER version is being opened in another tab — release our
      // connection so that tab's upgrade isn't blocked forever
      db.onversionchange = () => { db.close(); dbp = null; };
      resolve(db);
    };
    req.onblocked = () => {
      // an older tab without the versionchange handler still holds the DB;
      // we keep waiting — closing that tab lets this open() complete
      console.warn('IndexedDB upgrade blocked by another open tab');
    };
    req.onerror = () => { dbp = null; reject(req.error); }; // don't cache failure
  });
  return dbp;
}

function run(store, mode, fn) {
  return open().then((db) => new Promise((resolve, reject) => {
    const tx = db.transaction(store, mode);
    const os = tx.objectStore(store);
    const req = fn(os);
    tx.oncomplete = () => resolve(req ? req.result : undefined);
    tx.onerror = () => reject(tx.error);
  }));
}

// ---- notebooks ----
export const getNotebook = (id) => run('notebooks', 'readonly', (os) => os.get(id));
export const putNotebook = (nb) => run('notebooks', 'readwrite', (os) => os.put(nb))
  .then((r) => { mirror?.notebookSaved(nb); return r; });
export const deleteNotebook = (id) => run('notebooks', 'readwrite', (os) => os.delete(id))
  .then((r) => { mirror?.notebookDeleted(id); return r; });
export const allNotebooks = () => run('notebooks', 'readonly', (os) => os.getAll());
export const allNotebookIds = () => run('notebooks', 'readonly', (os) => os.getAllKeys());

// ---- folders ----
export const putFolder = (f) => run('folders', 'readwrite', (os) => os.put(f))
  .then((r) => { mirror?.foldersChanged(); return r; });
export const deleteFolder = (id) => run('folders', 'readwrite', (os) => os.delete(id))
  .then((r) => { mirror?.foldersChanged(); return r; });
export const allFolders = () => run('folders', 'readonly', (os) => os.getAll());

// ---- images (user-curated collection) ----
// image record:  { id, src, w, h, created, folderId|null }
// folder record: { id, name, created }
export const putImageDb = (r) => run('images', 'readwrite', (os) => os.put(r));
export const deleteImageDb = (id) => run('images', 'readwrite', (os) => os.delete(id));
export const allImagesDb = () => run('images', 'readonly', (os) => os.getAll());
export const putImgFolderDb = (f) => run('imgfolders', 'readwrite', (os) => os.put(f));
export const deleteImgFolderDb = (id) => run('imgfolders', 'readwrite', (os) => os.delete(id));
export const allImgFoldersDb = () => run('imgfolders', 'readonly', (os) => os.getAll());

// ---- quizzes ----
export const getQuizDb = (id) => run('quizzes', 'readonly', (os) => os.get(id));
export const putQuizDb = (q) => run('quizzes', 'readwrite', (os) => os.put(q));
export const deleteQuizDb = (id) => run('quizzes', 'readwrite', (os) => os.delete(id));
export const allQuizzesDb = () => run('quizzes', 'readonly', (os) => os.getAll());
