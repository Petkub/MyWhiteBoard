// Entry point — boots editor + library, routes between them via hash.

import {
  state, setTool, undoAction, redoAction, flipPage, loadInto, deleteSelected,
  copySelection, cutSelection, pasteClipboard, duplicateSelection, hasClipboard,
} from './state.js';
import { insertImageFile } from './ui/insert.js';
import { initQuizPlay, playQuiz } from './quiz/quizPlay.js';
import { openJoin, closePlayer } from './quiz/live/player.js';
import { hostQuiz, resumeHostIfAny } from './quiz/live/host.js';
import { initQuizHome, renderQuizHome } from './quiz/quizHome.js';
import { initQuizEdit, openQuizEditorView, flush as flushQuiz } from './quiz/quizEditorView.js';
import { initRenderer, render, viewport, resize as resizeRenderer } from './render/renderer.js';
import { initOverlay, drawSelection, clearOverlay, resize as resizeOverlay } from './render/overlay.js';
import { initInput, setTextHandler, setMathHandler, setCameraChangeHandler, resetTextHover } from './input/pointer.js';
import { initTextEditor, openTextEditor, isEditing, syncTextEditor } from './ui/textEditor.js';
import { initMathEditor, openMathEditor, isMathEditing, syncMathEditor } from './ui/mathEditor.js';
import { setReadyCallback } from './render/imageCache.js';
import { setMathMeasure } from './engine/text.js';
import { measureMath, setMathReadyCallback } from './render/mathInline.js';
import { resetTop, fitPage, setCameraBounds, setWorldWidth } from './viewport/camera.js';
import { spreadPh, spreadWorldWidth } from './state.js';
import { flush as flushSave, bindStatus, schedule as scheduleSave } from './store/autosave.js';
import { buildToolbar, statusEl, syncPages, syncAll } from './ui/toolbar.js';
import { initLibrary, refreshLibrary } from './library/libraryView.js';
import { loadNotebookRecord } from './library/library.js';
import { currentRoute, onRouteChange, goLibrary, goEditor, goQuizzes } from './router.js';
import { applyTheme } from './ui/theme.js';
import { LOCAL_APP } from './config.js';
import { initDesktop } from './desktop/bridge.js';
import { initTabs, openTab, removeTab, getTabs } from './ui/tabs.js';
import { initZoomHud, syncZoomHud } from './ui/zoomHud.js';
import { initAutoSync, scheduleCloudPush, maybePullNewer } from './cloud/autoSync.js';

const SHORTCUTS = {
  KeyP: 'pen', KeyM: 'highlighter', KeyE: 'eraser', KeyS: 'shape',
  KeyT: 'text', KeyV: 'select', KeyL: 'lasso', KeyH: 'hand', KeyK: 'laser',
};

let editorEl, libraryEl, quizHomeEl, quizEditEl;

async function boot() {
  applyTheme();
  // mark our IndexedDB as non-evictable — without this the browser may wipe
  // all notebooks under disk pressure (best-effort storage)
  navigator.storage?.persist?.().catch(() => {});
  editorEl = document.getElementById('editor');
  libraryEl = document.getElementById('library');
  quizHomeEl = document.getElementById('quizhome');
  quizEditEl = document.getElementById('quizedit');

  initRenderer(document.getElementById('committed'));
  initOverlay(document.getElementById('overlay'));
  initInput(document.getElementById('overlay'));
  buildToolbar(document.getElementById('toolbar'));
  bindStatus(statusEl());
  initLibrary(libraryEl);
  initTextEditor(document.getElementById('stage'));
  setTextHandler(openTextEditor);
  initMathEditor(document.getElementById('stage'));
  setMathHandler(openMathEditor);
  setCameraChangeHandler(() => { syncTextEditor(); syncMathEditor(); syncZoomHud(); });
  setReadyCallback(() => render()); // async image decode -> repaint
  setMathMeasure(measureMath);      // inline $...$ math boxes in text layout
  setMathReadyCallback(() => render()); // formula rendered -> reflow + repaint
  const stageEl = document.getElementById('stage');
  setCameraBounds(() => spreadPh(), () => stageEl.clientHeight);
  setWorldWidth(() => spreadWorldWidth());
  initZoomHud(stageEl, () => {
    render(); clearOverlay(); reflectSelection();
    syncTextEditor(); syncMathEditor();
  });
  initQuizPlay(document.getElementById('quizplay'));
  initQuizHome(quizHomeEl);
  initQuizEdit(quizEditEl, { onPlay: playQuiz, onHost: hostQuiz, onBack: goQuizzes });
  initTabs(document.getElementById('tabbar'), {
    onSelect: (id) => { id ? goEditor(id) : goLibrary(); },
    onClose: (id) => {
      const rest = removeTab(id);
      if (id === state.notebookId) (rest.length ? goEditor(rest[rest.length - 1].id) : goLibrary());
    },
  });

  // drop tabs whose notebook no longer exists (deleted in a past session)
  for (const t of getTabs().slice()) {
    if (!(await loadNotebookRecord(t.id))) removeTab(t.id);
  }

  state.onMutate = () => { render(); reflectSelection(); scheduleSave(); scheduleCloudPush(); };
  state.onPageChange = () => {
    const { vw, vh } = viewport();
    if (spreadPh()) fitPage(vw, vh); // fixed-height page (PDF/A4/…) -> fit whole page on screen
    resetTop(vw, vh);
    render(); clearOverlay(); syncPages(); syncZoomHud();
  };
  state.onPageQuiet = () => { render(); clearOverlay(); syncPages(); }; // spread-page switch
  state.onToolChange = () => resetTextHover(); // drop the text-tool hover ring when it's no longer relevant


  initAutoSync({
    openNotebookId: () => state.notebookId,
    // another device pushed the notebook we have open (and it's clean here)
    applyPulled: (nb) => {
      if (state.notebookId !== nb.id) return;
      loadInto(nb);
      openTab(nb.id, nb.title || 'Untitled');
      render(); clearOverlay(); syncAll();
    },
    libraryChanged: () => { if (libraryEl.style.display !== 'none') refreshLibrary(); },
    status: (t) => { const el = statusEl(); if (el) el.textContent = t; },
  });

  bindKeys();
  window.addEventListener('beforeunload', () => { flushSave(); flushQuiz(); });
  await initDesktop(); // desktop app only: file mirror restore, open-file, menu (no-op on web)
  onRouteChange(route);
  await route();
  if (!LOCAL_APP) resumeHostIfAny(); // host tab reloaded mid-game -> rejoin room + resync

  // canvas text uses Excalifont (Latin) + Itim (Thai); repaint once decoded
  if (document.fonts && document.fonts.load) {
    Promise.allSettled([
      document.fonts.load('20px Excalifont'),
      document.fonts.load('20px Itim'),
      document.fonts.load('20px Itim', 'ก'),
    ]).then(() => render());
  }

  // NOTE: service worker intentionally NOT registered. A caching SW serves
  // stale modules during local iteration and can't be bypassed by hard-refresh.
  // sw.js is now a kill-switch that evicts any previously-installed SW.
  // Re-add a versioned, network-first SW only for a real deployment.
}

