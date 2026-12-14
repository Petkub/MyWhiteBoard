// Single stroke -> canvas painter. Shared by the committed renderer and the
// live overlay so on-screen ink matches committed ink exactly.
// Assumes the ctx transform is already world->screen (draw in world coords).

import { fountainStroke, buildPolyline } from '../engine/strokes.js';
import { shapePath, isClosed, nodeCenter, nodeRadius } from '../engine/shapes.js';
import { roughDrawable, renderDrawable, drawArrowHead } from '../engine/rough.js';
import { layoutText, fontString, LINE_RATIO } from '../engine/text.js';
import { mathSrc } from './mathInline.js';
import { get as getImage } from './imageCache.js';

// device px per world px of the surface being painted (canvas scale * dpr, or
// export raster scale). Callers set it before a paint pass so stroke geometry
// is sampled finely enough to stay round at high zoom. `live` marks the
// in-progress overlay pass (redrawn on every pointer move) so fountainStroke
// can trade a little smoothing quality for speed instead of fully
// recomputing the whole stroke-so-far at full quality every single move.
let paintScale = 1;
let paintLive = false;
export function setPaintScale(k, live = false) { paintScale = Math.max(0.1, k || 1); paintLive = !!live; }

export function drawStroke(ctx, s, nodeMap = null) {
  switch (s.tool) {
    case 'pen':
      if (s.style === 'ink') drawInk(ctx, s);
      else if (s.style === 'fountain') drawFountain(ctx, s);
      else strokeLine(ctx, buildPolyline(s, paintScale), s.color, s.size, 1, 'source-over');
      break;
    case 'highlighter':
      strokeLine(ctx, buildPolyline(s, paintScale), s.color, s.size, 0.4, 'multiply');
      break;
    case 'shape':
      drawShape(ctx, s, nodeMap);
      break;
    case 'image':
    case 'math':
      drawImage(ctx, s);
      break;
    case 'text':
      drawText(ctx, s);
      break;
    case 'emoji':
      ctx.font = `${s.size}px "Apple Color Emoji","Segoe UI Emoji","Noto Color Emoji",sans-serif`;
      ctx.textBaseline = 'top';
      ctx.textAlign = 'left';
      ctx.fillText(s.char, s.x, s.y);
      ctx.textBaseline = 'alphabetic';
      break;
    default:
      break;
  }
}

function drawShape(ctx, s, nodeMap) {
  if (s.kind === 'edge') { drawEdge(ctx, s, nodeMap); return; }

  // solid fill (behind) for closed shapes when requested
  if (s.filled && isClosed(s.kind)) {
    const d = shapePath(s.kind, s.a, s.b, { cols: s.cols, rows: s.rows });
    ctx.fillStyle = s.color;
    ctx.fill(new Path2D(d));
  }

  // hand-drawn (rough) outline
  ctx.strokeStyle = s.color;
  ctx.fillStyle = s.color;
  ctx.lineWidth = s.size;
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';
  renderDrawable(ctx, roughDrawable(s));

  // arrowheads
  if (s.kind === 'arrow') {
    const headLen = (s.arrowSize || 14) + s.size * 1.5;
    if (s.arrowEnd !== false) drawArrowHead(ctx, s.a, s.b, headLen, s.color, s.size);
    if (s.arrowStart) drawArrowHead(ctx, s.b, s.a, headLen, s.color, s.size);
  }

  if (s.kind === 'node' && s.label) {
    const cx = (s.a.x + s.b.x) / 2, cy = (s.a.y + s.b.y) / 2;
    ctx.fillStyle = s.color;
    ctx.font = fontString(14);
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(s.label, cx, cy);
    ctx.textAlign = 'start';
    ctx.textBaseline = 'alphabetic';
  }
}

