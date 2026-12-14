"""Stroke geometry + page painting for native MyWhiteBoard (pure cairo, no GTK windows).

Coordinates are page units ("world"): a page is PAGE_W wide; page.ph is its height
(None = infinite vertical paper). The stroke records are the same dicts the Electron
app stores in .whiteboard files, so both apps read each other's notebooks.

New pen ink uses QuickInk's model (style 'ink'): raw sub-pixel points joined by
quadratic curves through segment midpoints, width = size * (0.25 + 1.5 * pressure).
Older 'fountain' / 'ballpoint' ink is drawn with a port of the Electron app's
geometry so existing notes keep their look.
"""

import base64
import urllib.parse
import math

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, Pango, PangoCairo  # noqa: E402

PAGE_W = 794
GAP = 28                     # paper pattern spacing (grid / dotted / lined)
HIGHLIGHT_ALPHA = 0.4


def hex_rgb(color):
    color = (color or "#111111").lstrip("#")
    if len(color) == 3:
        color = "".join(c * 2 for c in color)
    try:
        return tuple(int(color[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except ValueError:
        return (0.07, 0.07, 0.07)


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


# ----------------------------------------------------------------------------
# Caches. Keyed by id() of the stroke/page dict, holding the dict itself so the
# id can't be reused while the entry lives. Drop entries when a stroke changes.
# ----------------------------------------------------------------------------

class Cache:
    def __init__(self):
        self.geom = {}
        self.images = {}

    def clear(self):
        self.geom.clear()
        self.images.clear()

    def forget(self, obj):
        self.geom.pop(id(obj), None)

    def geometry(self, s, build):
        hit = self.geom.get(id(s))
        if hit is not None and hit[0] is s:
            return hit[1]
        g = build(s)
        self.geom[id(s)] = (s, g)
        return g

    def image(self, owner, src, w=None, h=None):
        """Decode a data: URL once -> (cairo surface, width, height) or None.
        owner=None keys by the src itself, so a moved (copied) picture isn't re-decoded."""
        if owner is None:
            hit = self.images.get(src)
            if hit is None:
                hit = self.images[src] = (None, decode_image(src))
            return hit[1]
        key = (id(owner), src[:64], w, h)
        hit = self.images.get(key)
        if hit is not None and hit[0] is owner:
            return hit[1]
        surf = decode_image(src, w, h)
        self.images[key] = (owner, surf)
        return surf


def decode_image(src, w=None, h=None):
    try:
        head, data = src.split(",", 1)
        raw = base64.b64decode(data) if ";base64" in head else \
            urllib.parse.unquote(data).encode()
        loader = GdkPixbuf.PixbufLoader()
        if w and h and "svg" in head:
            # vector math: rasterize at 2x the box so it stays sharp when zoomed a bit
            loader.connect("size-prepared", lambda ld, _w, _h: ld.set_size(int(w * 2), int(h * 2)))
        loader.write(raw)
        loader.close()
        pixbuf = loader.get_pixbuf()
        surf = Gdk.cairo_surface_create_from_pixbuf(pixbuf, 1, None)
        return surf, pixbuf.get_width(), pixbuf.get_height()
    except Exception:  # noqa: BLE001 — a broken image must never break a page
        return None


PICTURE_MAX = 2400  # longest side kept, in pixels (a pasted 4K screenshot gets halved)


def encode_picture(raw=None, pixbuf=None):
    """Image file bytes or a clipboard Pixbuf -> (data URL, width, height), upright and at
    most PICTURE_MAX px. JPEG stays JPEG; everything else (screenshots) becomes PNG.
    Raises ValueError if it isn't an image GdkPixbuf can read."""
    mime = None
    if raw is not None:
        loader = GdkPixbuf.PixbufLoader()
        try:
            loader.write(raw)
            loader.close()
        except Exception as e:  # noqa: BLE001
            raise ValueError("Not an image this app can read") from e
        pixbuf = loader.get_pixbuf()
        fmt = loader.get_format()
        mime = fmt.get_mime_types()[0] if fmt and fmt.get_mime_types() else None
        if pixbuf is None:
            raise ValueError("Not an image this app can read")
    upright = pixbuf.apply_embedded_orientation() or pixbuf
    w, h = upright.get_width(), upright.get_height()
    k = min(1.0, PICTURE_MAX / max(w, h))
    if k < 1:
        w, h = max(1, round(w * k)), max(1, round(h * k))
        upright = upright.scale_simple(w, h, GdkPixbuf.InterpType.HYPER)
    if raw is not None and upright is pixbuf and mime in ("image/png", "image/jpeg"):
        data = raw  # unchanged: keep the original bytes
    elif mime == "image/jpeg" and not upright.get_has_alpha():
        mime, data = "image/jpeg", upright.save_to_bufferv("jpeg", ["quality"], ["90"])[1]
    else:
        mime, data = "image/png", upright.save_to_bufferv("png", [], [])[1]
        if len(data) > 3_000_000 and not upright.get_has_alpha():  # a photo pasted as PNG
            mime, data = "image/jpeg", upright.save_to_bufferv("jpeg", ["quality"], ["90"])[1]
    return f"data:{mime};base64," + base64.b64encode(data).decode(), w, h


# ----------------------------------------------------------------------------
# 'ink' — QuickInk's pen
# ----------------------------------------------------------------------------

def ink_width(size, p):
    return size * (0.25 + 1.5 * clamp(p, 0.05, 1.0))


def ink_pressures(pts):
    """Pens report pressure 0 on lift-off samples; a 0 borrows its neighbour's value.
    A stroke with no pressure at all (mouse) draws at the base width, like QuickInk."""
    ps = [p.get("p") or 0 for p in pts]
    last = next((p for p in ps if p > 0), None)
    if last is None:
        return [0.5] * len(ps)
    for i, p in enumerate(ps):
        if p > 0:
            last = p
        else:
            ps[i] = last
    return ps


def dequantize(xy):
    """Ink written in the Electron app has positions rounded to whole screen pixels
    (Chromium on X11), which shows as a staircase wobble. Smooth that 1-px grid away
    with a small Gaussian over arc length; the grid step is read from the stroke
    itself, so sub-pixel ink (written here) is left untouched. Endpoints stay put."""
    n = len(xy)
    if n < 3:
        return xy
    q = math.inf
    for i in range(1, n):
        dx, dy = abs(xy[i][0] - xy[i - 1][0]), abs(xy[i][1] - xy[i - 1][1])
        if 1e-6 < dx < q:
            q = dx
        if 1e-6 < dy < q:
            q = dy
    if q == math.inf or q < 0.02:
        return xy
    sigma = 1.5 * q
    reach, k = 3 * sigma, -1 / (2 * sigma * sigma)
    L = [0.0] * n
    for i in range(1, n):
        L[i] = L[i - 1] + math.hypot(xy[i][0] - xy[i - 1][0], xy[i][1] - xy[i - 1][1])
    out = [xy[0]]
    for i in range(1, n - 1):
        sx = sy = sw = 0.0
        j = i
        while j >= 0 and L[i] - L[j] <= reach:
            w = math.exp((L[i] - L[j]) ** 2 * k)
            sx += xy[j][0] * w; sy += xy[j][1] * w; sw += w
            j -= 1
        j = i + 1
        while j < n and L[j] - L[i] <= reach:
            w = math.exp((L[j] - L[i]) ** 2 * k)
            sx += xy[j][0] * w; sy += xy[j][1] * w; sw += w
            j += 1
        out.append((sx / sw, sy / sw))
    out.append(xy[-1])
    return out


def ink_geometry(s):
    """-> list of pieces (start, ctrl|None, end, width): QuickInk's render_stroke."""
    pts = s.get("points") or []
    if not pts:
        return []
    ps = ink_pressures(pts)
    size = s.get("size") or 1
    xy = dequantize([(p["x"], p["y"]) for p in pts])
    n = len(xy)
    if n == 1:
        return [(xy[0], None, xy[0], ink_width(size, ps[0]))]
    mids = [((xy[i][0] + xy[i + 1][0]) / 2, (xy[i][1] + xy[i + 1][1]) / 2) for i in range(n - 1)]
    pieces = [(xy[0], None, mids[0], ink_width(size, ps[0]))]
    for i in range(1, n - 1):
        pieces.append((mids[i - 1], xy[i], mids[i], ink_width(size, ps[i])))
    pieces.append((mids[-1], None, xy[-1], ink_width(size, ps[-1])))
    return pieces


def draw_pieces(cr, pieces):
    """Variable-width centreline with round caps. Neighbouring pieces whose widths
    are within ~3% share one cairo path (far fewer stroke() calls, same look)."""
    if not pieces:
        return
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    if len(pieces) == 1 and pieces[0][0] == pieces[0][2]:
        (x, y), _c, _e, w = pieces[0]
        cr.arc(x, y, w / 2, 0, math.tau)
        cr.fill()
        return
    cur_w = None
    for start, ctrl, end, w in pieces:
        if cur_w is None or abs(w - cur_w) > cur_w * 0.03:
            if cur_w is not None:
                cr.set_line_width(cur_w)
                cr.stroke()
            cur_w = w
            cr.move_to(*start)
        if ctrl:
            c1 = (start[0] + 2 / 3 * (ctrl[0] - start[0]), start[1] + 2 / 3 * (ctrl[1] - start[1]))
            c2 = (end[0] + 2 / 3 * (ctrl[0] - end[0]), end[1] + 2 / 3 * (ctrl[1] - end[1]))
            cr.curve_to(*c1, *c2, *end)
        else:
            cr.line_to(*end)
    cr.set_line_width(cur_w)
    cr.stroke()


# ----------------------------------------------------------------------------
# Port of the Electron app's engine/strokes.js (fountain + ballpoint/highlighter)
# ----------------------------------------------------------------------------

def _cr_param(a, b):
    return max(math.hypot(b[0] - a[0], b[1] - a[1]), 1e-4) ** 0.5


def _centripetal(p0, p1, p2, p3, u):
    t0 = 0.0
    t1 = t0 + _cr_param(p0, p1)
    t2 = t1 + _cr_param(p1, p2)
    t3 = t2 + _cr_param(p2, p3)
    t = t1 + (t2 - t1) * u

    def mix(ta, tb, pa, pb):
        d = (tb - ta) or 1e-6
        return ((tb - t) / d * pa[0] + (t - ta) / d * pb[0], (tb - t) / d * pa[1] + (t - ta) / d * pb[1])
    a1, a2, a3 = mix(t0, t1, p0, p1), mix(t1, t2, p1, p2), mix(t2, t3, p2, p3)
    b1, b2 = mix(t0, t2, a1, a2), mix(t1, t3, a2, a3)
    return mix(t1, t2, b1, b2)


def resample_centerline(pts, sharpness, step):
    """pts: [(x, y, t, p)] -> evenly spaced [(x, y, t, p)] along a centripetal
    Catmull-Rom spline (blended toward the chord by sharpness)."""
    if len(pts) < 2:
        return list(pts)
    sharp = clamp(sharpness, 0, 1)
    out = [pts[0]]
    leftover = 0.0
    n = len(pts)
    for i in range(n - 1):
        p0 = pts[i - 1] if i > 0 else pts[i]
        p1, p2 = pts[i], pts[i + 1]
        p3 = pts[i + 2] if i + 2 < n else p2
        chord = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        samples = max(2, math.ceil(chord / step) * 2)
        px, py = p1[0], p1[1]
        for j in range(1, samples + 1):
            u = j / samples
            sx, sy = _centripetal(p0, p1, p2, p3, u)
            x = (p1[0] + (p2[0] - p1[0]) * u) * sharp + sx * (1 - sharp)
            y = (p1[1] + (p2[1] - p1[1]) * u) * sharp + sy * (1 - sharp)
            leftover += math.hypot(x - px, y - py)
            if leftover >= step:
                out.append((x, y, p1[2] + (p2[2] - p1[2]) * u, p1[3] + (p2[3] - p1[3]) * u))
                leftover -= step
            px, py = x, y
    out.append(pts[-1])
    return out


def _smooth_array(arr, window):
    r = window // 2
    n = len(arr)
    out = [0.0] * n
    for i in range(n):
        lo, hi = max(0, i - r), min(n, i + r + 1)
        out[i] = sum(arr[lo:hi]) / (hi - lo)
    return out


def _smooth_positions(c, passes):
    for _ in range(passes):
        prev = [(p[0], p[1]) for p in c]
        for i in range(1, len(c) - 1):
            ax, ay = prev[i][0] - prev[i - 1][0], prev[i][1] - prev[i - 1][1]
            bx, by = prev[i + 1][0] - prev[i][0], prev[i + 1][1] - prev[i][1]
            cos = (ax * bx + ay * by) / ((math.hypot(ax, ay) or 1) * (math.hypot(bx, by) or 1))
            if cos < 0.3:
                continue
            c[i][0] = (prev[i - 1][0] + prev[i][0] * 2 + prev[i + 1][0]) / 4
            c[i][1] = (prev[i - 1][1] + prev[i][1] * 2 + prev[i + 1][1]) / 4


def _raw(s):
    return [(p["x"], p["y"], p.get("t") or 0, p.get("p") or 0) for p in s.get("points") or []]


def fountain_geometry(s, px_scale=2.0):
    raw = _raw(s)
    base = s.get("size") or 1
    if not raw:
        return []
    if len(raw) == 1:
        x, y = raw[0][:2]
        return [((x, y), None, (x, y), max(0.8, base))]
    step = 1.6
    center = [list(p) for p in resample_centerline(raw, s.get("sharpness", 0.3) or 0.3, step)]
    if len(center) < 2:
        x, y = center[0][:2]
        return [((x, y), None, (x, y), base)]
    _smooth_positions(center, 4)
    n = len(center)
    nib = -math.pi / 4
    sin_n, cos_n = math.sin(nib), math.cos(nib)
    thin_w, thick_w = base * 0.45, base * 1.5
    taper = clamp(s.get("taper", 0.7) if s.get("taper") is not None else 0.7, 0, 1)
    K = max(1, round(4.8 / step))
    vel = []
    for i in range(n):
        a, b = center[max(0, i - 1)], center[min(n - 1, i + 1)]
        dt = max(1, b[2] - a[2])
        vel.append(math.hypot(b[0] - a[0], b[1] - a[1]) / dt * px_scale)
    vel = _smooth_array(vel, max(3, round(9.6 / step)) | 1)
    taper_range = min(round(12.8 / step), int(n * 0.14))
    widths = []
    for i in range(n):
        a, b = center[max(0, i - K)], center[min(n - 1, i + K)]
        tx, ty = b[0] - a[0], b[1] - a[1]
        ln = math.hypot(tx, ty) or 1
        ux, uy = tx / ln, ty / ln
        contrast = abs(ux * sin_n - uy * cos_n)
        contrast = contrast * contrast * (3 - 2 * contrast)
        slow = clamp(1 - vel[i] / 0.5, 0, 1)
        slow = slow * slow * (3 - 2 * slow)
        w = thin_w + (thick_w - thin_w) * (contrast * 0.6 + slow * 0.4)
        pr = center[i][3]
        if pr > 0:
            w = thin_w + (thick_w - thin_w) * pr
        if taper_range > 0:
            t_end = min(clamp(i / taper_range, 0, 1), clamp((n - 1 - i) / taper_range, 0, 1))
            w *= 1 - taper * (1 - t_end)
        widths.append(max(0.2, w))
    widths = _smooth_array(widths, max(3, round(4.8 / step)) | 1)
    return [((center[i][0], center[i][1]), None, (center[i + 1][0], center[i + 1][1]),
             (widths[i] + widths[i + 1]) / 2) for i in range(n - 1)]


def polyline_geometry(s):
    pts = resample_centerline(_raw(s), s.get("sharpness", 0.3) or 0.3, 2.0)
    return [(p[0], p[1]) for p in pts]


# ----------------------------------------------------------------------------
# Stroke bounds / hit testing
# ----------------------------------------------------------------------------

_BOUNDS = {}  # id(stroke) -> (stroke, key, bounds): bounds cost a pass over every point


def stroke_bounds(s):
    pts = s.get("points")
    if pts:
        key = (len(pts), pts[-1]["x"], pts[-1]["y"], s.get("size"))
    elif "a" in s and "b" in s:
        key = (s["a"]["x"], s["a"]["y"], s["b"]["x"], s["b"]["y"], s.get("size"), s.get("kind"))
    else:
        return _stroke_bounds(s)
    hit = _BOUNDS.get(id(s))
    if hit is not None and hit[0] is s and hit[1] == key:
        return hit[2]
    if len(_BOUNDS) > 200000:
        _BOUNDS.clear()
    b = _stroke_bounds(s)
    _BOUNDS[id(s)] = (s, key, b)
    return b


def _stroke_bounds(s):
    tool = s.get("tool")
    if tool in ("image", "math"):
        return (s["x"], s["y"], s["x"] + s["w"], s["y"] + s["h"])
    if tool == "emoji":
        return (s["x"], s["y"], s["x"] + s["size"], s["y"] + s["size"])
    if tool == "text":
        h = (s.get("size") or 20) * 1.4 * max(1, (s.get("text") or "").count("\n") + 1) + 40
        return (s["x"], s["y"], s["x"] + (s.get("w") or 200), s["y"] + h)
    if tool == "shape":
        if s.get("kind") == "edge":
            return (-1e9, -1e9, 1e9, 1e9)  # resolved at draw time; never culled
        pad = (s.get("size") or 1) + 2 + (s.get("arrowSize") or 14) * (s.get("kind") == "arrow")
        a, b = s["a"], s["b"]
        if s.get("kind") == "node":
            r = max(14, math.hypot(b["x"] - a["x"], b["y"] - a["y"]) / 2)
            cx, cy = (a["x"] + b["x"]) / 2, (a["y"] + b["y"]) / 2
            return (cx - r - pad, cy - r - pad, cx + r + pad, cy + r + pad)
        return (min(a["x"], b["x"]) - pad, min(a["y"], b["y"]) - pad,
                max(a["x"], b["x"]) + pad, max(a["y"], b["y"]) + pad)
    pts = s.get("points") or []
    if not pts:
        return (0, 0, 0, 0)
    xs = [p["x"] for p in pts]
    ys = [p["y"] for p in pts]
    pad = (s.get("size") or 1) * 1.8 + 2
    return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


def _seg_dist(px, py, a, b):
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    ln = dx * dx + dy * dy
    t = 0 if ln == 0 else clamp(((px - ax) * dx + (py - ay) * dy) / ln, 0, 1)
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def shape_outline(s):
    a, b = s["a"], s["b"]
    x0, y0, x1, y1 = a["x"], a["y"], b["x"], b["y"]
    kind = s.get("kind")
    if kind in ("rect", "grid"):
        segs = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
        lines = [segs]
        if kind == "grid":
            cols, rows = max(1, s.get("cols") or 4), max(1, s.get("rows") or 4)
            lx, ly, w, h = min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0)
            lines += [[(lx + w * i / cols, ly), (lx + w * i / cols, ly + h)] for i in range(1, cols)]
            lines += [[(lx, ly + h * j / rows), (lx + w, ly + h * j / rows)] for j in range(1, rows)]
        return lines
    if kind in ("circle", "node"):
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if kind == "node":
            rx = ry = max(14, math.hypot(x1 - x0, y1 - y0) / 2)
        else:
            rx, ry = abs(x1 - x0) / 2, abs(y1 - y0) / 2
        return [[(cx + rx * math.cos(t), cy + ry * math.sin(t)) for t in (i * math.tau / 48 for i in range(49))]]
    if kind == "triangle":
        lx, rx_ = min(x0, x1), max(x0, x1)
        yt, yb = min(y0, y1), max(y0, y1)
        return [[((lx + rx_) / 2, yt), (rx_, yb), (lx, yb), ((lx + rx_) / 2, yt)]]
    if kind == "diamond":
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        lx, rx_, yt, yb = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        return [[(cx, yt), (rx_, cy), (cx, yb), (lx, cy), (cx, yt)]]
    return [[(x0, y0), (x1, y1)]]


def stroke_hit(s, x, y, radius, include_locked=False):
    """Eraser test. Only ink and shapes erase; pictures/text/math are left alone, and
    locked strokes never erase."""
    tool = s.get("tool")
    if (s.get("locked") and not include_locked) or tool not in ("pen", "highlighter", "shape"):
        return False
    if tool == "shape" and s.get("kind") == "edge":
        return False
    x0, y0, x1, y1 = stroke_bounds(s)
    if x < x0 - radius or x > x1 + radius or y < y0 - radius or y > y1 + radius:
        return False
    reach = radius + (s.get("size") or 1) / 2
    if tool == "shape":
        lines = shape_outline(s)
    else:
        lines = [[(p["x"], p["y"]) for p in s["points"]]]
    for line in lines:
        if len(line) == 1 and math.hypot(line[0][0] - x, line[0][1] - y) <= reach:
            return True
        for a, b in zip(line, line[1:]):
            if _seg_dist(x, y, a, b) <= reach:
                return True
    return False


def _seg_seg_dist(a, b, c, d):
    """Shortest distance between segments a-b and c-d."""
    (ax, ay), (bx, by), (cx, cy), (dx, dy) = a, b, c, d
    ux, uy, vx, vy = bx - ax, by - ay, dx - cx, dy - cy
    den = ux * vy - uy * vx
    if den:
        wx, wy = cx - ax, cy - ay
        t = (wx * vy - wy * vx) / den
        u = (wx * uy - wy * ux) / den
        if 0 <= t <= 1 and 0 <= u <= 1:
            return 0.0  # they cross
    return min(_seg_dist(ax, ay, c, d), _seg_dist(bx, by, c, d),
               _seg_dist(cx, cy, a, b), _seg_dist(dx, dy, a, b))


def erase_hits(strokes, a, b, radius):
    """Strokes the eraser touches while moving from a to b (page units), same rules as
    stroke_hit. A bounding-box test first, so only ink near the eraser costs anything."""
    ex0, ex1 = min(a[0], b[0]) - radius, max(a[0], b[0]) + radius
    ey0, ey1 = min(a[1], b[1]) - radius, max(a[1], b[1]) + radius
    hits = []
    for s in strokes:
        tool = s.get("tool")
        if s.get("locked") or tool not in ("pen", "highlighter", "shape"):
            continue
        if tool == "shape" and s.get("kind") == "edge":
            continue
        x0, y0, x1, y1 = stroke_bounds(s)
        if x1 < ex0 or x0 > ex1 or y1 < ey0 or y0 > ey1:
            continue
        reach = radius + (s.get("size") or 1) / 2
        lines = shape_outline(s) if tool == "shape" else [[(p["x"], p["y"]) for p in s["points"]]]
        lo_x, hi_x, lo_y, hi_y = ex0 - reach, ex1 + reach, ey0 - reach, ey1 + reach
        done = False
        for line in lines:
            if len(line) == 1:
                line = line * 2
            for p, q in zip(line, line[1:]):
                if (max(p[0], q[0]) < lo_x or min(p[0], q[0]) > hi_x
                        or max(p[1], q[1]) < lo_y or min(p[1], q[1]) > hi_y):
                    continue
                if _seg_seg_dist(a, b, p, q) <= reach:
                    done = True
                    break
            if done:
                break
        if done:
            hits.append(s)
    return hits


def _seg_in_rect(a, b, rect):
    """Does segment a-b touch the axis-aligned rect (x0, y0, x1, y1)? (Liang–Barsky)"""
    (ax, ay), (bx, by) = a, b
    x0, y0, x1, y1 = rect
    t0, t1 = 0.0, 1.0
    dx, dy = bx - ax, by - ay
    for p, q in ((-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)):
        if p == 0:
            if q < 0:
                return False
        else:
            t = q / p
            if p < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
            if t0 > t1:
                return False
    return True


def stroke_in_rect(s, rect):
    """Lock tool: does any part of the stroke lie inside rect (page units)? Ink and
    shapes test their actual lines; pictures / text / math test their box."""
    x0, y0, x1, y1 = rect
    bx0, by0, bx1, by1 = stroke_bounds(s)
    if bx1 < x0 or bx0 > x1 or by1 < y0 or by0 > y1:
        return False
    tool = s.get("tool")
    if tool == "shape" and s.get("kind") == "edge":
        return False
    if tool not in ("pen", "highlighter", "shape"):
        return True
    lines = shape_outline(s) if tool == "shape" else [[(p["x"], p["y"]) for p in s["points"]]]
    for line in lines:
        if len(line) == 1 and x0 <= line[0][0] <= x1 and y0 <= line[0][1] <= y1:
            return True
        if any(_seg_in_rect(a, b, rect) for a, b in zip(line, line[1:])):
            return True
    return False


def stroke_at(s, x, y, radius):
    """Lock tool click: is (x, y) on this stroke? Any kind, locked or not."""
    tool = s.get("tool")
    if tool in ("pen", "highlighter", "shape"):
        return stroke_hit(s, x, y, radius, include_locked=True)
    if tool in ("image", "math", "text", "emoji"):
        bx0, by0, bx1, by1 = stroke_bounds(s)
        return bx0 <= x <= bx1 and by0 <= y <= by1
    return False


def translate_stroke(s, dx, dy):
    """In-place move (caller copies the dict first if it's referenced by undo)."""
    if "points" in s:
        s["points"] = [dict(p, x=p["x"] + dx, y=p["y"] + dy) for p in s["points"]]
    for k in ("a", "b"):
        if k in s:
            s[k] = {"x": s[k]["x"] + dx, "y": s[k]["y"] + dy}
    if "x" in s and "points" not in s:
        s["x"] += dx
        s["y"] += dy


# ----------------------------------------------------------------------------
# Painting
# ----------------------------------------------------------------------------

def _arrow_head(cr, a, b, head, width):
    ang = math.atan2(b["y"] - a["y"], b["x"] - a["x"])
    cr.set_line_width(width)
    for side in (-1, 1):
        cr.move_to(b["x"], b["y"])
        cr.line_to(b["x"] - head * math.cos(ang + side * 0.45), b["y"] - head * math.sin(ang + side * 0.45))
    cr.stroke()


def draw_shape(cr, s, node_map):
    r, g, b = hex_rgb(s.get("color"))
    cr.set_source_rgb(r, g, b)
    width = s.get("size") or 2
    cr.set_line_width(width)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    kind = s.get("kind")
    if kind == "edge":
        A, B = node_map.get(s.get("from")), node_map.get(s.get("to"))
        if not A or not B:
            return
        (c1x, c1y), (c2x, c2y) = _node_center(A), _node_center(B)
        r1, r2 = _node_radius(A), _node_radius(B)
        ln = math.hypot(c2x - c1x, c2y - c1y) or 1
        ux, uy = (c2x - c1x) / ln, (c2y - c1y) / ln
        cr.move_to(c1x + ux * r1, c1y + uy * r1)
        cr.line_to(c2x - ux * r2, c2y - uy * r2)
        cr.stroke()
        return
    lines = shape_outline(s)
    if s.get("filled") and kind not in ("line", "arrow"):
        cr.move_to(*lines[0][0])
        for p in lines[0][1:]:
            cr.line_to(*p)
        cr.close_path()
        cr.fill()
    for line in lines:
        cr.move_to(*line[0])
        for p in line[1:]:
            cr.line_to(*p)
    cr.stroke()
    if kind == "arrow":
        head = (s.get("arrowSize") or 14) + width * 1.5
        if s.get("arrowEnd") is not False:
            _arrow_head(cr, s["a"], s["b"], head, width)
        if s.get("arrowStart"):
            _arrow_head(cr, s["b"], s["a"], head, width)
    if kind == "node" and s.get("label"):
        cx, cy = _node_center(s)
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription.from_string("Sans 10.5"))
        layout.set_text(s["label"], -1)
        w, h = layout.get_pixel_size()
        cr.move_to(cx - w / 2, cy - h / 2)
        PangoCairo.show_layout(cr, layout)


def _node_center(s):
    return ((s["a"]["x"] + s["b"]["x"]) / 2, (s["a"]["y"] + s["b"]["y"]) / 2)


def _node_radius(s):
    return max(14, math.hypot(s["b"]["x"] - s["a"]["x"], s["b"]["y"] - s["a"]["y"]) / 2)


def draw_text(cr, s):
    r, g, b = hex_rgb(s.get("color"))
    cr.set_source_rgb(r, g, b)
    layout = PangoCairo.create_layout(cr)
    font = Pango.FontDescription.from_string("Excalifont, Itim, Sans")
    font.set_absolute_size((s.get("size") or 20) * Pango.SCALE)
    layout.set_font_description(font)
    layout.set_width(int((s.get("w") or 200) * Pango.SCALE))
    layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    layout.set_text(s.get("text") or "", -1)
    cr.move_to(s["x"], s["y"])
    PangoCairo.show_layout(cr, layout)


def draw_picture(cr, s, cache):
    if s.get("tool") == "math":
        hit = cache.image(s, s.get("src") or "", s.get("w"), s.get("h"))
    else:
        hit = cache.image(None, s.get("src") or "")
    if not hit:
        cr.set_source_rgba(0, 0, 0, 0.05)
        cr.rectangle(s["x"], s["y"], s["w"], s["h"])
        cr.fill()
        return
    surf, iw, ih = hit
    cr.save()
    cr.translate(s["x"], s["y"])
    cr.scale(s["w"] / iw, s["h"] / ih)
    cr.set_source_surface(surf, 0, 0)
    cr.get_source().set_filter(cairo.FILTER_GOOD)
    cr.paint()
    cr.restore()


def draw_stroke(cr, s, cache, node_map=None):
    tool = s.get("tool")
    if tool == "pen":
        cr.set_source_rgb(*hex_rgb(s.get("color")))
        style = s.get("style")
        if style == "fountain":
            draw_pieces(cr, cache.geometry(s, fountain_geometry))
        elif style == "ballpoint" or (style != "ink" and style is not None):
            _polyline(cr, cache.geometry(s, polyline_geometry), s.get("size") or 1)
        else:
            draw_pieces(cr, cache.geometry(s, ink_geometry))
    elif tool == "highlighter":
        cr.save()
        cr.set_operator(cairo.OPERATOR_MULTIPLY)
        r, g, b = hex_rgb(s.get("color"))
        cr.set_source_rgba(r, g, b, HIGHLIGHT_ALPHA)
        _polyline(cr, cache.geometry(s, polyline_geometry), s.get("size") or 12)
        cr.restore()
    elif tool == "shape":
        draw_shape(cr, s, node_map or {})
    elif tool in ("image", "math"):
        draw_picture(cr, s, cache)
    elif tool == "text":
        draw_text(cr, s)
    elif tool == "emoji":
        layout = PangoCairo.create_layout(cr)
        font = Pango.FontDescription.from_string("Noto Color Emoji")
        font.set_absolute_size((s.get("size") or 32) * Pango.SCALE * 0.85)
        layout.set_font_description(font)
        layout.set_text(s.get("char") or "", -1)
        cr.move_to(s["x"], s["y"])
        PangoCairo.show_layout(cr, layout)


def _polyline(cr, pts, width):
    if not pts:
        return
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_line_width(width)
    cr.move_to(*pts[0])
    if len(pts) == 1:
        cr.line_to(*pts[0])
    for p in pts[1:]:
        cr.line_to(*p)
    cr.stroke()


def node_map_of(strokes):
    return {s["id"]: s for s in strokes if s.get("tool") == "shape" and s.get("kind") == "node" and s.get("id")}


def page_height(page):
    return page.get("ph") or None


def paint_paper(cr, page, region, cache, scale):
    """Paper fill + PDF/image background or ruled pattern, inside region (page units)."""
    x0, y0, x1, y1 = region
    cr.set_source_rgb(*hex_rgb(page.get("paperColor") or "#ffffff"))
    cr.rectangle(x0, y0, x1 - x0, y1 - y0)
    cr.fill()
    if page.get("bgImage"):
        hit = cache.image(page, page["bgImage"])
        if hit:
            surf, iw, ih = hit
            h = page.get("bgImageH") or PAGE_W * ih / iw
            cr.save()
            cr.rectangle(x0, y0, x1 - x0, y1 - y0)
            cr.clip()
            cr.scale(PAGE_W / iw, h / ih)
            cr.set_source_surface(surf, 0, 0)
            cr.get_source().set_filter(cairo.FILTER_GOOD)
            cr.paint()
            cr.restore()
        return
    bg = page.get("bg") or "plain"
    if bg == "plain":
        return
    hair = 1 / scale
    cr.save()
    cr.rectangle(x0, y0, x1 - x0, y1 - y0)
    cr.clip()
    first = math.floor(y0 / GAP) * GAP
    if bg in ("lined", "grid"):
        cr.set_line_width(hair)
        y = first
        while y <= y1:
            cr.move_to(0, y); cr.line_to(PAGE_W, y)
            y += GAP
        if bg == "grid":
            x = 0
            while x <= PAGE_W:
                cr.move_to(x, y0); cr.line_to(x, y1)
                x += GAP
        cr.set_source_rgb(*hex_rgb("#cdd7e5" if bg == "lined" else "#dde6f0"))
        cr.stroke()
        if bg == "lined":
            cr.set_source_rgb(*hex_rgb("#f2b8b8"))
            cr.move_to(56, y0); cr.line_to(56, y1)
            cr.stroke()
    elif bg == "dotted":
        r = clamp(1.1 / scale, 0.6, 2)
        cr.set_source_rgb(*hex_rgb("#c4cedd"))
        y = first
        while y <= y1:
            x = GAP
            while x < PAGE_W:
                cr.arc(x, y, r, 0, math.tau)
                cr.close_path()
                x += GAP
            y += GAP
        cr.fill()
    cr.restore()


def paint_page(cr, page, region, cache, scale, skip=None):
    """Everything on one page within region (page units). cr is already in page units.
    skip: a stroke to leave out (a picture being dragged is drawn live instead)."""
    paint_paper(cr, page, region, cache, scale)
    strokes = [s for s in page.get("strokes") or [] if s is not skip]
    node_map = node_map_of(strokes)
    x0, y0, x1, y1 = region
    for s in strokes:
        if s.get("tool") == "shape" and s.get("kind") == "edge":
            draw_stroke(cr, s, cache, node_map)  # edges under nodes, like the web app
    for s in strokes:
        if s.get("tool") == "shape" and s.get("kind") == "edge":
            continue
        bx0, by0, bx1, by1 = stroke_bounds(s)
        if bx1 < x0 or bx0 > x1 or by1 < y0 or by0 > y1:
            continue
        draw_stroke(cr, s, cache, node_map)


def content_bottom(page):
    bottom = 0
    for s in page.get("strokes") or []:
        b = stroke_bounds(s)
        if b[3] < 1e8:
            bottom = max(bottom, b[3])
    return bottom


def export_pdf(path, pages, cache):
    """Every page at its real size (infinite pages: down to their lowest ink)."""
    surf = None
    for page in pages:
        h = page_height(page) or max(1123, content_bottom(page) + 40)
        if surf is None:
            surf = cairo.PDFSurface(path, PAGE_W, h)
        else:
            surf.set_size(PAGE_W, h)
        cr = cairo.Context(surf)
        paint_page(cr, page, (0, 0, PAGE_W, h), cache, 1.0)
        cr.show_page()
    if surf:
        surf.finish()


def render_thumbnail(page, width, cache):
    """A small PNG-able surface of one page, for the library."""
    h_page = page_height(page) or min(1123, max(447, content_bottom(page) + 40))
    scale = width / PAGE_W
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, width, max(1, int(h_page * scale)))
    cr = cairo.Context(surf)
    cr.scale(scale, scale)
    paint_page(cr, page, (0, 0, PAGE_W, h_page), cache, scale)
    return surf