function show(view) {
  editorEl.style.display = view === 'editor' ? '' : 'none';
  libraryEl.style.display = view === 'library' ? '' : 'none';
  quizHomeEl.style.display = view === 'quizzes' ? 'block' : 'none';
  quizEditEl.style.display = view === 'quiz' ? 'block' : 'none';
}

async function route() {
  const r = currentRoute();
  // local desktop app has no quiz feature: quiz/join hashes fall back to the library
  if (LOCAL_APP && (r.view === 'quizzes' || r.view === 'quiz' || r.view === 'join')) { goLibrary(); return; }
  if (r.view !== 'join') closePlayer(); // back-button out of #join closes the overlay
  if (r.view === 'editor' && r.id) {
    let nb = await loadNotebookRecord(r.id);
    if (!nb) { goLibrary(); return; }
    nb = await maybePullNewer(nb); // signed in + cloud newer -> fetch it
    loadInto(nb);
    openTab(nb.id, nb.title || 'Untitled');
    show('editor');
    resizeRenderer(); resizeOverlay();
    const { vw, vh } = viewport();
    fitPage(vw, vh); resetTop(vw, vh);
    render(); clearOverlay(); syncAll(); syncZoomHud();
  } else if (r.view === 'quizzes') {
    await flushSave();
    show('quizzes');
    renderQuizHome();
  } else if (r.view === 'quiz' && r.id) {
    show('quiz');
    openQuizEditorView(r.id);
  } else if (r.view === 'join') {
    await flushSave();
    show('library');           // background view; live overlay sits on top
    openJoin(r.code || '');
  } else {
    await flushSave();
    show('library');
    refreshLibrary();
  }
}

function reflectSelection() {
  if (state.tool !== 'select' && state.tool !== 'lasso') return;
  if (state.selected.size) drawSelection(state.pages[state.current].strokes, state.selected);
  else clearOverlay(); // selection emptied (e.g. delete) — wipe stale rings
}

function bindKeys() {
  window.addEventListener('keydown', (e) => {
    if (editorEl.style.display === 'none') return; // editor only
    if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT' || e.target.tagName === 'TEXTAREA') return;
    if (isEditing() || isMathEditing()) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.code === 'KeyZ') { e.preventDefault(); e.shiftKey ? redoAction() : undoAction(); return; }
    if (mod && e.code === 'KeyY') { e.preventDefault(); redoAction(); return; }
    if (mod && e.code === 'KeyC') { if (copySelection()) e.preventDefault(); return; }
    if (mod && e.code === 'KeyX') { if (cutSelection()) e.preventDefault(); return; }
    if (mod && e.code === 'KeyD') { e.preventDefault(); duplicateSelection(); return; }
    if (mod && e.code === 'KeyV') {
      // internal strokes win; with an empty stroke clipboard we let the
      // browser fire the 'paste' event so OS-clipboard images insert below
      if (hasClipboard()) { e.preventDefault(); setTool('select'); syncAll(); pasteClipboard(); }
      return;
    }
    if (mod) return;
    if ((e.code === 'Delete' || e.code === 'Backspace') && state.selected.size) { e.preventDefault(); deleteSelected(); return; }
    if (e.code === 'ArrowLeft') { flipPage(-1); return; }
    if (e.code === 'ArrowRight') { flipPage(1); return; }
    const tool = SHORTCUTS[e.code];
    if (tool) { setTool(tool); syncAll(); }
  });

  // OS-clipboard image -> insert as an image object (screenshots, copied pics)
  window.addEventListener('paste', (e) => {
    if (editorEl.style.display === 'none') return;
    const tag = e.target.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || isEditing() || isMathEditing()) return;
    const f = [...(e.clipboardData?.files || [])].find((x) => x.type.startsWith('image/'));
    if (f) { e.preventDefault(); insertImageFile(f); }
  });

  window.addEventListener('resize', () => {
    if (editorEl.style.display === 'none') return;
    resizeRenderer(); resizeOverlay();
    const { vw, vh } = viewport();
    fitPage(vw, vh); render(); syncZoomHud();
  });
}

boot();
