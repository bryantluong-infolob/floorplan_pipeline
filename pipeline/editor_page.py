"""The edit page's markup, styles and script (served by web.py at /edit/<doc>/<floor>)."""

EDITOR_CSS = r"""
<style>
.editor-page { max-width: none; padding: 0; height: 100vh; display: grid; grid-template-rows: auto 1fr; }
.edhead { display: flex; align-items: center; gap: 16px; padding: 10px 18px; border-bottom: 1px solid var(--rule); background: var(--sheet); }
.edhead .level { font-size: 1.05rem; margin: 0; font-weight: 700; }
.edhead .sheetno { color: var(--pencil); font-size: .875rem; }
.edhead .spacer { flex: 1; }
.edhead a { font-size: .9rem; }
.edbody { display: grid; grid-template-columns: 64px 1fr 300px; min-height: 0; }
.tools { display: flex; flex-direction: column; gap: 6px; padding: 10px 8px; border-right: 1px solid var(--rule); background: var(--sheet); }
.tools button { width: 48px; height: 48px; padding: 0; display: grid; place-items: center; position: relative;
  font: 600 .7rem/1 var(--text); border-width: 1.5px; }
.tools button svg { width: 22px; height: 22px; }
.tools button kbd { position: absolute; right: 3px; bottom: 2px; font: 600 .6rem/1 var(--text); color: var(--pencil); }
.tools button[aria-pressed="true"] { background: var(--accent); color: var(--accent-ink); border-color: var(--accent); }
.tools button[aria-pressed="true"] kbd { color: var(--accent-ink); }
.tools hr { width: 100%; border: 0; border-top: 1px solid var(--rule); margin: 4px 0; }
.stage { position: relative; overflow: hidden; background: var(--vellum); touch-action: none; }
.stage svg { width: 100%; height: 100%; display: block; user-select: none; }
.stage.pan { cursor: grab; } .stage.panning { cursor: grabbing; }
.stage.draw { cursor: crosshair; }
.loadingsheet { position: absolute; inset: 24px; border-radius: 10px; display: grid; place-items: center; color: var(--pencil);
  font-size: .9375rem; pointer-events: none; transition: opacity .4s; }
.loadingsheet.gone { opacity: 0; }
.hint { position: absolute; left: 12px; bottom: 12px; background: var(--sheet); border: 1px solid var(--rule);
  padding: 6px 10px; font-size: .8125rem; color: var(--pencil); max-width: 60ch; pointer-events: none; }
.zoom { position: absolute; right: 12px; bottom: 12px; display: flex; gap: 4px; padding: 4px; border-radius: 10px;
  background: var(--card); border: 1px solid var(--rule); box-shadow: 0 6px 18px rgba(0, 0, 0, .25); }
.zoom button { width: 34px; height: 34px; padding: 0; justify-content: center; border-color: transparent; background: transparent; }
.zoom button:hover { background: var(--hover); }
.zoom button svg { width: 18px; height: 18px; }
.zoom .level { min-width: 48px; display: grid; place-items: center; font-size: .75rem; font-variant-numeric: tabular-nums;
  color: var(--pencil); }
.panel { border-left: 1px solid var(--rule); background: var(--sheet); padding: 16px; overflow: auto; display: flex; flex-direction: column; gap: 18px; }
.panel h2 { font-size: .95rem; margin: 0 0 8px; }
.panel label { display: grid; gap: 4px; font-size: .8125rem; color: var(--pencil); margin-bottom: 10px; }
.panel input, .panel select { font: inherit; font-size: .9375rem; color: var(--ink); background: var(--vellum);
  border: 1.5px solid var(--rule); padding: 6px 8px; }
.panel .row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.panel .row > label { min-width: 0; }
.panel input, .panel select { width: 100%; min-width: 0; }
.ring { fill: none; stroke: #ffb000; pointer-events: none; animation: ringpulse 1.4s ease-in-out infinite; }
@keyframes ringpulse { 50% { stroke-opacity: .35; } }
.panel .ro { font-size: .875rem; margin: 0 0 10px; }
.panel .empty { color: var(--pencil); font-size: .875rem; margin: 0; }
.panel .danger { color: var(--redline); border-color: var(--redline); }
.checks { border: 1px solid color-mix(in srgb, var(--accent) 55%, var(--rule)); border-radius: 12px; padding: 14px;
  background: linear-gradient(160deg, var(--accent-wash), transparent 70%); }
.ck-head { display: flex; justify-content: space-between; align-items: baseline; }
.ck-head h2 { margin: 0 0 8px; }
.ck-head span { font-size: .8125rem; color: var(--pencil); font-variant-numeric: tabular-nums; }
.ck-item { min-height: 64px; }
.ck-item b { display: block; font-size: .9375rem; }
.ck-item .where { display: block; font-size: .8125rem; color: var(--pencil); margin-top: 2px; }
.ck-item .why { display: block; font-size: .875rem; margin-top: 6px; }
.ck-item .done { color: var(--accepted); font-weight: 600; }
.ck-buttons { display: grid; grid-template-columns: 40px 1fr 40px; gap: 6px; margin-top: 12px; }
.ck-buttons button { justify-content: center; padding: 9px 0; }
.ck-buttons svg { width: 16px; height: 16px; }
.ck-keys { margin: 8px 0 0; font-size: .75rem; color: var(--pencil); }
.counts { display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; margin: 0; }
.counts div { border: 1px solid var(--rule); padding: 6px; text-align: center; }
.counts dt { font-size: .7rem; color: var(--pencil); } .counts dd { margin: 0; font-weight: 700; font-variant-numeric: tabular-nums; }
.savebox { margin-top: auto; display: grid; gap: 8px; }
.savebox p { margin: 0; font-size: .8125rem; color: var(--pencil); }
.savebox .msg.ok { color: var(--accepted); } .savebox .msg.err { color: var(--redline); }
.key { display: grid; gap: 4px; font-size: .8125rem; color: var(--pencil); }
.key span::before { content: ""; display: inline-block; width: 18px; height: 4px; margin-right: 8px; vertical-align: middle; background: currentColor; }
.key .w { color: #e0453a; } .key .d { color: #2f7cf6; } .key .n { color: #1fa463; } .key .r::before { height: 10px; background: rgba(255,190,0,.45); }
/* drawing */
.wall { stroke: #e0453a; stroke-linecap: square; }
.wall.sel { stroke: #ffb000; }
.hitline { stroke: transparent; cursor: pointer; }
.opening { stroke-linecap: butt; cursor: pointer; } .opening.door { stroke: #2f7cf6; } .opening.window { stroke: #1fa463; }
.opening.sel { stroke: #ffb000; }
.room { fill: rgba(255,190,0,.22); stroke: rgba(200,140,0,.8); cursor: pointer; }
.room.unnamed { fill: rgba(150,150,150,.18); stroke: rgba(150,150,150,.6); }
.room.sel { fill: rgba(255,176,0,.40); stroke: #ffb000; }
.roomname { font-family: var(--text); font-weight: 600; fill: #4a3000; paint-order: stroke; stroke: rgba(255,255,255,.8); stroke-width: 3px; pointer-events: none; }
.handle { fill: #fff; stroke: #ffb000; cursor: move; }
.ghost { stroke: #ffb000; stroke-dasharray: 6 4; fill: rgba(255,176,0,.15); pointer-events: none; }
.snap { fill: none; stroke: #ffb000; pointer-events: none; }
@media (max-width: 900px) { .edbody { grid-template-columns: 56px 1fr; } .panel { display: none; } }
</style>
"""

