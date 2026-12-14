# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

MyWhiteBoard — a Goodnotes-style handwriting whiteboard **plus a standalone Kahoot-style quiz tool**. Vanilla JS, **ES modules, no build step, no framework**. Stroke math (fountain-pen nib model, smoothing, eraser hit-test) was ported clean from a separate slide-maker draw-tool. Whiteboard and quizzes are **separate subsystems** (different IndexedDB stores, different routes) that share the modal/theme/font infrastructure.

## Native app (`native/`) — the user's main MyWhiteBoard since 2026-11-28

The user rebuilt the desktop app as **native GTK3/Python/Cairo on QuickInk's pen engine** (`~/.local/share/quickink/quickink.py`) because the Electron app never felt like QuickInk: Chromium on this X11 box only delivers whole-pixel pen positions, GTK gets the tablet's sub-pixel position + pressure. `~/.local/bin/mywhiteboard` + `mywhiteboard.desktop` (default for `application/x-mywhiteboard`) now launch `native/mywhiteboard.py` via **/usr/bin/python3** (anaconda python has no gi). The Electron build is still installed as `mywhiteboard-old` / "MyWhiteBoard (old web app)". **Re-running `desktop/install.sh` overwrites `mywhiteboard.desktop` and `~/.local/bin/mywhiteboard` — don't, or restore them after.**

