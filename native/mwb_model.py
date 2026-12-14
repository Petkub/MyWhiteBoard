"""Notebook files for native MyWhiteBoard.

Same on-disk format as the Electron app's file mirror:
~/Documents/MyWhiteBoard/<title>.whiteboard =
  {"format": "mywhiteboard/v1", "exported": ms, "notebook": {id, title, folderId, tags,
   created, updated, current, pages: [...]}}
plus .index.json (id -> file/title/updated) and .trash/ for deleted notebooks.
Here the files ARE the live copy (no database).
"""

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid

NB_DIR = os.environ.get("MWB_NOTEBOOKS_DIR") or os.path.expanduser("~/Documents/MyWhiteBoard")
FORMAT = "mywhiteboard/v1"
PDF_RASTER_W = 794 * 3  # same resolution the web app baked PDF pages at


def now_ms():
    return int(time.time() * 1000)


def _atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _clean(obj):
    """Drop private cache keys (leading '_') before writing."""
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    return obj


# ---------------------------------------------------------------- index

def _index_path():
    return os.path.join(NB_DIR, ".index.json")


def _read_index():
    try:
        with open(_index_path(), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("notebooks", {})
            return data
    except (OSError, ValueError):
        pass
    return {"notebooks": {}}


def _index_set(nb, file, remove=False):
    data = _read_index()
    if remove:
        data["notebooks"].pop(nb["id"], None)
    else:
        data["notebooks"][nb["id"]] = {"file": file, "updated": nb.get("updated", 0),
                                       "title": nb.get("title", "")}
    try:
        _atomic_write(_index_path(), json.dumps(data))
    except OSError:
        pass


# ---------------------------------------------------------------- listing

_meta_cache = {}  # path -> (mtime, meta)


def list_notebooks():
    """[{path, id, title, pages, updated, first_page}] newest first. Cached by mtime."""
    out = []
    try:
        names = os.listdir(NB_DIR)
    except OSError:
        return out
    for name in names:
        if not name.endswith(".whiteboard") or name.startswith("."):
            continue
        path = os.path.join(NB_DIR, name)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        hit = _meta_cache.get(path)
        if hit and hit[0] == mtime:
            out.append(hit[1])
            continue
        try:
            doc = load(path)
        except (OSError, ValueError):
            continue
        nb = doc["notebook"]
        meta = {"path": path, "id": nb.get("id"), "title": nb.get("title") or name[:-11],
                "pages": len(nb.get("pages") or []), "updated": nb.get("updated") or int(mtime * 1000),
                "first_page": (nb.get("pages") or [{}])[0]}
        _meta_cache[path] = (mtime, meta)
        out.append(meta)
    out.sort(key=lambda m: m["updated"], reverse=True)
    return out


# ---------------------------------------------------------------- load / save

def load(path):
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    nb = doc.get("notebook", doc) if isinstance(doc, dict) else None
    if not isinstance(nb, dict) or not isinstance(nb.get("pages"), list):
        raise ValueError("not a MyWhiteBoard notebook")
    if not nb["pages"]:
        nb["pages"].append(blank_page())
    for page in nb["pages"]:
        page.setdefault("strokes", [])
        page.setdefault("bg", "plain")
    nb.setdefault("id", str(uuid.uuid4()))
    nb.setdefault("title", os.path.basename(path)[:-11])
    return {"format": FORMAT, "exported": doc.get("exported", now_ms()), "notebook": nb}


def save(doc, path):
    nb = doc["notebook"]
    nb["updated"] = now_ms()
    doc["exported"] = nb["updated"]
    _atomic_write(path, json.dumps(_clean(doc), ensure_ascii=False, separators=(",", ":")))
    _index_set(nb, os.path.basename(path))


def blank_page(bg="grid", ph=None):
    return {"bg": bg, "ph": ph, "strokes": []}


def _safe_title(title):
    title = re.sub(r'[/\\:*?"<>|\x00-\x1f]', " ", title or "").strip() or "Untitled"
    return title[:120]


def unique_path(title, exclude=None):
    base = _safe_title(title)
    path = os.path.join(NB_DIR, base + ".whiteboard")
    n = 2
    while os.path.exists(path) and path != exclude:
        path = os.path.join(NB_DIR, f"{base} ({n}).whiteboard")
        n += 1
    return path


def create(title, pages):
    t = now_ms()
    nb = {"id": str(uuid.uuid4()), "title": _safe_title(title), "folderId": None, "tags": [],
          "created": t, "updated": t, "current": 0, "pages": pages or [blank_page()]}
    doc = {"format": FORMAT, "exported": t, "notebook": nb}
    path = unique_path(title)
    save(doc, path)
    return path


def rename(path, title):
    doc = load(path)
    doc["notebook"]["title"] = _safe_title(title)
    new_path = unique_path(title, exclude=path)
    save(doc, new_path)
    if new_path != path:
        os.unlink(path)
    return new_path


def delete(path):
    """Move to .trash/ (like the web app) — recoverable by hand."""
    try:
        nb = load(path)["notebook"]
    except (OSError, ValueError):
        nb = None
    trash = os.path.join(NB_DIR, ".trash")
    os.makedirs(trash, exist_ok=True)
    dest = os.path.join(trash, os.path.basename(path))
    if os.path.exists(dest):
        dest = dest[:-11] + f" {now_ms()}.whiteboard"
    shutil.move(path, dest)
    if nb:
        _index_set(nb, None, remove=True)


# ---------------------------------------------------------------- PDF import

def pdf_to_pages(pdf_path, progress=None):
    """Rasterize every PDF page to a JPEG page background (needs poppler-utils).
    progress(done, total) is called from this (worker) thread."""
    info = subprocess.run(["pdfinfo", pdf_path], capture_output=True, text=True, timeout=60)
    m = re.search(r"^Pages:\s+(\d+)", info.stdout, re.M)
    total = int(m.group(1)) if m else 0
    if not total:
        raise ValueError(info.stderr.strip() or "Could not read that PDF")
    pages = []
    with tempfile.TemporaryDirectory(prefix="mwb-pdf-") as tmp:
        for i in range(1, total + 1):
            prefix = os.path.join(tmp, f"p{i}")
            subprocess.run(["pdftoppm", "-f", str(i), "-l", str(i), "-jpeg", "-jpegopt", "quality=85",
                            "-scale-to-x", str(PDF_RASTER_W), "-scale-to-y", "-1", "-singlefile",
                            pdf_path, prefix], check=True, capture_output=True, timeout=120)
            with open(prefix + ".jpg", "rb") as f:
                raw = f.read()
            w, h = _jpeg_size(raw)
            ph = round(794 * h / w) if w else 1123
            pages.append({"bg": "plain", "ph": ph, "strokes": [], "bgImageH": ph,
                          "bgImage": "data:image/jpeg;base64," + base64.b64encode(raw).decode()})
            if progress:
                progress(i, total)
    return pages


def _jpeg_size(raw):
    i = 2
    while i < len(raw) - 9:
        if raw[i] != 0xFF:
            i += 1
            continue
        marker = raw[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(raw[i + 7:i + 9], "big"), int.from_bytes(raw[i + 5:i + 7], "big")
        i += 2 + int.from_bytes(raw[i + 2:i + 4], "big")
    return 0, 0