// Edge connects two nodes' rims; skips if either endpoint was erased.
function drawEdge(ctx, s, nodeMap) {
  if (!nodeMap) return;
  const A = nodeMap.get(s.from), B = nodeMap.get(s.to);
  if (!A || !B) return;
  const c1 = nodeCenter(A), c2 = nodeCenter(B);
  const r1 = nodeRadius(A), r2 = nodeRadius(B);
  const dx = c2.x - c1.x, dy = c2.y - c1.y;
  const len = Math.hypot(dx, dy) || 1;
  const ux = dx / len, uy = dy / len;
  ctx.strokeStyle = s.color;
  ctx.lineWidth = s.size;
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(c1.x + ux * r1, c1.y + uy * r1);
  ctx.lineTo(c2.x - ux * r2, c2.y - uy * r2);
  ctx.stroke();
}

function drawImage(ctx, s) {
  const img = getImage(s.src);
  if (img) ctx.drawImage(img, s.x, s.y, s.w, s.h);
  else {
    // placeholder while decoding
    ctx.save();
    ctx.fillStyle = 'rgba(0,0,0,0.05)';
    ctx.fillRect(s.x, s.y, s.w, s.h);
    ctx.restore();
  }
}

// Text with inline $...$ math: words fillText'd, math spans drawn as cached
// MathJax SVGs (light box placeholder while the render/decode is in flight —
// mathInline's onReady and imageCache's ready callback both trigger repaints).
function drawText(ctx, s) {
  const { lines } = layoutText(s.text, s.size, s.w);
  ctx.fillStyle = s.color;
  ctx.font = fontString(s.size);
  ctx.textBaseline = 'top';
  for (const L of lines) {
    const textTop = s.y + L.y + (L.h - s.size * LINE_RATIO) / 2; // center text runs in a math-tall line
    for (const it of L.items) {
      if (it.kind === 'math') {
        const src = mathSrc(it.latex, s.size, s.color);
        const img = src && getImage(src);
        const my = s.y + L.y + (L.h - it.h) / 2;
        if (img) ctx.drawImage(img, s.x + it.x, my, it.w, it.h);
        else {
          ctx.save();
          ctx.globalAlpha = 0.12;
          ctx.fillRect(s.x + it.x, my, it.w, it.h);
          ctx.restore();
        }
      } else if (it.kind === 'word') {
        ctx.fillText(it.str, s.x + it.x, textTop);
      }
    }
  }
  ctx.textBaseline = 'alphabetic';
}