EDITOR_BODY = r"""
<header class="edhead">
  <a href="/view/__DOC__#floors">Back to results</a>
  <h1 class="level">Correct __LEVEL__</h1><span class="sheetno">__SHEET__</span>
  <span class="spacer"></span>
  <button type="button" class="theme" onclick="toggleTheme()" aria-label="Switch between dark and light">Light mode</button>
</header>
<div class="edbody">
  <nav class="tools" aria-label="Tools">
    <button type="button" data-tool="select" aria-pressed="true" title="Select and move (V)">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 3l14 8-6 1.5L10 19z"/></svg><kbd>V</kbd></button>
    <button type="button" data-tool="wall" title="Draw walls (W)">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><path d="M4 20V6h16"/></svg><kbd>W</kbd></button>
    <button type="button" data-tool="door" title="Add a door to a wall (D)">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 20h4V6"/><path d="M8 6a14 14 0 0 1 12 14"/><path d="M16 20h4"/></svg><kbd>D</kbd></button>
    <button type="button" data-tool="window" title="Add a window to a wall (N)">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M2 12h4M18 12h4"/><rect x="6" y="9" width="12" height="6"/><path d="M6 12h12"/></svg><kbd>N</kbd></button>
    <button type="button" data-tool="room" title="Draw a room (R)">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 5h11l5 5v9H4z"/></svg><kbd>R</kbd></button>
    <hr>
    <button type="button" id="undo" title="Undo (Ctrl+Z)" disabled>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 7L4 12l5 5"/><path d="M4 12h10a6 6 0 0 1 0 12"/></svg></button>
    <button type="button" id="redo" title="Redo (Ctrl+Shift+Z)" disabled>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M15 7l5 5-5 5"/><path d="M20 12H10a6 6 0 0 0 0 12"/></svg></button>
  </nav>
  <div class="stage pan" id="stage">
    <svg id="svg" xmlns="http://www.w3.org/2000/svg" aria-label="__LEVEL__ drawn over its sheet">
      <image id="sheet" href="/sheet/__DOC__/__INDEX__?v=__V__" x="0" y="0" width="__W__" height="__H__"></image>
      <g id="layer"></g><g id="over"></g>
    </svg>
    <div class="loadingsheet skel" id="loadingsheet">Loading the sheet…</div>
    <div class="hint" id="hint" aria-live="polite"></div>
    <div class="zoom" role="toolbar" aria-label="Zoom">
      <button type="button" id="zout" title="Zoom out (-)" aria-label="Zoom out"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M5 12h14"/></svg></button>
      <span class="level" id="zlevel">100%</span>
      <button type="button" id="zin" title="Zoom in (+)" aria-label="Zoom in"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></button>
      <button type="button" id="zfit" title="Fit the floor to the screen (0)" aria-label="Fit to screen"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/></svg></button></div>
  </div>
  <aside class="panel">
    <section class="checks" id="checks" hidden aria-label="Things to check">
      <div class="ck-head"><h2>To check</h2><span id="ck-count"></span></div>
      <div class="ck-item" id="ck-item" aria-live="polite"></div>
      <div class="ck-buttons">
        <button type="button" id="ck-prev" title="Previous ([)" aria-label="Previous">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg></button>
        <button type="button" class="primary" id="ck-fine" title="It's right as read (Y)">It's fine</button>
        <button type="button" id="ck-next" title="Next ([ ])" aria-label="Next">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg></button>
      </div>
      <p class="ck-keys">] next · [ previous · Y it's fine. Or fix it with the tools, or delete it.</p>
    </section>
    <section><h2>Selected</h2><div id="props"><p class="empty">Nothing selected. Click a wall, door, window or room.</p></div></section>
    <section><h2>This floor</h2><dl class="counts" id="counts"></dl></section>
    <section class="key"><span class="w">Walls</span><span class="d">Doors</span><span class="n">Windows</span><span class="r">Rooms</span></section>
    <section class="savebox">
      <p id="dirty">No changes yet.</p>
      <button type="button" class="primary" id="save" disabled>Save corrections</button>
      __DISCARD__
      <p class="msg" id="msg" role="status"></p>
      <p>Saved corrections replace this floor's reading, also when the set is read again, and are kept as test data for the reader.</p>
    </section>
  </aside>
</div>
<script type="application/json" id="data">__DATA__</script>
"""