- `native/mwb_model.py` — the `.whiteboard` files in `~/Documents/MyWhiteBoard` ARE the live copy (atomic writes, `.index.json` kept up to date, delete → `.trash/`). PDF import shells out to `pdftoppm`/`pdfinfo` (no Poppler GI here), 2382 px JPEG q85 like the web app. `MWB_NOTEBOOKS_DIR` overrides the folder.
- `native/mwb_render.py` — pure cairo. New pen ink = `style:'ink'` (QuickInk's midpoint-quadratic + `size·(0.25+1.5p)`), sizes are screen px at draw zoom stored in page units. Old `fountain`/`ballpoint`/highlighter are drawn by a port of `engine/strokes.js` so existing notes look the same; `dequantize` cleans Electron-era whole-pixel ink. Geometry/images cached by `id()` in `Cache` (never stored on the stroke dicts — saving runs in a thread).
- `native/mywhiteboard.py` — Library (FlowBox cards, thumbs cached in `~/.cache/mywhiteboard/thumbs`) + Editor (one page at a time; page layer surface = paper+bg+ink for view±50%, panning is a blit, zoom stretches then re-renders after 140 ms; new strokes drawn incrementally onto the layer). Input/toolbar/NumberBox/help/Thai `latin_keyval` are QuickInk's. Prefs in `~/.local/share/mywhiteboard/state.json`. `mywhiteboard --help` prints the shortcuts (generated from `HELP`).
- Look (2026-12-13, user asked for the **retro JRPG** style, design canvas https://claude.ai/artifact/Nt6aLtVC1Z2PV7MoKDt4Y8 approved; replaced the 2026-11-28 macOS glass): opaque blue menu windows (CSS class still `.glass`) over a **night pixel scene** (`paint_night`, stars/moon/ridges/castle/pines on a 160×90 grid, cached per window size; it is the editor desk AND the library background). 13 stars twinkle (`Twinkle`, 2026-12-14): they are left out of the cached scene and painted live by `paint_twinkle` in 5 stepped levels; a 10 Hz tick repaints only the boxes of stars whose level changed and that no `.glass` window or the page covers; it pauses while the pen/eraser/pan/drag is down and when GTK animations are off (~0.2 ms per tick). Gold = picked tool/size/paper, primary button, current page tile; `.btn` blue / `.btn-p` gold / `.btn-del` red outline; `.seg` toggles (Thin/Medium/Thick, paper); pixel icons from ASCII maps in `PIXEL_ICONS` (`icon_widget` paints them in the button's CSS colour). Font **Chakra Petch** (installed in `~/.local/share/fonts/ChakraPetch`), key caps JetBrains Mono. **Night only — light mode was removed on purpose** (no `THEME`, no ◐; an old `theme` key in state.json is ignored). Top bar = one row with `set_center_widget` (centre window slides aside instead of overlapping) and overlay pass-through (gaps write on the page; each window is wrapped in an input-only EventBox). Menus are `menu_item` rows (label + key cap) and the `.menu` box paints its own window background (Broadway skips the popover's). Dialogs: `MainWindow.dialog(tab, title, detail, ok=, danger=, entry=)` — undecorated, RGBA when composited, used for delete page/notebook, rename, errors; PDF import has a gold progress bar. Toasts get a red ERROR tab for failures. Perf: windows are opaque so there is **no blur any more** — `on_draw` = cached static (scene + shadow + page layer) + live stroke, ~0.8 ms per pen redraw at 1440×937; keep it that way (the user is very sensitive to pen lag). Eraser (2026-12-02, user said erasing lagged): `R.erase_hits` tests the eraser's path segment against ink with a bounding-box pre-check (`stroke_bounds` is memoized in `_BOUNDS`, keyed by point count + last point), and `Editor._layer_repaint(rect)` re-renders only the erased strokes' patch of the layer (pixel-aligned clip), never the whole page. ~2 ms/event on a 1,300-stroke page (was ~11 ms avg, 40 ms worst).
- **Table tool** (Shapes → T): drag a box → rows × columns (`shape` kind `grid`, same as the web app); Rows/Columns boxes in the Shape bar, ↑↓ / ←→ change them (also mid-drag), Shift = square cells; saved as `table_rows`/`table_cols`.
- **Lock tool** (U, same behaviour as QuickInk's): drag a box → toggles `locked` on every stroke it touches (`mwb_render.stroke_in_rect`); a click toggles the top stroke under it (`stroke_at`); all-already-locked → unlock. Undoable (changed strokes are swapped for copies). Eraser (`stroke_hit`) and Clear page skip locked strokes; dashed orange outlines show only while Lock is picked. `locked: true` is the web app's field too.
- **Pictures** (2026-12-02): Ctrl+V (`Editor.paste`: clipboard image, copied files, or a pasted path), drop files/images on the canvas (`on_drop`), ☰ → Insert picture…. `R.encode_picture` makes the data URL (EXIF-upright, ≤2400 px, JPEG stays JPEG, else PNG) → `{tool:'image', src, x, y, w, h}` like the web app, placed 1 px = 1 page unit shrunk to 80% of page width / view height. Right-click (or pen barrel button) selects a picture: drag = move, corner = aspect-locked resize, Delete removes, Esc deselects; locked pictures can't be selected. A drag swaps the stroke for a copy (undo-safe), re-renders the layer without it (`paint_page(skip=)`) and draws it live; picture surfaces are cached by `src` (`Cache.image(None, src)`) so copies don't re-decode. The eraser never erases pictures.
- **Shift + pen/highlighter** = straight line from where Shift came in (pen-down point if held from the start); width uses the firmest pressure along the line (`straight_pmax`), because pressure drops toward 0 at lift-off and made Shift lines hairline.
- UI (2026-11-28 redesign, user said the first version was hard to use; they use **pen + keyboard**; now laid out as the windows above): top controls (Library · notebook title = click to rename · tools | colours | Thin/Medium/Thick presets + exact px box · undo/redo · "Page n / N" toggles the strip · ☰ · ?). Line/arrow/rect/ellipse are ONE "shape" tool with a floating Shape sub-bar (keys L/A/R/O still pick them). Bottom page strip (G): thumbnails, click to jump, Move/Duplicate/Delete, + Page / + PDF. Library: search (type anywhere), ⋯ menu on every card (Open/Rename/Export PDF/Delete), "+ New notebook" creates "Untitled" in one click (no title prompt). Colours/size grey out for tools they don't apply to. Keep it that discoverable — don't hide actions behind right-click only.
- **Electron's IndexedDB never re-reads existing files**: editing a notebook in the old app after the native one overwrites the newer file. Treat the old app as read-only.
- Testing: `MWB_NON_UNIQUE=1` + `MWB_NOTEBOOKS_DIR=<copy>` + `XDG_DATA_HOME/XDG_CACHE_HOME=<scratch>` under `broadwayd :7` / `GDK_BACKEND=broadway`; drive `Editor.on_press/on_motion/on_release` with fake event objects and render `on_draw` / `win.draw` to PNG. broadwayd crashes after each client exits — restart it per run. Never test against the real notebook folder.

## Run / test (web app)

```bash
./run.sh            # serves on http://localhost:8000 (python3 / npx serve / php, whichever exists)
./run.sh 3000       # custom port
```

- **Desktop app** = standalone Electron app in `desktop/` (NOT a browser wrapper). `desktop/install.sh` assembles Electron runtime + `resources/app/{main.cjs,preload.cjs,vendor/,web/}` (web/ = copied index.html/css/js/assets) into `~/.local/opt/mywhiteboard`, writes `.desktop` (StartupWMClass=mywhiteboard), icons, `application/x-mywhiteboard` (*.whiteboard) MIME. `cd desktop && npm start` runs from the repo (WEB_ROOT = repo root when not packaged). Page origin is the custom scheme `mwb://app/` (no server/port). `protocol.handle('https')` answers URLs listed in `desktop/vendor/manifest.json` from disk (built by `desktop/vendor.mjs`, which crawls the CDN seed list + their `/npm/...` imports and CSS `url()`s) and passes everything else to the network — **when you add/bump a CDN URL in js/, update `SEEDS` in vendor.mjs** and run `install.sh --vendor`. Renderer glue = `js/desktop/bridge.js` (no-op unless `window.desktop` from `preload.cjs`): file mirror via the `db.js#setMirror` hook (putNotebook/deleteNotebook/putFolder/deleteFolder) → `~/Documents/MyWhiteBoard/<title>.whiteboard` (+ `.index.json` id→file + folders, `.trash/`), restore-missing-on-boot, open-file (argv/second-instance/File▸Open/drag-drop), menu actions. Window close asks the renderer to flush autosave + mirror (5s cap). Test overrides: `MWB_USER_DATA`, `MWB_NOTEBOOKS_DIR`, `MWB_DEBUG=1` (logs vendor hits); `--remote-debugging-port=N` + CDP `Runtime.evaluate` verifies it end-to-end.
- **Desktop app has NO quiz feature.** The `mwb://` handler serves index.html as `<html data-app="local">` → `config.js#LOCAL_APP`; when true, `libraryView.js` removes the "Quizzes →"/"join live →" buttons, `main.js#route` bounces `#quizzes`/`#quiz/*`/`#join*` to `#lib`, and `resumeHostIfAny` is skipped. The web deploy (no tag) keeps quizzes. Quiz modules stay in the codebase — `ui/mathEditor.js` uses `quiz/katex.js` and `cloud/*` uses `quiz/live/config.js`.
- **Must** be served over http (ES modules + IndexedDB need an http origin; `file://` won't work).
- There is **no build, lint, or test suite**. Validate JS with `node --check <file>` per module.
- After editing, the standard sanity check is: `for f in $(find js -name '*.js'); do node --check "$f"; done` plus a manual reload in the browser.
- `node --check` only catches **syntax** — it will NOT catch a missing/renamed named export (import resolves to `undefined`, fails at runtime). After cross-module changes, also grep that each `import { X }` target actually `export`s `X`.
- UI / IndexedDB / canvas behavior is normally verified by the user reloading (hard-reload `Ctrl+Shift+R` under `./run.sh`; the desktop app serves no-cache, Ctrl+R). Say so rather than claiming it works. Headless Brave CAN check DOM/IndexedDB state: `--dump-dom` hangs in this Brave build, but `/opt/brave.com/brave/brave --headless=new --user-data-dir=<scratch> --remote-debugging-port=N` + a small Node CDP script (`Runtime.evaluate`) works. Never point it at a real profile. `pkill -f <pattern>` from the Bash tool also matches (and kills) its own shell — use `[x]yz` bracket patterns. Also never put the literal pattern elsewhere in the same command, and note `pkill -f` on Electron kills its renderer too (the close-flush then times out).

## Service worker — important

`sw.js` is a **self-unregistering kill-switch**, and it is intentionally NOT registered (`main.js` boot). A caching SW previously served stale modules during iteration and could not be bypassed by hard-refresh. Do not re-add a caching service worker for local development. Only add a **versioned, network-first** SW for a real deployment.

## Architecture

Single-page app with **four** views toggled by a hash router; `js/main.js` is the only entry point and owns `route()` / `show()` (it shows/hides four top-level `<div>`s):
- `#lib` → **library** (notebook home, `#library`)
- `#nb/<id>` → **editor** (canvas, `#editor` which also holds `#tabbar` + `#toolbar` + `#stage`)
- `#quizzes` → **quiz home** (`#quizhome`)
- `#quiz/<id>` → **quiz editor** (`#quizedit`)

Open notebooks appear as **tabs** (`ui/tabs.js`, `#tabbar` above the toolbar) — browser-style strip, persisted in localStorage `wb-tabs`. `#toolbar` is offset to `top:38px`, `#stage` to `top:90px` to make room.

### Data model (one notebook)

```
notebook = { id, title, folderId, tags[], created, updated, current, pages[] }
page     = { bg, strokes[], ph?, bgImage?, bgImageH?, bookmark?, paperColor? }
           // bg: plain|grid|dotted|lined; bgImage = imported PDF/image
           // paperColor: page fill (config.PAPER_COLORS; null/absent = #fff).
           //     Applied in renderer.js + exporter.js paper rect; picked in the
           //     ☰ menu "color" row (.tb-paperpick). Pattern lines stay fixed
           //     light hues (may clash on the dark paper swatch).
           // ph: fixed page height in world px (1123=A4, 794=1:1, 447=16:9) or
           //     null = infinite vertical scroll. PDF/image imports set ph =
           //     bgImageH so the paper ends exactly where the sheet ends.
           //     ph bounds: renderer paper rect, camera pan (setCameraBounds in
           //     main.js), ink (pointer.js clampToPage), exports (exact height).
stroke   = one of:
  pen/highlighter : { tool, color, size, style, taper, sharpness, points:[{x,y,t,p}] }
  shape           : { tool:'shape', kind, color, size, filled, cols, rows, seed, arrowStart, arrowEnd, arrowSize, a, b }
                    // kind: line|arrow|rect|circle|triangle|diamond|grid|node|edge
                    // shapes render hand-drawn via rough.js (engine/rough.js, vendored MIT);
                    // `seed` keeps the sketch stable across re-renders
  node            : shape + { id, label? }     edge: { kind:'edge', from:<nodeId>, to:<nodeId> }
  image           : { tool:'image', src, x, y, w, h }
  text            : { tool:'text', x, y, w, text, size, color }   // Excalifont (vendored), falls back to Inter
                    // Typst-style inline math: $...$ spans in `text` render as
                    // MathJax SVG boxes inline (render/mathInline.js cache);
                    // source stays plain text — the editor shows `$x^2$`, the
                    // canvas shows the rendered formula
  emoji           : { tool:'emoji', char, x, y, size }
  math            : { tool:'math', latex, color, size, x, y, w, h, src }
                    // LaTeX -> MathJax SVG data-URL (render/mathjax.js, vendored offline);
                    // behaves like an image (x,y,w,h,src) but stores latex for re-editing
```

Holding **Shift** while drawing pen/highlighter constrains to a straight line (start→cursor); holding Shift while drawing a shape equal-aspect-locks it (square/circle). Pen `style` is `ink` (default since 2026-11-28) | `fountain` | `ballpoint`. **`ink` = the user's QuickInk feel** (`paint.js#drawInk`, same model as `~/.local/share/quickink` `render_stroke`): raw points (pointer.js skips the EMA stabilizer AND the predicted tip for it), quadratic curves through segment midpoints, width = size·(0.25+1.5·pressure) only — no direction/speed/taper, identical live vs committed so nothing shifts on pen-up; pressure-0 lift-off samples borrow the neighbour's pressure. **Electron/Chromium on this X11 box rounds pen positions to whole screen px** (verified from saved strokes: points sit on a 1/zoom lattice; QuickInk's GTK gets sub-pixel) → staircase wobble in small writing at 2–4× zoom. `paint.js#dequantize` undoes it at draw time: Gaussian over arc length, sigma = 1.5 × the stroke's own smallest nonzero coordinate step (= 1 capture-screen px), endpoints pinned (no tip lag), sub-pixel input left untouched, stored points stay raw. The smooth slider is hidden for it. The user disliked the fountain pen's feel next to QuickInk — don't add smoothing/lag/width effects to `ink`. A one-time migration in `state.js` (localStorage `wb-pen-ink`) moved saved `fountain` prefs to `ink`. The fountain pen width is a **broad-nib angle model** (`engine/strokes.js#fountainStroke`) — thick perpendicular to the nib, thin parallel — so straight lines keep full nib character.

All stroke coordinates are **world/page coordinates** (page is fixed `PAGE_W=794` wide, infinite vertical height). `locked: true` makes a stroke immune to move/erase/delete.

### Module map

```
config.js          constants + per-tool defaults (TOOL_DEFAULTS, COLORS, PAGE_W, clamp, LOCAL_APP)
desktop/bridge.js  desktop-app-only glue (file mirror, open-file, menu) — no-op on web
state.js           THE central store: open notebook, tool, per-page undo/redo, selection.
                   Mutations go through mutate()/addStroke()/recordUndo(); they call
                   state.onMutate (render + autosave) and state.onPageChange (wired in main.js).
                   Per-tool user prefs persist to localStorage 'wb-tools' (whitelisted
                   fields only — min/max/step/stabilize always come from TOOL_DEFAULTS).
router.js          hash routing: #lib, #nb/<id>, #quizzes, #quiz/<id>
engine/strokes.js  fountainStroke() (broad-nib width), resampleCenterline (Catmull-Rom),
                   smoothing, strokeBBox. PORTED MATH — change carefully.
engine/shapes.js   shape path-data; node/edge helpers (nodeCenter/Radius/AtRim/MapOf)
engine/rough.js    hand-drawn shape rendering via rough.js (vendored); roughDrawable()/
                   renderDrawable()/drawArrowHead(). Seeded per shape for stability.
engine/eraser.js   segment-distance hit-test (eraser + select)
engine/text.js     text layout: tokenize (words / spaces / $...$ math spans) +
                   greedy wrap + height. layoutText() returns positioned items
                   per line (math spans = unbreakable words that grow line
                   height); shared by paint + textHeight so bbox matches paint.
                   Math box sizes come via setMathMeasure hook (wired in
                   main.js to render/mathInline.js — engine stays import-pure).
render/mathInline.js inline-math cache: measureMath(latex,size) metrics +
                   mathSrc(latex,size,color) SVG data URL (2x supersampled,
                   inline display mode, size quantized to ints so resize drags
                   don't flood the cache). Estimate until MathJax lands, then
                   setMathReadyCallback -> render() reflows.
viewport/camera.js world<->screen transform; pan/zoom/fit (camera is a shared singleton).
                   setCameraBounds (wired in main.js) clamps vertical pan/zoom to the
                   page bottom when the current page has a fixed height (page.ph).
                   fitPage(vw,vh): fixed-ph pages (PDF/image imports, A4/1:1/16:9)
                   contain-fit the whole page on screen (min of width/height fit),
                   vertically centered by resetTop(vw,vh); infinite pages fall back
                   to fitWidth. Called on route open, page change (fixed pages only),
                   window resize, spread toggle, page-size pick.
render/paint.js    drawStroke(ctx, s, nodeMap) — single source of truth for how every
                   stroke type paints. Shared by committed layer, live overlay, and export.
render/renderer.js committed layer: page bg + strokes, viewport culling, edge-under-node pass
render/overlay.js  live (in-progress) stroke, selection rings, rubber-band, lasso
render/exporter.js offscreen, camera-free page rasterizer (used by PNG/PDF export)
render/imageCache.js async image decode cache (drawStroke gets null until decoded)
render/mathjax.js  LaTeX -> standalone SVG via MathJax (vendored, classic <script>)
input/pointer.js   THE input brain (see below)
store/db.js        IndexedDB v5: stores `notebooks`, `folders`, `quizzes`,
                   `images` ({id,src,w,h,created,folderId|null}) + `imgfolders`
                   ({id,name,created}) — the user-curated image collection
store/autosave.js  debounced save of the open notebook
library/*.js        notebook+folder CRUD model + library home DOM ("sketchbook desk"
                    UI: tilted cards w/ ⋯ popover, folder divider-tabs w/ counts +
                    "+" add, import ▾ dropdown, multi-select mode for bulk move /
                    delete, Excalifont headers). createNotebook(title, folderId,
                    { bg, ph }) seeds the first page.
export/*.js         PNG / PDF (jsPDF via CDN) / .whiteboard JSON
import/pageImport.js PDF/image -> pages. renderFileToPages() returns page records
                   (library: new notebook); importFileAsPages() appends to current.
                   Pages get ph = bgImageH (fixed paper = sheet size). PDFs raster
                   at ~3x the 794 world width (cap 4x pdf scale) so zoom stays sharp
                   — resolution is baked at import time. PDF pages store as JPEG
                   0.85 (white pre-fill — JPEG has no alpha), ~5-10x smaller than
                   the old PNG; direct image imports keep the original file bytes.
cloud/*.js         cloud sync on a private Supabase Storage bucket 'notebooks'
                   (same project/keys as live quiz; supa.js = separate lazy
                   client that persists the auth session). sync.js: email+
                   password auth; SPLIT layout <uid>/<nbid>/meta.json (+ per-page
                   pageRevs hashes) + <uid>/<nbid>/p<i>.json so pushes upload
                   only changed pages; <uid>/index.json (id -> title/updated/
                   pages/bytes) for listing; legacy <uid>/<id>.json still pulls,
                   next push migrates it. autoSync.js: signed-in users get
                   push (10s debounce after onMutate + on tab-hide), pull-on-open
                   (route calls maybePullNewer), and a Realtime channel
                   sync:<uid> so a second device live-refreshes (open+clean
                   notebook silently reloads via applyPulled; else library
                   refresh). Conflicts = last-write-wins; a dirty local notebook
                   is never clobbered (its own push wins). localStorage 'wb-sync'
                   holds last agreed `updated` per notebook; boot touches zero
                   network unless the sb-<ref>-auth-token key exists.
                   cloudUI.js: ☁ cloud panel (library header) = login / cloud
                   list; manual push in notebook card ⋯ menu. Bucket + per-uid
                   RLS policies created by hand in the Supabase dashboard (DONE
                   on the user's project 2026-07-13; email confirmation OFF).
ui/toolbar.js      editor toolbar. Main bar is layout-STABLE and center-clustered
                   (left: ☰ + undo/redo · center: tools tray + swatches + size
                   slider · right: pages + status, balanced by two .tb-spacer).
                   Swatch "+" opens the .tb-colorpop popover (color well + hex
                   field + "+ add"; "your colors" grid with hover-✕ remove;
                   localStorage 'wb-custom-colors', max 8 — no right-click
                   gestures). Per-tool options live in the floating .tb-sub bar
                   (centered under the bar); ☰ menu holds title / paper tiles /
                   page-size picker (sets page.ph) / insert / export / clear +
                   delete page. .tb-sub, .tb-menu and .tb-colorpop are wired
                   inside .tb then reparented LAST.
ui/tabs.js         notebook tab strip (open set + active, persisted to localStorage).
                   Fixed 160px tabs, per-id accent stripe, library button first,
                   whole tab clicks, middle-click closes, active tab merges into
                   the cream toolbar (margin-bottom -2px over the strip border).
ui/pagesPanel.js   pages drawer: bottom film-strip of page thumbnails (slides
                   up; opened from the toolbar .tb-pages-btn chip = grid icon +
                   counter). Tilted sheets, click jumps, hover actions ⚑/✕,
                   ⚑ toggles page.bookmark (red ribbon + "⚑ bookmarks" filter),
                   ✕ deletes (state.removePage: resets the index-keyed
                   undo/redo stacks, NOT undoable; last page is blanked instead
                   of removed). Closes on outside click except clicks inside
                   .modal-backdrop; active sheet auto-scrolled into view.
ui/textEditor.js   floating, width-resizable <textarea> for text boxes
ui/mathEditor.js   floating LaTeX editor (KaTeX live preview -> MathJax SVG object)
ui/insert.js       insert image as a movable object (insertImageFile/
                   insertImageSrc — inserting does NOT touch the collection).
                   addImagesToCollection(files, folderId) is the only writer.
                   The tools-tray image button (.tb-imglib-btn, not a drawing
                   tool) and the ☰ insert row's "🖼 collection" both open the
                   .tb-imgpop manager: folder chips ("all" + folders + "+ folder",
                   hover-✕ deletes folder and unfiles its images), "+" tile
                   uploads into the active folder, thumb = insert, 📁 = move
                   via modalChoose, hover-✕ = remove. Wired in .tb, reparented
                   LAST like the other popovers; outside-click close ignores
                   .modal-backdrop clicks.
ui/zoomHud.js      floating zoom controls bottom-left of #stage: −/+ step zoom
                   (×1.25 about viewport center), % label resets to 100%, ⛶
                   focus re-runs fitPage+resetTop. syncZoomHud() refreshes the %
                   label — called from the pointer camera-change handler and
                   every fitPage call site (route, page change, resize, spread
                   toggle, page-size pick).
ui/modal.js        promise-based modals (modalPrompt/Confirm/Alert/Choose/NewNotebook)
                   — use these, NOT native prompt()/confirm()/alert().
                   modalNewNotebook returns { title, bg, ph } for createNotebook opts.
ui/theme.js        light/dark theme: sets data-theme on <html>, persists to localStorage
quiz/*.js          QUIZ SUBSYSTEM (see below)
```

### Quiz subsystem (`js/quiz/*`, separate from notebooks)

A quiz is a standalone document in its own IndexedDB store (`quizzes`): `{ id, title, questions:[ {question, choices[2-4], time, points} ] }`. Each question/choice content block holds any of **text / latex / code(+lang) / image** (`quizModel.js#blankContent`).
- `quizModel.js` — model + validity helpers (`questionValid`/`hasContent`). `quizLib.js` — CRUD on the `quizzes` store.
- `quizHome.js` (`#quizzes`) — cards with accent-colored doodle covers, ⋯ popover, a ▶ play button (calls `playQuiz` directly), title search, and a multi-select mode for bulk delete (reuses the library's `.lib-selbar` / `.picked` styles; `.qh-grid.selmode` hides per-card actions). `quizEditorView.js` (`#quiz/<id>`) — **paged** editor (one question at a time, numbered nav + ↑/↓ reorder); debounced-saves; nav pills go dashed while a question isn't playable (live-refreshed in place, no rebuild).
- `questionForm.js` — renders one editable question card. Each content block is **tabbed** (text/math/code/image — one kind visible, green dot = kind holds content, switching never deletes); correct answer = pill toggle button (white ring on the tile).
- `quizPlay.js` — fullscreen solo play-through: timer (+numeric countdown, red <25%), speed-scaled score, per-tile/question zoom, fits one screen. Choice tiles are red/blue/purple/green (app accents, **not** Kahoot's) with ▲◆●■ badges — same order as the editor's `.qz-c0..c3`.
- `katex.js` (LaTeX preview + quiz render) and `hljs.js` (code highlight + language label) are **CDN-lazy, quiz-only**.
- `tiles.js` — shared choice-tile builder (`buildTile`, `TILE_COLORS`, `TILE_SHAPES`) used by solo play AND live multiplayer.
Reached via "Quizzes →" in the library header; quiz home has "← Notebooks".

### Live multiplayer (`js/quiz/live/*`, up to 30 players + host)

Internet play over **Supabase Realtime** (broadcast + presence; SDK CDN-lazy from `net.js`). **Host-browser-authoritative**: host runs the timer, validates answers (deadline + 500ms grace, first answer locks), scores with the solo speed curve; players send only `hello` and `answer {q, c}`. One channel per room: `quiz:<6-char code>` (alphabet excludes 0/O/1/I).
- `config.js` — `SUPABASE_URL`/`SUPABASE_ANON_KEY` (anon key is public by design; placeholders until filled) + `MAX_PLAYERS=30`.
- `protocol.js` — code gen, **`sanitizeQuestion` strips `correct` flags before anything hits the wire** (players must never receive answers; `reveal` carries correct indices), `shrinkImage` (≤1024px JPEG; also used by `questionForm.js` at insert time), `questionForWire` re-compresses to fit broadcast payload caps, `csvFromGame`.
- `host.js` — state machine lobby→question→reveal(auto on timeout/all-answered)→leaderboard→podium (other transitions host-clicked); sessionStorage snapshot `wb-live-host` after each phase → `resumeHostIfAny()` (called in `main.js` boot) survives host tab reload; QR code CDN-lazy; CSV export on podium. Entry: "host live" in quiz-card ⋯ popover + "📡 Host live" in the quiz editor head.
- `player.js` — `#join`/`#join/<CODE>` route (join form: code + nickname) + thin-client screens; `wb-live-player` sessionStorage lets a refresh reclaim the same playerId/score; "host left" banner after 15s presence absence; `closePlayer()` no-ops unless the player UI owns `#livegame` (host shares the container).
- `#livegame` is a fixed fullscreen overlay div in `index.html` (like `#quizplay`), shown via inline display. `sync` broadcasts (on every join/subscribe/phase change) make all screens idempotently re-renderable mid-game. Every player sees the full question on their own device (no projector mode); the host doesn't play.

### Rendering pipeline (two canvases)

`#committed` (under, `pointer-events:none`) holds finished strokes; `#overlay` (top) takes all input and shows the live stroke + selection. Both apply the same `camera` transform. `render/paint.js#drawStroke` is shared by both layers **and** the exporter — so on-screen ink always matches committed ink and exports. When adding a new stroke type you must handle it in **five** places: `paint.js#drawStroke` (draw), `strokes.js#strokeBBox` (cull/select), `eraser.js#strokeHitsPoint` (erase/select), and `pointer.js` (`translateSelected` + `strokeCenter`). Miss one and the type draws but can't be moved/erased/selected.

**Two-page spread (book view).** `state.spread` (localStorage `wb-spread`; book-icon toggle in the toolbar pages group) shows fixed pairs — even index left, odd right, `SPREAD_GAP=24` between. Stroke coords stay **active-page-local everywhere**; only edges translate: `renderer.js#drawPageAt` draws each page of the pair under `ctx.translate(dx,0)`, `overlay.js#world()` adds `ctx.translate(curPageOffsetX(),0)`, `pointer.js#toWorld` subtracts `curPageOffsetX()` from input, and `textEditor`/`mathEditor`/`insert` add/subtract it when crossing world↔screen. Tapping the inactive page of the pair activates it via `setPageQuiet` (`state.onPageQuiet` — render + syncPages, **no camera reset**). Page nav goes through `state.flipPage(dir)` (step 1 single / pair-aligned 2 in spread). Camera fit/centering reads width from the `setWorldWidth` provider (`spreadWorldWidth()`), vertical clamp from `spreadPh()` (max of pair, null if either infinite). In spread mode ink x is clamped to `[0, PAGE_W]` so strokes can't cross the gap. Adding spread-offset-sensitive code? Grep `curPageOffsetX` first.

### Input model (`input/pointer.js`)

Hybrid, by `pointerType`:
- **pen** → inks (pressure→width). **mouse** → inks (unless `hand` tool, Space held, or middle button → pan). **touch** → gestures only (1-finger pan + horizontal-flick page-flip when zoomed out; 2-finger pinch-zoom), never inks. An incoming touch cancels an in-progress stroke (palm rejection).
- **Laser pointer** (`laser` tool, K): ephemeral glow on the overlay, two styles in its .tb-sub (persisted via `style` pref): **hold** (default — stroke stays at full alpha while drawing, whole stroke fades `LASER_HOLD_FADE_MS=450` after release) and **trail** (comet — points expire `LASER_LIFE_MS=700` after drawn). rAF loop `pointer.js#laserFrame` + `overlay.js#drawLaserTrails`. Never committed: no stroke record, no undo, no autosave, nothing in paint.js/bbox/eraser.
- Tools: pen, highlighter, eraser (geometric stroke hit-test), shape (picker kinds: line/arrow/rect/circle/grid/node — triangle/diamond exist in code but are dropped from the picker), text (taps open `ui/textEditor.js`), math (taps open `ui/mathEditor.js`), select (tap/rubber-band move + lock), lasso (point-in-polygon select + lock), hand. (The emoji tool was removed; `emoji` rendering is kept so old objects survive.)
- Node **tree-pull**: with shape=node, dragging from an existing node's rim spawns a child node + connecting edge.
- **Scratch-to-erase** (pen, default on, "⌫ scratch" chip in the pen sub-bar, pref `pen.scratch`): at commit, `eraser.js#isScribble` (path/diag ≥ 3, ≥ 5 sharp reversals, ≥ 12 pts) turns a pen scribble into an erase of whatever it touches (`eraseAt` along the path, undoable via recordUndo). Over empty paper the scribble commits as normal ink. Shift-straight strokes never scratch.
- A DOM brush-ring cursor shows eraser/highlighter/pen size on the page.
- **Clipboard** (`state.js`): Ctrl+C/X/V/D on the selection — internal, session-only, page-local coords (paste works cross-page, +16px offset, pasted copies unlocked + selected, node ids regenerated with edges remapped/dropped). Ctrl+V with an EMPTY stroke clipboard falls through to the window `paste` event, which inserts an OS-clipboard image (screenshot paste) via `insertImageFile`.
- `text`/`math` are single-tap placements (no drag; re-tap to edit). `lock` is tool-agnostic — toggles `locked` on `state.selected` (red ring); shown for select **and** lasso. After a mutation, `main.js#reflectSelection` redraws rings for select+lasso.
- **Resize handles**: selecting a single `text`/`image`/`math`/`emoji` draws 8 handles (`overlay.js#isResizable`/`handlePoint`, `pointer.js#applyResize`). Text side-edges = width, corners/vertical = font scale; image/math corners keep aspect.

### Theming

All UI color/font comes from CSS variables in `css/theme.css`. The **Inter** font is the UI font (`--font-ui`; `--font-mono` is a legacy alias pointing at it — there is no monospace any more). **Excalifont** (vendored handwriting font) is the display font for headings/brands/titles across library, quiz screens, modals, and toolbar accents. Dark theme is `:root[data-theme="dark"]` overriding the same variables (plus `color-scheme: dark` so UA form controls/scrollbars follow); `--ink-strong` (#000 light / #fff dark) is the hover-darken for ink-filled buttons. `ui/theme.js` toggles `data-theme` on `<html>` and persists to localStorage, applied in `main.js` boot. **Dark theme styles the app shell + desk only — the page paper is canvas-drawn white (`renderer.js`/`exporter.js` hardcode `#fff`), kept white so ink stays visible and exports are theme-independent.** Don't drive page/ink colors from the theme.

### Undo / persistence

Per-page in-memory undo/redo stacks in `state.js` (session-only, reset on reload). Autosave is debounced (~1s) and writes the whole open-notebook record to IndexedDB. Image inserts and stroke edits are undoable; PDF/image page imports are not.

localStorage keys: `wb-theme` (light/dark), `wb-tabs` (open notebook tabs + active), `wb-tools` (per-tool prefs), `wb-custom-colors` (user swatches, max 8).

## Conventions

- Match the existing style: ES module `import`/`export`, arrow fns, `const`/`let` (no `var`), `el.append()`, template literals, semicolons.
- Keep it dependency-free at runtime. Two strategies for the few libs used:
  - **Vendored** (offline): `assets/vendor/rough.esm.js` (hand-drawn shapes), `assets/vendor/mathjax-tex-svg.js` (LaTeX→SVG, loaded as a classic `<script>` by `render/mathjax.js`), and the text fonts `assets/fonts/Excalifont-Regular.woff2` (Latin) + `Itim-{thai,latin}.woff2` (Thai handwriting, `@font-face` w/ unicode-range in `theme.css`).
  - **CDN, on-demand only** (never core): jsPDF (`export/pdf.js`), pdf.js (`import/pageImport.js`), KaTeX (`quiz/katex.js` — quiz LaTeX preview only) , highlight.js (`quiz/hljs.js`). Loaded lazily; never make core drawing depend on the network.
- Coordinates passed around are world coordinates unless a variable is explicitly a screen/local one.
- `engine/strokes.js` and `engine/shapes.js` carry the ported geometry; the pixel-eraser clip mode from the original is the only part not yet ported.

### Gotchas that have bitten (do not repeat)
- **`el.style.display = ''` does NOT show** an element whose stylesheet sets `display:none` — clearing the inline style falls back to the `none` rule. Set an explicit value (`'block'`/`'flex'`).
- **The `hidden` attribute loses to any author `display` rule.** A class with `display:flex` keeps a `hidden` element visible. Always pair: `.foo[hidden] { display: none; }` (see `.lib-pop[hidden]`).
- **Reparenting a node invalidates `parent.querySelector` scope.** Wire all event listeners while the node is still under the queried root, then move it (e.g. the ☰ dropdown + `.tb-sub` are built in `.tb`, wired, then appended to `#toolbar` last).
- **Independent CSS transform properties (`translate`/`rotate`/`scale`) compose BEFORE the `transform` property.** Mixing a `scale` class with inline `transform: translate(...)` scales the translation → element jumps. Position with the `translate` *property* instead (see `.brush-cursor`).
- **Equal-specificity CSS overrides follow source order**, not authoring intent — the `.lib-importpop` anchor was silently beaten by the later `.lib-pop` rule; scope overrides (`.lib-impwrap .lib-importpop`) when reusing a styled class.
- Selection rings/handles draw on a **4px-padded bbox** (`overlay.js`); `pointer.js#handleAt` pads identically — change both together or handle grab zones drift at zoom.
- `image`/`math`/`emoji` strokes share the same `{x,y,w,h|size,src}` shape — most pointer/bbox/paint branches treat them together; keep that grouping when extending.