// 'ink' pen — same model as QuickInk (~/.local/share/quickink, render_stroke):
// the raw points ARE the stroke (no resampling; only dequantize() below undoes
// Chromium's whole-pixel rounding), joined by quadratic curves through segment
// midpoints, and only pen pressure changes
// the width. Live and committed geometry are identical, so nothing shifts when
// the pen lifts.
const inkWidth = (size, p) => size * (0.25 + 1.5 * Math.min(1, Math.max(0.05, p)));
// A pen reports pressure 0 on its lift-off samples (pointermove + pointerup);
// read literally that would be a fat dot at every stroke end, so a 0 borrows
// its neighbour's pressure. A stroke with no pressure at all (mouse, or an
// input that never reports it) draws at the base size, like QuickInk's 0.5.
function inkPressures(pts) {
  const ps = pts.map((q) => q.p || 0);
  let last = ps.find((p) => p > 0);
  if (last === undefined) return ps.fill(0.5);
  for (let i = 0; i < ps.length; i++) {
    if (ps[i] > 0) last = ps[i];
    else ps[i] = last;
  }
  return ps;
}
// Electron/Chromium on X11 delivers pen positions rounded to WHOLE screen px,
// while QuickInk (GTK/XI2) gets the tablet's sub-pixel position. At the
// user's usual 2-4x zoom that 1-px grid shows up as a staircase wobble in
// small handwriting — the main reason ink here looked shakier than QuickInk.
// Undo it with a light Gaussian over arc length (sigma = 1.5 grid steps).
// The grid step is measured from the stroke itself (smallest nonzero x/y
// step = 1 screen px at the zoom it was written), so: sub-pixel input gets
// ~no smoothing, the shape doesn't change with view zoom, and old strokes
// improve too. Endpoints stay exactly put, so the live tip never lags the pen.
function dequantize(pts) {
  const n = pts.length;
  if (n < 3) return pts;
  let q = Infinity;
  for (let i = 1; i < n; i++) {
    const dx = Math.abs(pts[i].x - pts[i - 1].x), dy = Math.abs(pts[i].y - pts[i - 1].y);
    if (dx > 1e-6 && dx < q) q = dx;
    if (dy > 1e-6 && dy < q) q = dy;
  }
  if (!Number.isFinite(q)) return pts;
  const sigma = 1.5 * q, reach = 3 * sigma, k = -1 / (2 * sigma * sigma);
  const L = new Array(n);
  L[0] = 0;
  for (let i = 1; i < n; i++) L[i] = L[i - 1] + Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y);
  const out = new Array(n);
  out[0] = pts[0];
  out[n - 1] = pts[n - 1];
  for (let i = 1; i < n - 1; i++) {
    let sx = 0, sy = 0, sw = 0;
    for (let j = i; j >= 0 && L[i] - L[j] <= reach; j--) {
      const w = Math.exp((L[i] - L[j]) ** 2 * k);
      sx += pts[j].x * w; sy += pts[j].y * w; sw += w;
    }
    for (let j = i + 1; j < n && L[j] - L[i] <= reach; j++) {
      const w = Math.exp((L[j] - L[i]) ** 2 * k);
      sx += pts[j].x * w; sy += pts[j].y * w; sw += w;
    }
    out[i] = { x: sx / sw, y: sy / sw };
  }
  return out;
}
function drawInk(ctx, s) {
  if (!s.points.length) return;
  const ps = inkPressures(s.points);
  const pts = dequantize(s.points);
  ctx.fillStyle = s.color;
  ctx.strokeStyle = s.color;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  if (pts.length === 1) {
    ctx.beginPath();
    ctx.arc(pts[0].x, pts[0].y, inkWidth(s.size, ps[0]) / 2, 0, Math.PI * 2);
    ctx.fill();
    return;
  }
  const n = pts.length;
  const mid = (i) => ({ x: (pts[i].x + pts[i + 1].x) / 2, y: (pts[i].y + pts[i + 1].y) / 2 });
  // each piece gets its own width so pressure shows; round caps blend the joins
  // pieces: pts[0]→mid0 (line), mid(i-1)→mid(i) curving through pts[i], mid(n-2)→pts[n-1] (line)
  let start = pts[0];
  for (let i = 0; i < n; i++) {
    const end = i === n - 1 ? pts[n - 1] : mid(i);
    ctx.beginPath();
    ctx.moveTo(start.x, start.y);
    if (i === 0 || i === n - 1) ctx.lineTo(end.x, end.y);
    else ctx.quadraticCurveTo(pts[i].x, pts[i].y, end.x, end.y);
    ctx.lineWidth = inkWidth(s.size, ps[i]);
    ctx.stroke();
    start = end;
  }
}

// Variable-width fountain: each segment is a round-capped capsule; overlapping
// round caps blend at joints -> smooth curves, no barbs at sharp turns.
function drawFountain(ctx, s) {
  const fs = fountainStroke(s, paintScale, paintLive);
  if (!fs) return;
  const { center, widths } = fs;
  ctx.fillStyle = s.color;
  ctx.strokeStyle = s.color;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  if (center.length === 1) {
    ctx.beginPath();
    ctx.arc(center[0].x, center[0].y, Math.max(0.4, widths[0] / 2), 0, Math.PI * 2);
    ctx.fill();
    return;
  }
  for (let i = 0; i < center.length - 1; i++) {
    ctx.beginPath();
    ctx.moveTo(center[i].x, center[i].y);
    ctx.lineTo(center[i + 1].x, center[i + 1].y);
    ctx.lineWidth = (widths[i] + widths[i + 1]) / 2;
    ctx.stroke();
  }
}

function strokeLine(ctx, d, color, size, alpha, comp) {
  if (!d) return;
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.globalCompositeOperation = comp;
  ctx.strokeStyle = color;
  ctx.lineWidth = size;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.stroke(new Path2D(d));
  ctx.restore();
}
