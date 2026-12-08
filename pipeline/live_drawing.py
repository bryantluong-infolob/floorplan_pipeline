"""Live floor drawings on the results page.

Each floor is drawn in the browser from the standard file, over a plain picture of its sheet
(the same picture the editor uses), instead of as one flat image. So the drawing always shows
the floor as saved, corrections included, and every wall, door, window and room can be hovered
(name, size) and clicked (opens the editor on it). Switches show or hide each kind, and the
items the reader wasn't sure about are ringed.

  payload(floor, tf, threshold) -> the floor in sheet-picture pixels, for the browser
  LIVE_CSS, LIVE_JS            -> styles and the script that draws every live drawing on a page
"""
import math


def payload(floor, tf, threshold):
    """Walls, doors, windows and rooms in the sheet picture's pixels (tf from overlay.sheet_crop)."""
    k, ox, oy, x0, y0, s = tf["k"], tf["ox"], tf["oy"], tf["x0"], tf["y0"], tf["scale"]

    def px(m):
        return [round((m[0] / k + ox - x0) * s, 1), round((oy - m[1] / k - y0) * s, 1)]

    walls_by_id = {w["id"]: w for w in floor["walls"]}
    walls = [[*px(w["start"]), *px(w["end"]), round(w.get("thickness", 0.15) / k * s, 1), w["id"],
              int(w["confidence"] < threshold), round(math.dist(w["start"], w["end"]), 2),
              round(w.get("thickness", 0.15), 3)] for w in floor["walls"]]
    openings = []
    for o in floor["openings"]:
        w = walls_by_id.get(o["wall_id"])
        if not w:
            continue
        L = math.dist(w["start"], w["end"]) or 1.0
        u = ((w["end"][0] - w["start"][0]) / L, (w["end"][1] - w["start"][1]) / L)
        a = (w["start"][0] + u[0] * o["offset"], w["start"][1] + u[1] * o["offset"])
        b = (a[0] + u[0] * o["width"], a[1] + u[1] * o["width"])
        openings.append([*px(a), *px(b), o["type"], o["id"], int(o["confidence"] < threshold), o["width"],
                         o.get("height"), o.get("sill_height"), o.get("type_code") or ""])
    rooms = []
    for r in floor["rooms"]:
        pts = r["outline"]
        area = abs(sum(pts[i][0] * pts[i - 1][1] - pts[i - 1][0] * pts[i][1] for i in range(len(pts)))) / 2
        rooms.append({"id": r["id"], "name": r.get("name") or "Unnamed room", "number": r.get("number") or "",
                      "pts": [px(p) for p in pts], "area": round(area, 1), "low": int(r["confidence"] < threshold)})
    return {"w": tf["width"], "h": tf["height"], "walls": walls, "openings": openings, "rooms": rooms}


LIVE_CSS = r"""
<style>
.live { padding: 0; background: var(--card); }
.ld-bar { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; padding: 10px 12px; border-bottom: 1px solid var(--rule); }
.ld-bar .chip { padding: 6px 10px; font-size: .8125rem; border-radius: 999px; gap: 6px; }
.ld-bar .chip::before { content: ""; width: 12px; height: 4px; border-radius: 2px; background: currentColor; }
.ld-bar .chip[data-k="walls"] { --c: #e0453a; } .ld-bar .chip[data-k="doors"] { --c: #3f84f5; }
.ld-bar .chip[data-k="windows"] { --c: #2fae6a; } .ld-bar .chip[data-k="rooms"] { --c: #f2c230; }
.ld-bar .chip[data-k="check"] { --c: #ffb000; }
.ld-bar .chip::before { background: var(--c); }
.ld-bar .chip[aria-pressed="false"] { opacity: .5; }
.ld-bar .chip[aria-pressed="false"]::before { background: var(--quiet); }
.ld-bar .grow { flex: 1; }
.ld-bar .hint { font-size: .8125rem; color: var(--pencil); }
.ld-bar .zb { width: 32px; height: 32px; padding: 0; justify-content: center; }
.ld-stage { position: relative; background: #fff; overflow: hidden; cursor: default; touch-action: pan-y; }
.ld-stage.zoomed { cursor: grab; touch-action: none; } .ld-stage.panning { cursor: grabbing; }
.ld-stage svg { display: block; width: 100%; height: auto; }
.ld-stage:not(.ready) { background: linear-gradient(90deg, var(--vellum) 30%, var(--hover) 50%, var(--vellum) 70%) 0 0 / 200% 100%;
  animation: shimmer 1.4s linear infinite; }
.ld-stage:not(.ready) svg { opacity: 0; } .ld-stage svg { transition: opacity .35s; }
.ld-room { fill: rgba(255, 200, 0, .26); stroke: rgba(190, 140, 0, .7); cursor: pointer; }
.ld-room.unnamed { fill: rgba(150, 150, 150, .2); stroke: rgba(130, 130, 130, .6); }
.ld-wall { stroke: #dc2a1e; stroke-linecap: square; cursor: pointer; }
.ld-door { stroke: #005aff; cursor: pointer; } .ld-window { stroke: #00a03c; cursor: pointer; }
.ld-hit { stroke: transparent; cursor: pointer; }
.ld-room:hover, .ld-room.hl { fill: rgba(255, 176, 0, .45); stroke: #ffb000; }
.ld-wall.hl, .ld-door.hl, .ld-window.hl { stroke: #ffb000; }
.ld-ring { fill: none; stroke: #ffb000; pointer-events: none; }
.ld-tip { position: absolute; z-index: 3; pointer-events: none; background: var(--card); color: var(--ink); border: 1px solid var(--rule);
  border-radius: 8px; padding: 7px 10px; font-size: .8125rem; box-shadow: 0 8px 20px rgba(0, 0, 0, .3); max-width: 280px; }
.ld-tip b { display: block; font-weight: 650; }
.ld-tip .low { color: #c97b00; font-weight: 600; }
.ld-tip .go { color: var(--pencil); }
.live .legend { padding: 8px 12px 10px; margin: 0; color: var(--pencil); }
.live[data-hide~="walls"] .g-walls, .live[data-hide~="doors"] .g-doors, .live[data-hide~="windows"] .g-windows,
.live[data-hide~="rooms"] .g-rooms, .live[data-hide~="check"] .g-check { display: none; }
</style>
"""