EDITOR_JS = r"""
<script>
(() => {
const D = JSON.parse(document.getElementById("data").textContent);
const TF = D.transform, CSRF = document.querySelector('meta[name="csrf-token"]').content;
let floor = JSON.parse(JSON.stringify(D.floor));
const svg = document.getElementById("svg"), layer = document.getElementById("layer"), over = document.getElementById("over");
const stage = document.getElementById("stage"), hint = document.getElementById("hint");
const NS = "http://www.w3.org/2000/svg";

// ---------------------------------------------------------------- coordinates
const toPx = m => [(m[0] / TF.k + TF.ox - TF.x0) * TF.scale, (TF.oy - m[1] / TF.k - TF.y0) * TF.scale];
const toM = p => [((p[0] / TF.scale + TF.x0) - TF.ox) * TF.k, (TF.oy - (p[1] / TF.scale + TF.y0)) * TF.k];
const r3 = v => Math.round(v * 1000) / 1000;
const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
function svgPoint(ev) {
  const pt = svg.createSVGPoint(); pt.x = ev.clientX; pt.y = ev.clientY;
  const p = pt.matrixTransform(svg.getScreenCTM().inverse()); return [p.x, p.y];
}
let vb = {x: 0, y: 0, w: TF.width, h: TF.height};
const pxPerUnit = () => svg.clientWidth / vb.w;          // screen px per image px
let fitW = TF.width;                                   // the view width that fits the floor: 100%
function setVB() {
  svg.setAttribute("viewBox", `${vb.x} ${vb.y} ${vb.w} ${vb.h}`); draw();
  const lv = document.getElementById("zlevel"); if (lv) lv.textContent = `${Math.round(100 * fitW / vb.w)}%`;
}
function fit() {
  const pts = floor.walls.flatMap(w => [toPx(w.start), toPx(w.end)]);
  if (!pts.length) { vb = {x: 0, y: 0, w: TF.width, h: TF.height}; return setVB(); }
  const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const pad = 30, w = x1 - x0 + 2 * pad, h = y1 - y0 + 2 * pad;
  const ar = svg.clientWidth / Math.max(svg.clientHeight, 1);
  vb = w / h > ar ? {x: x0 - pad, y: y0 - pad - (w / ar - h) / 2, w, h: w / ar}
                  : {x: x0 - pad - (h * ar - w) / 2, y: y0 - pad, w: h * ar, h};
  fitW = vb.w;
  setVB();
}
function zoomAt(f, cx, cy) {
  const w = Math.min(Math.max(vb.w / f, 20), TF.width * 4), real = vb.w / w;
  vb = {x: cx - (cx - vb.x) / real, y: cy - (cy - vb.y) / real, w, h: vb.h / real}; setVB();
}

// ---------------------------------------------------------------- history
const past = [], future = [];
let savedState = JSON.stringify(floor);
function commit() {
  past.push(JSON.stringify(floor)); if (past.length > 200) past.shift(); future.length = 0; changed();
}
function changed() {
  if (window.updateChecks) updateChecks();
  document.getElementById("undo").disabled = !past.length;
  document.getElementById("redo").disabled = !future.length;
  const dirty = JSON.stringify(floor) !== savedState;
  document.getElementById("save").disabled = !dirty;
  document.getElementById("dirty").textContent = dirty ? "Unsaved changes." : "No unsaved changes.";
  counts();
}
function undo() { if (!past.length) return; future.push(JSON.stringify(floor)); floor = JSON.parse(past.pop()); sel = null; changed(); draw(); props(); }
function redo() { if (!future.length) return; past.push(JSON.stringify(floor)); floor = JSON.parse(future.pop()); sel = null; changed(); draw(); props(); }

// ---------------------------------------------------------------- helpers
const newId = p => p + "-u" + Math.random().toString(16).slice(2, 10);
const wallById = id => floor.walls.find(w => w.id === id);
const median = (a, d) => { if (!a.length) return d; const s = [...a].sort((x, y) => x - y); return s[Math.floor(s.length / 2)]; };
const DEF = {
  thick: median(floor.walls.map(w => w.thickness), 0.15),
  door: {w: median(floor.openings.filter(o => o.type === "door").map(o => o.width), 0.91),
         h: median(floor.openings.filter(o => o.type === "door").map(o => o.height), 2.1)},
  window: {w: median(floor.openings.filter(o => o.type === "window").map(o => o.width), 1.2),
           h: median(floor.openings.filter(o => o.type === "window").map(o => o.height), 1.2)},
};
function unit(w) { const L = dist(w.start, w.end) || 1; return [(w.end[0] - w.start[0]) / L, (w.end[1] - w.start[1]) / L]; }
function along(w, p) { const u = unit(w); return (p[0] - w.start[0]) * u[0] + (p[1] - w.start[1]) * u[1]; }
function nearestWall(pm, maxM) {
  let best = null;
  for (const w of floor.walls) {
    const L = dist(w.start, w.end), s = Math.max(0, Math.min(L, along(w, pm))), u = unit(w);
    const q = [w.start[0] + u[0] * s, w.start[1] + u[1] * s], d = dist(q, pm);
    if (d <= maxM && (!best || d < best.d)) best = {w, s, d};
  }
  return best;
}
const mPerScreenPx = () => TF.k / TF.scale / pxPerUnit();
function snapPoint(pm, from, free) {
  // snap to wall ends near the cursor, else keep walls square to the drawing
  const tol = 10 * mPerScreenPx();
  let best = null;
  for (const w of floor.walls) for (const e of [w.start, w.end]) {
    const d = dist(e, pm); if (d <= tol && (!best || d < best.d)) best = {p: [...e], d};
  }
  if (best) return {p: best.p, snapped: true};
  if (from && !free) {
    const dx = pm[0] - from[0], dy = pm[1] - from[1], a = Math.abs(Math.atan2(dy, dx) * 180 / Math.PI);
    if (Math.min(a, 180 - a) < 6) return {p: [pm[0], from[1]]};
    if (Math.abs(90 - a) < 6) return {p: [from[0], pm[1]]};
  }
  return {p: pm};
}
const area = pts => Math.abs(pts.reduce((s, p, i) => { const q = pts[(i + 1) % pts.length]; return s + p[0] * q[1] - q[0] * p[1]; }, 0)) / 2;

// ---------------------------------------------------------------- drawing
let sel = null;            // {kind: "wall"|"opening"|"room", id}
function el(tag, attrs, parent) { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); (parent || layer).appendChild(e); return e; }
function draw() {
  layer.textContent = "";
  const u = 1 / pxPerUnit();                      // one screen pixel in image units
  for (const r of floor.rooms) {
    const cls = "room" + (r.name === "Unnamed room" ? " unnamed" : "") + (sel && sel.id === r.id ? " sel" : "");
    el("polygon", {points: r.outline.map(toPx).map(p => p.join(",")).join(" "), class: cls, "data-k": "room", "data-id": r.id, "stroke-width": 1.5 * u});
  }
  for (const w of floor.walls) {
    const a = toPx(w.start), b = toPx(w.end), s = sel && sel.id === w.id;
    el("line", {x1: a[0], y1: a[1], x2: b[0], y2: b[1], class: "wall" + (s ? " sel" : ""), "stroke-width": Math.max(w.thickness / TF.k * TF.scale, 3 * u)});
    el("line", {x1: a[0], y1: a[1], x2: b[0], y2: b[1], class: "hitline", "stroke-width": 12 * u, "data-k": "wall", "data-id": w.id});
  }
  for (const o of floor.openings) {
    const w = wallById(o.wall_id); if (!w) continue;
    const uu = unit(w), a = [w.start[0] + uu[0] * o.offset, w.start[1] + uu[1] * o.offset], b = [a[0] + uu[0] * o.width, a[1] + uu[1] * o.width];
    const pa = toPx(a), pb = toPx(b);
    el("line", {x1: pa[0], y1: pa[1], x2: pb[0], y2: pb[1], class: `opening ${o.type}` + (sel && sel.id === o.id ? " sel" : ""), "stroke-width": 8 * u, "data-k": "opening", "data-id": o.id});
  }
  if (pxPerUnit() > 0.35) for (const r of floor.rooms) {
    if (r.name === "Unnamed room") continue;
    const c = toPx([r.outline.reduce((s, p) => s + p[0], 0) / r.outline.length, r.outline.reduce((s, p) => s + p[1], 0) / r.outline.length]);
    const t = el("text", {x: c[0], y: c[1], class: "roomname", "text-anchor": "middle", "font-size": 12 * u, "stroke-width": 3 * u}); t.textContent = r.name;
  }
  if (sel && sel.kind === "wall") {
    const w = wallById(sel.id);
    if (w) for (const end of ["start", "end"]) { const p = toPx(w[end]); el("circle", {cx: p[0], cy: p[1], r: 6 * u, class: "handle", "data-k": "handle", "data-end": end, "stroke-width": 2 * u}); }
  }
  if (window.reviewRing) window.reviewRing(u);
  drawGhost();
}
let ghost = null;          // what the current tool would add
function drawGhost() {
  over.textContent = ""; const u = 1 / pxPerUnit();
  if (!ghost) return;
  if (ghost.line) { const a = toPx(ghost.line[0]), b = toPx(ghost.line[1]); el("line", {x1: a[0], y1: a[1], x2: b[0], y2: b[1], class: "ghost", "stroke-width": 3 * u}, over); }
  if (ghost.poly && ghost.poly.length) el("polyline", {points: ghost.poly.map(toPx).map(p => p.join(",")).join(" "), class: "ghost", "stroke-width": 2 * u}, over);
  if (ghost.snap) { const p = toPx(ghost.snap); el("circle", {cx: p[0], cy: p[1], r: 8 * u, class: "snap", "stroke-width": 2 * u}, over); }
}
function counts() {
  const n = t => floor.openings.filter(o => o.type === t).length;
  document.getElementById("counts").innerHTML = [["Walls", floor.walls.length], ["Doors", n("door")], ["Windows", n("window")], ["Rooms", floor.rooms.length]]
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
}

// ---------------------------------------------------------------- properties panel
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
function props() {
  const box = document.getElementById("props");
  if (!sel) { box.innerHTML = '<p class="empty">Nothing selected. Click a wall, door, window or room.</p>'; return; }
  if (sel.kind === "wall") {
    const w = wallById(sel.id); if (!w) { sel = null; return props(); }
    box.innerHTML = `<p class="ro">Wall, ${dist(w.start, w.end).toFixed(2)} m long${w.source && w.source.by ? ", drawn by you" : ""}</p>
      <label>Thickness (m)<input type="number" step="0.01" min="0.02" max="2" id="p-thick" value="${w.thickness}"></label>
      <button type="button" class="danger" id="p-del">Delete wall</button>`;
    bindNum("p-thick", v => { w.thickness = v; });
  } else if (sel.kind === "opening") {
    const o = floor.openings.find(x => x.id === sel.id); if (!o) { sel = null; return props(); }
    box.innerHTML = `<label>Type<select id="p-type"><option value="door"${o.type === "door" ? " selected" : ""}>Door</option><option value="window"${o.type === "window" ? " selected" : ""}>Window</option></select></label>
      <div class="row"><label>Width (m)<input type="number" step="0.01" min="0.2" id="p-w" value="${o.width}"></label>
      <label>Height (m)<input type="number" step="0.01" min="0.3" id="p-h" value="${o.height}"></label></div>
      ${o.type === "window" ? `<label>Sill height (m)<input type="number" step="0.01" min="0" id="p-sill" value="${o.sill_height ?? 0.9}"></label>` : ""}
      ${o.type_code ? `<p class="ro">Tag ${esc(o.type_code)}</p>` : ""}
      <button type="button" class="danger" id="p-del">Delete ${o.type}</button>`;
    document.getElementById("p-type").onchange = e => { commit(); o.type = e.target.value; if (o.type === "window" && o.sill_height == null) o.sill_height = 0.9; if (o.type === "door") delete o.sill_height; changed(); draw(); props(); };
    bindNum("p-w", v => { const w = wallById(o.wall_id), L = dist(w.start, w.end), c = o.offset + o.width / 2; o.width = Math.min(v, L); o.offset = r3(Math.max(0, Math.min(L - o.width, c - o.width / 2))); });
    bindNum("p-h", v => { o.height = v; });
    if (o.type === "window") bindNum("p-sill", v => { o.sill_height = v; });
  } else {
    const r = floor.rooms.find(x => x.id === sel.id); if (!r) { sel = null; return props(); }
    box.innerHTML = `<label>Name<input type="text" id="p-name" maxlength="80" value="${esc(r.name === "Unnamed room" ? "" : r.name)}" placeholder="Unnamed room"></label>
      <label>Number<input type="text" id="p-num" maxlength="20" value="${esc(r.number || "")}"></label>
      <p class="ro">${area(r.outline).toFixed(1)} m² (${(area(r.outline) * 10.7639).toFixed(0)} sf)</p>
      <button type="button" class="danger" id="p-del">Delete room</button>`;
    bindText("p-name", v => { r.name = v || "Unnamed room"; });
    bindText("p-num", v => { if (v) r.number = v; else delete r.number; });
  }
  document.getElementById("p-del").onclick = removeSelected;
}
function bindNum(id, set) {
  const i = document.getElementById(id); let first = true;
  i.addEventListener("input", () => { const v = parseFloat(i.value); if (!isFinite(v) || v <= 0 && id !== "p-sill") return; if (first) { commit(); first = false; } set(r3(v)); changed(); draw(); });
  i.addEventListener("change", () => { first = true; });
}
function bindText(id, set) {
  const i = document.getElementById(id); let first = true;
  i.addEventListener("input", () => { if (first) { commit(); first = false; } set(i.value.trim()); changed(); draw(); });
  i.addEventListener("change", () => { first = true; });
}
function removeSelected() {
  if (!sel) return; commit();
  if (sel.kind === "wall") { floor.walls = floor.walls.filter(w => w.id !== sel.id); floor.openings = floor.openings.filter(o => o.wall_id !== sel.id); }
  else if (sel.kind === "opening") floor.openings = floor.openings.filter(o => o.id !== sel.id);
  else floor.rooms = floor.rooms.filter(r => r.id !== sel.id);
  sel = null; changed(); draw(); props(); say("Deleted. Ctrl+Z brings it back.");
}

// ---------------------------------------------------------------- tools
let tool = "select", chain = null, poly = null, drag = null;
const HINTS = {
  select: "Click to select. Drag a wall's end to move it, a door or window to slide it. Delete removes. Drag the sheet to pan, scroll to zoom.",
  wall: "Click where the wall starts, then where it ends; it keeps going from there. Ends snap to other walls; hold Shift to draw at an angle. Esc stops.",
  door: "Click on a wall to put a door there.",
  window: "Click on a wall to put a window there.",
  room: "Click each corner of the room, then click the first corner (or press Enter) to close it. Esc cancels.",
};
function say(t) { hint.textContent = t; }
function setTool(t) {
  tool = t; chain = null; poly = null; ghost = null;
  document.querySelectorAll(".tools [data-tool]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.tool === t)));
  stage.classList.toggle("draw", t !== "select"); stage.classList.toggle("pan", t === "select");
  say(HINTS[t]); draw();
}
document.querySelectorAll(".tools [data-tool]").forEach(b => b.onclick = () => setTool(b.dataset.tool));

function addOpening(type, pm) {
  const hit = nearestWall(pm, 15 * mPerScreenPx());
  if (!hit) { say(`Click on a wall to add a ${type} there.`); return; }
  const w = hit.w, L = dist(w.start, w.end), width = Math.min(DEF[type].w, L);
  const o = {id: newId(type === "door" ? "d" : "n"), type, wall_id: w.id, offset: r3(Math.max(0, Math.min(L - width, hit.s - width / 2))),
             width: r3(width), height: DEF[type].h, confidence: 1};
  if (type === "window") o.sill_height = 0.9;
  commit(); floor.openings.push(o); sel = {kind: "opening", id: o.id}; changed(); draw(); props();
  say(`${type === "door" ? "Door" : "Window"} added, ${width.toFixed(2)} m wide. Change its size on the right.`);
}
function closeRoom() {
  if (!poly || poly.length < 3) { say("A room needs at least 3 corners."); return; }
  commit();
  const r = {id: newId("r"), name: "Unnamed room", outline: poly.map(p => [r3(p[0]), r3(p[1])]), confidence: 1};
  floor.rooms.push(r); poly = null; ghost = null; sel = {kind: "room", id: r.id}; changed(); draw(); props();
  const name = document.getElementById("p-name"); if (name) name.focus();
  say("Room added. Type its name on the right.");
}

stage.addEventListener("pointerdown", ev => {
  if (ev.target.closest(".zoom, .hint")) return;        // the zoom buttons get their own clicks
  if (ev.button === 1 || (ev.button === 0 && spaceDown)) { drag = {pan: true, start: [ev.clientX, ev.clientY], vb: {...vb}}; stage.classList.add("panning"); stage.setPointerCapture(ev.pointerId); return; }
  if (ev.button !== 0) return;
  const pm = toM(svgPoint(ev)), t = ev.target, k = t.dataset && t.dataset.k;
  if (tool === "select") {
    if (k === "handle") {
      const w = wallById(sel.id), end = t.dataset.end, at = [...w[end]];
      // ends of other walls at the same spot move with it (they meet there)
      const joined = floor.walls.flatMap(x => ["start", "end"].filter(e => x !== w && dist(x[e], at) < 0.05).map(e => [x, e]));
      drag = {kind: "end", w, end, joined, moved: false};
    } else if (k === "opening") {
      sel = {kind: "opening", id: t.dataset.id}; const o = floor.openings.find(x => x.id === sel.id);
      drag = {kind: "opening", o, grab: along(wallById(o.wall_id), pm) - o.offset, moved: false}; draw(); props();
    } else if (k === "wall" || k === "room") {
      sel = {kind: k, id: t.dataset.id}; draw(); props(); return;
    } else {
      sel = null; draw(); props();
      drag = {pan: true, start: [ev.clientX, ev.clientY], vb: {...vb}}; stage.classList.add("panning");
    }
    stage.setPointerCapture(ev.pointerId);
  } else if (tool === "wall") {
    const s = snapPoint(pm, chain, ev.shiftKey).p;
    if (!chain) { chain = s; say("Click where the wall ends. Esc stops."); return; }
    if (dist(chain, s) < 0.05) return;
    commit();
    const w = {id: newId("w"), start: [r3(chain[0]), r3(chain[1])], end: [r3(s[0]), r3(s[1])], thickness: DEF.thick, confidence: 1};
    floor.walls.push(w); chain = s; changed(); draw();
    say(`Wall added, ${dist(w.start, w.end).toFixed(2)} m. Click to keep going, Esc to stop.`);
  } else if (tool === "door" || tool === "window") {
    addOpening(tool, pm);
  } else if (tool === "room") {
    if (poly && poly.length >= 3 && dist(toPx(pm), toPx(poly[0])) * pxPerUnit() < 12) return closeRoom();
    const s = snapPoint(pm, poly && poly[poly.length - 1], ev.shiftKey).p;
    (poly = poly || []).push(s); ghost = {poly: [...poly]}; drawGhost();
  }
});
stage.addEventListener("pointermove", ev => {
  if (drag && drag.pan) {
    const f = vb.w / svg.clientWidth;
    vb = {...drag.vb, x: drag.vb.x - (ev.clientX - drag.start[0]) * f, y: drag.vb.y - (ev.clientY - drag.start[1]) * f};
    svg.setAttribute("viewBox", `${vb.x} ${vb.y} ${vb.w} ${vb.h}`); return;
  }
  const pm = toM(svgPoint(ev));
  if (drag && drag.kind === "end") {
    if (!drag.moved) { commit(); drag.moved = true; }
    const other = drag.w[drag.end === "start" ? "end" : "start"];
    const saved = drag.w[drag.end]; drag.w[drag.end] = [1e9, 1e9];       // don't snap to itself
    const s = snapPoint(pm, other, ev.shiftKey); drag.w[drag.end] = saved;
    const p = [r3(s.p[0]), r3(s.p[1])];
    drag.w[drag.end] = p; for (const [x, e] of drag.joined) x[e] = [...p];
    ghost = s.snapped ? {snap: p} : null; changed(); draw(); return;
  }
  if (drag && drag.kind === "opening") {
    if (!drag.moved) { commit(); drag.moved = true; }
    const o = drag.o, w = wallById(o.wall_id), L = dist(w.start, w.end);
    o.offset = r3(Math.max(0, Math.min(L - o.width, along(w, pm) - drag.grab))); changed(); draw(); return;
  }
  if (tool === "wall" && chain) { const s = snapPoint(pm, chain, ev.shiftKey); ghost = {line: [chain, s.p], snap: s.snapped ? s.p : null}; drawGhost(); }
  else if (tool === "wall") { const s = snapPoint(pm, null, true); ghost = s.snapped ? {snap: s.p} : null; drawGhost(); }
  else if (tool === "room" && poly) { const s = snapPoint(pm, poly[poly.length - 1], ev.shiftKey); ghost = {poly: [...poly, s.p], snap: s.snapped ? s.p : null}; drawGhost(); }
});
stage.addEventListener("pointerup", () => {
  if (drag && drag.kind === "end" && drag.moved) say(`Wall is now ${dist(drag.w.start, drag.w.end).toFixed(2)} m long.`);
  drag = null; stage.classList.remove("panning"); if (tool === "select") { ghost = null; drawGhost(); props(); }
});
stage.addEventListener("dblclick", () => { if (tool === "room" && poly) closeRoom(); });
stage.addEventListener("wheel", ev => { ev.preventDefault(); const p = svgPoint(ev); zoomAt(Math.exp(-ev.deltaY * 0.0015), p[0], p[1]); }, {passive: false});
document.getElementById("zin").onclick = () => zoomAt(1.4, vb.x + vb.w / 2, vb.y + vb.h / 2);
document.getElementById("zout").onclick = () => zoomAt(1 / 1.4, vb.x + vb.w / 2, vb.y + vb.h / 2);
document.getElementById("zfit").onclick = fit;
document.getElementById("undo").onclick = undo;
document.getElementById("redo").onclick = redo;

let spaceDown = false;
document.addEventListener("keydown", ev => {
  const typing = /INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName);
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z") { if (typing) return; ev.preventDefault(); ev.shiftKey ? redo() : undo(); return; }
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") { ev.preventDefault(); save(); return; }
  if (typing) { if (ev.key === "Escape") document.activeElement.blur(); return; }
  if (ev.key === " ") { spaceDown = true; ev.preventDefault(); return; }
  if (ev.key === "+" || ev.key === "=") { zoomAt(1.4, vb.x + vb.w / 2, vb.y + vb.h / 2); return; }
  if (ev.key === "-" || ev.key === "_") { zoomAt(1 / 1.4, vb.x + vb.w / 2, vb.y + vb.h / 2); return; }
  if (ev.key === "0") { fit(); return; }
  if (ev.key === "Escape") { chain = null; poly = null; ghost = null; drawGhost(); say(HINTS[tool]); return; }
  if (ev.key === "Enter" && tool === "room") { closeRoom(); return; }
  if (ev.key === "Delete" || ev.key === "Backspace") { ev.preventDefault(); removeSelected(); return; }
  const t = {v: "select", w: "wall", d: "door", n: "window", r: "room"}[ev.key.toLowerCase()];
  if (t && !ev.ctrlKey && !ev.metaKey && !ev.altKey) setTool(t);
});
document.addEventListener("keyup", ev => { if (ev.key === " ") spaceDown = false; });

// ---------------------------------------------------------------- saving
const msg = document.getElementById("msg");
async function save() {
  const btn = document.getElementById("save"); if (btn.disabled) return;
  btn.disabled = true; msg.className = "msg"; msg.textContent = "Saving…";
  try {
    const r = await fetch(D.saveUrl, {method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": CSRF},
                                      body: JSON.stringify({floor: {walls: floor.walls, openings: floor.openings, rooms: floor.rooms}})});
    const j = await r.json().catch(() => ({error: "The server's answer couldn't be read."}));
    if (!r.ok) throw new Error(j.error || `Saving failed (${r.status}).`);
    floor = j.floor; savedState = JSON.stringify(floor); sel = null;
    msg.className = "msg ok"; msg.textContent = j.message; changed(); draw(); props();
  } catch (e) { msg.className = "msg err"; msg.textContent = e.message; changed(); }
}
document.getElementById("save").onclick = save;
const discard = document.getElementById("discard");
if (discard) discard.onclick = async () => {
  if (discard.dataset.armed !== "1") { discard.dataset.armed = "1"; discard.textContent = "Click again to discard"; return; }
  discard.disabled = true;
  const r = await fetch(D.discardUrl, {method: "POST", headers: {"X-CSRF-Token": CSRF}});
  const j = await r.json().catch(() => ({}));
  if (r.ok) location.href = `/view/${D.doc}?msg=` + encodeURIComponent(j.message || "Corrections discarded.");
  else { msg.className = "msg err"; msg.textContent = j.error || "Discarding failed."; discard.disabled = false; }
};
window.addEventListener("beforeunload", ev => { if (JSON.stringify(floor) !== savedState) { ev.preventDefault(); ev.returnValue = ""; } });
window.addEventListener("resize", () => draw());

// the sheet can take a few seconds the first time (it's rendered from the PDF)
const sheetImg = document.getElementById("sheet"), loading = document.getElementById("loadingsheet");
const sheetIn = () => { loading.classList.add("gone"); setTimeout(() => loading.remove(), 500); };
sheetImg.addEventListener("load", sheetIn); sheetImg.addEventListener("error", sheetIn);
setTimeout(sheetIn, 20000);

// ---------------------------------------------------------------- things to check
const REVIEW = D.review || [], THR = D.threshold || 0.7;
const orig = {};
const groupOf = kind => kind === "wall" ? "walls" : kind === "room" ? "rooms" : "openings";
const selKind = kind => kind === "wall" ? "wall" : kind === "room" ? "room" : "opening";
const find = it => floor[groupOf(it.kind)].find(e => e.id === it.id);
REVIEW.forEach(it => { const e = find(it); if (e) orig[it.id] = JSON.stringify(e); });
// an item is open until it's marked fine, changed, or deleted
const open = it => { const e = find(it); return !!e && e.confidence < THR && JSON.stringify(e) === orig[it.id]; };
let ci = -1;
function centreOf(it) {
  const e = find(it); if (!e) return null;
  if (it.kind === "wall") return [(e.start[0] + e.end[0]) / 2, (e.start[1] + e.end[1]) / 2];
  if (it.kind === "room") return [e.outline.reduce((s, p) => s + p[0], 0) / e.outline.length, e.outline.reduce((s, p) => s + p[1], 0) / e.outline.length];
  const w = wallById(e.wall_id); if (!w) return null;
  const u = unit(w), s = e.offset + e.width / 2; return [w.start[0] + u[0] * s, w.start[1] + u[1] * s];
}
function focusOn(m, metres) {
  const p = toPx(m), wpx = metres / TF.k * TF.scale, ar = svg.clientWidth / Math.max(svg.clientHeight, 1);
  vb = {x: p[0] - wpx / 2, y: p[1] - wpx / ar / 2, w: wpx, h: wpx / ar}; setVB();
}
function showCheck(i) {
  const it = REVIEW[i]; if (!it) return;
  ci = i; sel = {kind: selKind(it.kind), id: it.id};
  const c = centreOf(it); if (c) focusOn(c, it.kind === "room" ? 22 : 14);
  draw(); props(); updateChecks();
}
function step(dir) {
  if (!REVIEW.length) return;
  for (let n = 1; n <= REVIEW.length; n++) {
    const i = ((ci < 0 ? (dir > 0 ? -1 : 0) : ci) + dir * n + REVIEW.length * 2) % REVIEW.length;
    if (open(REVIEW[i])) return showCheck(i);
  }
  ci = -1; updateChecks();
}
window.updateChecks = () => {
  const box = document.getElementById("checks");
  if (!REVIEW.length) { box.hidden = true; return; }
  box.hidden = false;
  const left = REVIEW.filter(open).length;
  document.getElementById("ck-count").textContent = left ? `${left} of ${REVIEW.length} left` : "";
  const it = REVIEW[ci], el = document.getElementById("ck-item");
  ["ck-prev", "ck-next"].forEach(id => document.getElementById(id).disabled = !left);
  document.getElementById("ck-fine").disabled = !(it && open(it));
  if (!left) { el.innerHTML = `<span class="done">All ${REVIEW.length} checked.</span> <span class="why">Save corrections to keep it.</span>`; return; }
  if (!it) { el.innerHTML = `<b>${left} things the reader wasn't sure about.</b><span class="why">Press Next to go through them.</span>`; return; }
  const state = open(it) ? "" : (find(it) ? ' <span class="done">done</span>' : ' <span class="done">deleted</span>');
  el.innerHTML = `<b>${esc(it.what)}${state}</b>${it.where ? `<span class="where">${esc(it.where)}</span>` : ""}<span class="why">${esc(it.why)}</span>`;
};
// a ring around the item being checked, so it's found at a glance
window.reviewRing = u => {
  const it = REVIEW[ci]; if (!it || !sel || sel.id !== it.id || !open(it)) return;
  const c = centreOf(it); if (!c) return;
  const p = toPx(c);
  el("circle", {cx: p[0], cy: p[1], r: 34 * u, class: "ring", "stroke-width": 3 * u});
};
function markFine() {
  const it = REVIEW[ci]; if (!it || !open(it)) return;
  commit(); find(it).confidence = 1.0; orig[it.id] = JSON.stringify(find(it));
  changed(); say(`${it.what}: marked fine.`); step(1);
}
document.getElementById("ck-next").onclick = () => step(1);
document.getElementById("ck-prev").onclick = () => step(-1);
document.getElementById("ck-fine").onclick = markFine;
document.addEventListener("keydown", ev => {
  if (/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName) || ev.ctrlKey || ev.metaKey || ev.altKey) return;
  if (ev.key === "]") { ev.preventDefault(); step(1); }
  else if (ev.key === "[") { ev.preventDefault(); step(-1); }
  else if (ev.key.toLowerCase() === "y") { ev.preventDefault(); markFine(); }
});

// start
changed(); setTool("select");
requestAnimationFrame(() => {
  fit();
  const fi = D.focus ? REVIEW.findIndex(it => it.id === D.focus) : -1;
  if (fi >= 0) showCheck(fi);
  else if (D.focus) {                         // not on the list: still show it
    const kinds = [["walls", "wall"], ["openings", "opening"], ["rooms", "room"]];
    for (const [g, kind] of kinds) {
      const e = floor[g].find(x => x.id === D.focus);
      if (e) { const it = {id: e.id, kind: kind === "opening" ? e.type : kind}; sel = {kind, id: e.id};
               const c = centreOf(it); if (c) focusOn(c, 14); draw(); props(); break; }
    }
  } else if (D.reviewMode) step(1);
  updateChecks();
});
window.__editor = {get floor() { return floor; }, toPx, toM, setTool};   // for tests
})();
</script>
"""