LIVE_JS = r"""
<script>
(() => {
const NS = "http://www.w3.org/2000/svg";
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const mk = (tag, attrs, parent) => { const e = document.createElementNS(NS, tag); for (const a in attrs) e.setAttribute(a, attrs[a]); parent.appendChild(e); return e; };
document.querySelectorAll(".live").forEach(fig => {
  const D = JSON.parse(fig.querySelector("script[type='application/json']").textContent);
  const stage = fig.querySelector(".ld-stage"), svg = stage.querySelector("svg"), tip = stage.querySelector(".ld-tip");
  const img = svg.querySelector("image"), editUrl = fig.dataset.edit;
  // the sheet picture may already be loaded (from the cache) before this runs: load a copy to
  // find out when it's there, which always reports back
  const ready = () => stage.classList.add("ready");
  const pre = new Image(); pre.onload = ready; pre.onerror = ready; pre.src = img.getAttribute("href");
  setTimeout(ready, 20000);
  const g = name => mk("g", {class: name}, svg);
  const gr = g("g-rooms"), gw = g("g-walls"), gd = g("g-doors"), gn = g("g-windows"), gc = g("g-check");
  let vb = {x: 0, y: 0, w: D.w, h: D.h};
  const unit = () => vb.w / Math.max(svg.clientWidth, 1);         // one screen pixel in picture pixels
  const info = {};
  function draw() {
    const u = unit();
    [gr, gw, gd, gn, gc].forEach(x => x.textContent = "");
    for (const r of D.rooms) {
      const named = r.name !== "Unnamed room";
      const e = mk("polygon", {points: r.pts.map(p => p.join(",")).join(" "), class: "ld-room" + (named ? "" : " unnamed"),
                               "stroke-width": 1.2 * u, "data-id": r.id}, gr);
      info[r.id] = {kind: "room", e, text: `<b>${esc(named ? r.name + (r.number && !r.name.includes(r.number) ? " " + r.number : "") : "Unnamed room")}</b>${r.area} m² (${Math.round(r.area * 10.7639)} sf)`, low: r.low,
                    c: [r.pts.reduce((s, p) => s + p[0], 0) / r.pts.length, r.pts.reduce((s, p) => s + p[1], 0) / r.pts.length]};
    }
    for (const [x1, y1, x2, y2, t, id, low, len, th] of D.walls) {
      const e = mk("line", {x1, y1, x2, y2, class: "ld-wall", "stroke-width": Math.max(t, 2.5 * u)}, gw);
      mk("line", {x1, y1, x2, y2, class: "ld-hit", "stroke-width": Math.max(t, 10 * u), "data-id": id}, gw);
      info[id] = {kind: "wall", e, text: `<b>Wall, ${len.toFixed(1)} m long</b>${Math.round(th * 100)} cm thick`, low, c: [(x1 + x2) / 2, (y1 + y2) / 2]};
    }
    for (const [x1, y1, x2, y2, type, id, low, width, height, sill, code] of D.openings) {
      const grp = type === "door" ? gd : gn;
      const e = mk("line", {x1, y1, x2, y2, class: type === "door" ? "ld-door" : "ld-window", "stroke-width": 6 * u}, grp);
      mk("line", {x1, y1, x2, y2, class: "ld-hit", "stroke-width": 12 * u, "data-id": id}, grp);
      const size = `${width.toFixed(2)} m wide` + (height ? ` × ${height.toFixed(2)} m high` : "");
      info[id] = {kind: type, e, low, c: [(x1 + x2) / 2, (y1 + y2) / 2],
                  text: `<b>${type === "door" ? "Door" : "Window"}${code ? " " + esc(code) : ""}</b>${size}${type === "window" && sill ? `, sill ${sill.toFixed(2)} m` : ""}`};
    }
    for (const id in info) if (info[id].low) mk("circle", {cx: info[id].c[0], cy: info[id].c[1], r: 16 * u, class: "ld-ring", "stroke-width": 2.5 * u}, gc);
  }
  // hover: what it is; click: open the editor on it
  let hl = null;
  stage.addEventListener("mousemove", ev => {
    if (drag) return;
    const id = ev.target.dataset && ev.target.dataset.id, it = id && info[id];
    if (hl && hl !== it) { hl.e.classList.remove("hl"); hl = null; }
    if (!it) { tip.hidden = true; return; }
    hl = it; it.e.classList.add("hl");
    tip.innerHTML = it.text + (it.low ? '<br><span class="low">Worth a second look</span>' : "") +
                    (editUrl ? '<br><span class="go">Click to correct it</span>' : "");
    const r = stage.getBoundingClientRect();
    let x = ev.clientX - r.left + 14, y = ev.clientY - r.top + 14;
    tip.hidden = false;
    if (x + tip.offsetWidth > r.width - 8) x = ev.clientX - r.left - tip.offsetWidth - 14;
    if (y + tip.offsetHeight > r.height - 8) y = ev.clientY - r.top - tip.offsetHeight - 14;
    tip.style.left = `${x}px`; tip.style.top = `${y}px`;
  });
  stage.addEventListener("mouseleave", () => { tip.hidden = true; if (hl) { hl.e.classList.remove("hl"); hl = null; } });
  stage.addEventListener("click", ev => {
    if (moved) return;
    const id = ev.target.dataset && ev.target.dataset.id;
    if (id && editUrl) location.href = `${editUrl}?focus=${encodeURIComponent(id)}`;
  });
  // switches for each kind
  fig.querySelectorAll(".chip").forEach(b => b.addEventListener("click", () => {
    const on = b.getAttribute("aria-pressed") !== "true";
    b.setAttribute("aria-pressed", String(on));
    const hide = new Set((fig.dataset.hide || "").split(" ").filter(Boolean));
    on ? hide.delete(b.dataset.k) : hide.add(b.dataset.k);
    fig.dataset.hide = [...hide].join(" ");
  }));
  // zoom: the buttons, or Ctrl + scroll; drag to move around when zoomed in
  const setVB = () => { svg.setAttribute("viewBox", `${vb.x} ${vb.y} ${vb.w} ${vb.h}`); stage.classList.toggle("zoomed", vb.w < D.w - 1); draw(); };
  const zoom = (f, cx, cy) => {
    const w = Math.min(D.w, Math.max(D.w / 12, vb.w / f)), h = w * D.h / D.w;
    cx = cx ?? vb.x + vb.w / 2; cy = cy ?? vb.y + vb.h / 2;
    vb = {x: Math.min(Math.max(cx - (cx - vb.x) * w / vb.w, 0), D.w - w), y: Math.min(Math.max(cy - (cy - vb.y) * h / vb.h, 0), D.h - h), w, h};
    setVB();
  };
  const pt = ev => { const p = svg.createSVGPoint(); p.x = ev.clientX; p.y = ev.clientY; return p.matrixTransform(svg.getScreenCTM().inverse()); };
  fig.querySelector(".zin").onclick = () => zoom(1.5);
  fig.querySelector(".zout").onclick = () => zoom(1 / 1.5);
  fig.querySelector(".zfit").onclick = () => { vb = {x: 0, y: 0, w: D.w, h: D.h}; setVB(); };
  stage.addEventListener("wheel", ev => { if (!(ev.ctrlKey || ev.metaKey)) return; ev.preventDefault(); const p = pt(ev); zoom(Math.exp(-ev.deltaY * 0.002), p.x, p.y); }, {passive: false});
  let drag = null, moved = false;
  stage.addEventListener("pointerdown", ev => { moved = false; if (vb.w >= D.w - 1 || ev.button !== 0) return; drag = {x: ev.clientX, y: ev.clientY, vb: {...vb}}; });
  window.addEventListener("pointermove", ev => {
    if (!drag) return;
    const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
    if (!moved && Math.hypot(dx, dy) < 4) return;
    moved = true; stage.classList.add("panning"); tip.hidden = true;
    const f = vb.w / svg.clientWidth;
    vb = {...vb, x: Math.min(Math.max(drag.vb.x - dx * f, 0), D.w - vb.w), y: Math.min(Math.max(drag.vb.y - dy * f, 0), D.h - vb.h)};
    svg.setAttribute("viewBox", `${vb.x} ${vb.y} ${vb.w} ${vb.h}`);
  });
  window.addEventListener("pointerup", () => { drag = null; stage.classList.remove("panning"); });
  draw();
  let rt; window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(draw, 150); });
});
})();
</script>
"""
