"use strict";

const $ = (id) => document.getElementById(id);
const viewport = $("world-viewport");
const terrainCanvas = $("terrain-canvas");
const zoneCanvas = $("zone-canvas");
const trailCanvas = $("trail-canvas");
const villagerLayer = $("villager-layer");
const totemMarker = $("totem-marker");
const statusEl = $("map-status");

const camera = { cx: 0, cy: 0, cellPx: 8 };
let config = null;
let mode = "preview";
let selectedTerrain = "land";
let showZones = (() => {
  try {
    return localStorage.getItem("vv-map-show-zones") !== "false";
  } catch { return true; }
})();
const cells = new Map(); // "x,y" -> terrain, from the server
const draft = new Map(); // "x,y" -> terrain, unsaved edits
const savedZoneCells = new Map(); // "x,y" -> template, drawn zones from the server
const savedBeachZone = new Set(); // "x,y" saved Beach zone cells: boat-legal like water
const draftZones = new Map(); // "x,y" -> {template, erase}, unsaved edits
let resources = []; // non-hidden map resources in the viewport {x,y,kind}
let mapAssets = []; // saved map objects {id,kind,x,y,w,h}
let draftAssets = []; // [{kind,x,y}] unsaved placements
let draftAssetErases = new Set(); // saved asset ids to erase on save
let movingAsset = null; // saved asset picked up by the Move tool, awaiting its new cell
let movingObject = null; // villager-built shelter/farm picked up by the Move tool
let villagers = [];
let fires = []; // lit fires {x,y,place,name,remaining,total,fraction}
const villagerPrevCells = new Map(); // name -> {x, y} from the previous render, for move animation
const villagerHeadings = new Map(); // name -> unit {x, y} of the last move, for the cart behind
let followName = null;
let showCoords = (() => {
  try {
    return localStorage.getItem("vv-map-show-coords") === "true";
  } catch { return false; }
})();
let objects = [];
// Delayed replay: the map renders 2h behind the sim clock from the samples kept
// in IndexedDB (replay-store.js); settings and controls stay live.
// Replay delay in sim minutes, with an extra hour of stored buffer.
const REPLAY_DELAY = VVReplay.delay();
VVReplay.keep = REPLAY_DELAY + 60; // buffer beyond the delay before purging
let replayPace = 1; // sim minutes per real second (the world's speed setting)
let replayCursor = null;
const replayPositions = new Map(); // name -> eased {x, y} while the replay runs
let lastReplaySample = null; // the sample currently shown
let lastPanelT = null; // nearest-sample time the follow panel was built for
let lastAppliedMinute = null; // last whole virtual minute rendered
let replayLastTs = 0;
let lastWorldT = null;
let replayLoaded = false;
let paintMode = "terrain"; // "terrain" | "zone" | "asset"
let brushSize = 1; // NxN paint footprint for terrain/zone tools; assets keep their own footprint
// The grid is infinite: painting is not clamped to the seed bounds, so land
// terrain painted past the seed edge extends the world on save. Zone paint
// still gates on effective land-family terrain per cell (see paintZoneAt).
function brushCells(x, y) {
  const cells = [];
  for (let cy = y; cy < y + brushSize; cy++) {
    for (let cx = x; cx < x + brushSize; cx++) {
      cells.push({ x: cx, y: cy });
    }
  }
  return cells;
}
let selectedZone = null; // zone template, or null for the erase-zone tool
let waterType = "fresh"; // water zone variant: fresh, river or sea
let selectedAssetTool = null; // asset kind, or "erase", or null
let assetRot = ""; // rotation of the selected asset tool: "" default, "h" horizontal
const LAND_FAMILY = new Set(["land", "sand", "beach", "dirt", "fresh_water"]);
// A plotted boat needs beach or water on every footprint cell (server rule).
const BOAT_TERRAINS = new Set(["beach", "fresh_water", "river", "sea"]);
// A plotted shelter (cottage or camping tent) needs walkable ground on every
// footprint cell (server rule): sea/river are boat-walkable only, and trees are
// not walkable at all.
const SHELTER_TERRAINS = new Set(["land", "sand", "beach", "dirt", "fresh_water"]);
const SHELTER_KINDS = new Set(["cottage", "camping_tent"]);
// Terrain paint eligibility by prior effective terrain (server enforces the
// same sets in _save_map): land is the only terrain that may overwrite
// anything; sand/beach/dirt only convert land-family ground, water stays on
// water/land-family, and trees only grow on land-family ground or an existing
// tree. Sea stays the reset-to-water brush. Blocked cells are skipped
// silently: no draft is created.
const PAINT_ALLOWED_PRIOR = {
  sand: new Set(["land", "sand", "beach", "dirt"]),
  beach: new Set(["land", "sand", "beach", "dirt"]),
  dirt: new Set(["land", "sand", "beach", "dirt"]),
  fresh_water: new Set(["land", "sand", "beach", "dirt", "fresh_water", "river"]),
  river: new Set(["land", "sand", "beach", "dirt", "fresh_water", "river"]),
  tree: new Set(["land", "sand", "beach", "dirt", "tree"]),
};
const RESOURCE_COLORS = { wild_food: "#a3b18a", mineral: "#8a8d93", crops: "#7fb069", shellfish: "#e8d8a8", fresh_water: "#6fb7d6" };
let hoverCell = null;
let fetchTimer = null;
let lastFetchAt = 0;
let cameraSaveTimer = null;
// Remember the view so the next load opens where you left it (and loads the
// cached cells around it).
function saveCameraSoon() {
  clearTimeout(cameraSaveTimer);
  cameraSaveTimer = setTimeout(() => {
    VVMapCache.setMeta("camera", { cx: camera.cx, cy: camera.cy, cellPx: camera.cellPx });
  }, 500);
}

function key(x, y) { return `${x},${y}`; }

function fitSeed() {
  const w = viewport.clientWidth || 360;
  const h = viewport.clientHeight || 360;
  camera.cx = -0.5;
  camera.cy = -0.5;
  camera.cellPx = Math.max(0.05, Math.min(w, h) / 110);
}

function screenX(x) { return viewport.clientWidth / 2 + (x - camera.cx) * camera.cellPx; }
function screenY(y) { return viewport.clientHeight / 2 - (y - camera.cy) * camera.cellPx; }
function cellLeft(x) { return screenX(x) - camera.cellPx / 2; }
function cellTop(y) { return screenY(y) - camera.cellPx / 2; }

function screenToCell(px, py) {
  const x = Math.floor(camera.cx + (px - viewport.clientWidth / 2) / camera.cellPx + 0.5);
  const y = Math.floor(camera.cy - (py - viewport.clientHeight / 2) / camera.cellPx + 0.5);
  return { x, y };
}

function viewportBounds() {
  const w = viewport.clientWidth, h = viewport.clientHeight;
  return {
    x0: Math.floor(camera.cx - w / 2 / camera.cellPx - 1),
    x1: Math.ceil(camera.cx + w / 2 / camera.cellPx + 1),
    y0: Math.floor(camera.cy - h / 2 / camera.cellPx - 1),
    y1: Math.ceil(camera.cy + h / 2 / camera.cellPx + 1),
  };
}

function inView(x, y, b) { return x >= b.x0 && x <= b.x1 && y >= b.y0 && y <= b.y1; }

// Cache cap: the oldest fetched area is evicted first. Kept above the server's
// 400x400 viewport limit so one full fetch always fits.
// shortcut: fixed cap, no persistence; raise it if pan-back misses matter.
const CELL_CACHE_MAX = 200000;

// Ask for a margin around the viewport so short pans stay covered without a
// round trip, never exceeding the server's 400-cell per-axis limit.
function prefetchBounds() {
  const b = viewportBounds();
  const span = 400;
  const w = b.x1 - b.x0 + 1, h = b.y1 - b.y0 + 1;
  const mx = Math.min(Math.ceil(w / 2), Math.max(0, Math.floor((span - w) / 2)));
  const my = Math.min(Math.ceil(h / 2), Math.max(0, Math.floor((span - h) / 2)));
  return { x0: b.x0 - mx, y0: b.y0 - my, x1: b.x1 + mx, y1: b.y1 + my };
}

// A fetch is authoritative for its rect only: replace those cells and keep the
// rest cached, so panning back renders instantly.
function replaceRect(cache, b, entries) {
  for (const k of cache.keys()) {
    const [x, y] = k.split(",").map(Number);
    if (inView(x, y, b)) cache.delete(k);
  }
  for (const [k, v] of entries) cache.set(k, v);
  while (cache.size > CELL_CACHE_MAX) cache.delete(cache.keys().next().value);
}

function setStatus(text, isError = false) {
  statusEl.textContent = text;
  statusEl.classList.toggle("error", isError);
}
function draftStatus() {
  const total = draft.size + draftZones.size + draftAssets.length + draftAssetErases.size;
  if (total) setStatus(`Unsaved changes: ${total} cell${total === 1 ? "" : "s"}`);
  else if (!statusEl.textContent.startsWith("Saved") && !statusEl.textContent.startsWith("Discarded")) setStatus("");
}

function gridStep() {
  if (camera.cellPx >= 10) return 1;
  if (camera.cellPx >= 1) return 10;
  return 100;
}

function updateGrid() {
  const spacing = gridStep() * camera.cellPx;
  const ox = ((screenX(-0.5) % spacing) + spacing) % spacing;
  const oy = ((cellTop(0) % spacing) + spacing) % spacing;
  viewport.style.backgroundSize = `${spacing}px ${spacing}px`;
  viewport.style.backgroundPosition = `${ox}px ${oy}px`;
}

function sizeCanvas(canvas) {
  // Backing store at device pixels; drawing stays in CSS pixels via the transform.
  const w = viewport.clientWidth, h = viewport.clientHeight;
  const dpr = window.devicePixelRatio || 1;
  const bw = Math.max(1, Math.round(w * dpr)), bh = Math.max(1, Math.round(h * dpr));
  if (canvas.width !== bw || canvas.height !== bh) { canvas.width = bw; canvas.height = bh; }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return ctx;
}

function terrainColor(terrain) {
  return (config && config.terrain[terrain] && config.terrain[terrain].color) || "#7fb069";
}

// Integer-aligned cell rect shared by every layer: at sub-pixel zoom Math.max(1, cellPx)
// would otherwise paint 1px rects at fractional positions, each row overwriting the
// last and shearing the whole map. Sharing the rounded edges means cells never
// overlap and never leave a gap, at any zoom.
function cellRect(x, y) {
  const s = Math.max(1, camera.cellPx);
  const px = Math.round(cellLeft(x)), py = Math.round(cellTop(y));
  return {
    px, py,
    w: Math.max(1, Math.round(cellLeft(x) + s) - px),
    h: Math.max(1, Math.round(cellTop(y) + s) - py),
  };
}

function paintTerrainCell(ctx, x, y, terrain, hatched) {
  const { px, py, w, h } = cellRect(x, y);
  ctx.fillStyle = terrainColor(terrain);
  ctx.fillRect(px, py, w, h);
  if (hatched) {
    // Draft overlay: flat translucent wash + dashed ink border. The old 8px white
    // hatch tile broke into scratchy dashes at small cell sizes.
    ctx.fillStyle = "rgba(255,255,255,0.3)";
    ctx.fillRect(px, py, w, h);
    // Below 3px a dashed 1px border on a sub-pixel rect renders as stray
    // white dashes: the wash alone marks the draft.
    if (Math.min(w, h) >= 3) {
      ctx.strokeStyle = "rgba(44,36,26,0.9)";
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 2]);
      ctx.strokeRect(px + 0.5, py + 0.5, w - 1, h - 1);
      ctx.setLineDash([]);
    }
  }
}

function drawResourceDots(ctx, b) {
  const r = Math.max(1, camera.cellPx * 0.18);
  for (const res of resources) {
    if (!inView(res.x, res.y, b)) continue;
    ctx.fillStyle = RESOURCE_COLORS[res.kind] || "#44403c";
    ctx.beginPath();
    ctx.arc(screenX(res.x), screenY(res.y), r, 0, Math.PI * 2);
    ctx.fill();
  }
}

function renderTerrain() {
  const ctx = sizeCanvas(terrainCanvas);
  ctx.clearRect(0, 0, viewport.clientWidth, viewport.clientHeight);
  // Unplotted cells default to sea.
  ctx.fillStyle = terrainColor(config && config.default_terrain ? config.default_terrain : "sea");
  ctx.fillRect(0, 0, viewport.clientWidth, viewport.clientHeight);
  const paint = (x, y, terrain, hatched) => paintTerrainCell(ctx, x, y, terrain, hatched);
  // The totem cell never stores terrain (painting skips it), so it would show
  // the sea background under the totem: borrow a neighbour's terrain instead.
  const totem = (config && config.totem) || { x: 0, y: 0 };
  if (!cells.has(key(totem.x, totem.y))) {
    const near = cells.get(key(totem.x + 1, totem.y)) || cells.get(key(totem.x - 1, totem.y))
      || cells.get(key(totem.x, totem.y + 1)) || cells.get(key(totem.x, totem.y - 1));
    if (near) paint(totem.x, totem.y, near, false);
  }
  // Preview shows the saved terrain only; the draft is drawn (washed) in edit mode.
  const editing = mode === "edit";
  const b = viewportBounds();
  for (const [k, terrain] of cells) {
    if (editing && draft.has(k)) continue;
    const [x, y] = k.split(",").map(Number);
    if (!inView(x, y, b)) continue;
    paint(x, y, terrain, false);
  }
  if (editing) {
    for (const [k, terrain] of draft) {
      const [x, y] = k.split(",").map(Number);
      if (!inView(x, y, b)) continue;
      paint(x, y, terrain, true);
    }
  }
  // Resource dots: always drawn for the non-hidden kinds the server sent.
  drawResourceDots(ctx, b);
}

// Repaint one terrain cell in place after a draft change: the saved terrain (or
// the sea default), the draft wash on top, then any resource dot at that cell.
function repaintTerrainCell(x, y) {
  const ctx = terrainCanvas.getContext("2d");
  if (!ctx) return;
  const { px, py, w, h } = cellRect(x, y);
  ctx.clearRect(px, py, w, h);
  const k = key(x, y);
  const draftTerrain = mode === "edit" ? draft.get(k) : undefined;
  if (draftTerrain !== undefined) {
    paintTerrainCell(ctx, x, y, draftTerrain, true);
  } else {
    const saved = cells.get(k);
    if (saved !== undefined) paintTerrainCell(ctx, x, y, saved, false);
    else if (config && config.totem && x === config.totem.x && y === config.totem.y) {
      // The totem cell has no stored terrain: match renderTerrain's neighbour fill.
      const near = cells.get(key(x + 1, y)) || cells.get(key(x - 1, y)) || cells.get(key(x, y + 1)) || cells.get(key(x, y - 1));
      paintTerrainCell(ctx, x, y, near || "land", false);
    }
    else {
      ctx.fillStyle = terrainColor(config && config.default_terrain ? config.default_terrain : "sea");
      ctx.fillRect(px, py, w, h);
    }
  }
  const r = Math.max(1, camera.cellPx * 0.18);
  for (const res of resources) {
    if (res.x !== x || res.y !== y) continue;
    ctx.fillStyle = RESOURCE_COLORS[res.kind] || "#44403c";
    ctx.beginPath();
    ctx.arc(screenX(res.x), screenY(res.y), r, 0, Math.PI * 2);
    ctx.fill();
  }
}

function templateColor(name) {
  const tpl = config && config.zone_templates && config.zone_templates[name];
  return tpl ? tpl.color : "#44403c";
}

function drawSavedZoneCell(ctx, x, y, template) {
  const { px, py, w, h } = cellRect(x, y);
  ctx.globalAlpha = template === "village" ? 0.35 : 0.45;
  ctx.fillStyle = templateColor(template);
  ctx.fillRect(px, py, w, h);
  ctx.globalAlpha = 1;
}

function drawDraftZoneCell(ctx, x, y, entry) {
  const { px, py, w, h } = cellRect(x, y);
  const bw = Math.max(1, w - 2), bh = Math.max(1, h - 2);
  if (entry.erase) {
    ctx.strokeStyle = "rgba(44,36,26,0.9)";
    ctx.lineWidth = 2;
    ctx.setLineDash([4, 3]);
    ctx.strokeRect(px + 1, py + 1, bw, bh);
    ctx.beginPath();
    ctx.moveTo(px + 2, py + 2);
    ctx.lineTo(px + w - 2, py + h - 2);
    ctx.moveTo(px + w - 2, py + 2);
    ctx.lineTo(px + 2, py + h - 2);
    ctx.stroke();
    ctx.setLineDash([]);
  } else {
    // Draft zones never render over effectively-sea cells (e.g. terrain
    // repainted to sea after the zone was drafted in the same session).
    if (!LAND_FAMILY.has(effectiveTerrainAt(x, y))) return;
    ctx.globalAlpha = 0.3;
    ctx.fillStyle = templateColor(entry.template);
    ctx.fillRect(px, py, w, h);
    ctx.globalAlpha = 1;
    ctx.strokeStyle = templateColor(entry.template);
    ctx.lineWidth = 2;
    ctx.setLineDash([5, 3]);
    ctx.strokeRect(px + 1, py + 1, bw, bh);
    ctx.setLineDash([]);
  }
}

function renderZones() {
  const ctx = sizeCanvas(zoneCanvas);
  ctx.clearRect(0, 0, viewport.clientWidth, viewport.clientHeight);
  if (!showZones || !config) return;
  const editing = mode === "edit";
  const b = viewportBounds();
  for (const [k, template] of savedZoneCells) {
    if (editing && draftZones.has(k)) continue;
    const [x, y] = k.split(",").map(Number);
    if (!inView(x, y, b)) continue;
    drawSavedZoneCell(ctx, x, y, template);
  }
  if (editing) {
    for (const [k, entry] of draftZones) {
      const [x, y] = k.split(",").map(Number);
      if (!inView(x, y, b)) continue;
      drawDraftZoneCell(ctx, x, y, entry);
    }
  }
}

// Repaint one zone cell in place after a draft change: saved zone under it,
// then the draft (paint or erase cross) on top, matching renderZones.
function repaintZoneCell(x, y) {
  const ctx = zoneCanvas.getContext("2d");
  if (!ctx) return;
  const { px, py, w, h } = cellRect(x, y);
  ctx.clearRect(px, py, w, h);
  if (!showZones || !config) return;
  const k = key(x, y);
  const entry = mode === "edit" ? draftZones.get(k) : undefined;
  const saved = savedZoneCells.get(k);
  if (saved && !entry) drawSavedZoneCell(ctx, x, y, saved);
  if (entry) drawDraftZoneCell(ctx, x, y, entry);
}

function assetSize(a) {
  const info = (config && config.assets && config.assets[a.kind]) || { w: a.w || 1, h: a.h || 1 };
  let w = info.w, h = info.h;
  if (info.rotatable && (a.rot || "") === "h") [w, h] = [h, w];
  return { w, h };
}

function assetCells(a) {
  const { w, h } = assetSize(a);
  const cells = [];
  for (let dx = 0; dx < w; dx++) for (let dy = 0; dy < h; dy++) cells.push(key(a.x + dx, a.y + dy));
  return cells;
}

// Assets may be plotted anywhere on the infinite grid (integer coords).

function renderAssets() {
  document.querySelectorAll(".map-asset").forEach((el) => el.remove());
  const mk = (a, cls, label) => {
    const { w, h } = assetSize(a);
    const el = document.createElement("div");
    el.className = `map-asset ${cls} asset-${a.kind}`;
    el.title = label;
    el.setAttribute("aria-label", label);
    el.style.width = `${w * camera.cellPx}px`;
    el.style.height = `${h * camera.cellPx}px`;
    el.style.transform = `translate(${cellLeft(a.x)}px, ${cellTop(a.y + h - 1)}px)`;
    villagerLayer.appendChild(el);
  };
  for (const a of mapAssets) {
    if (config && config.assets && config.assets[a.kind] && config.assets[a.kind].shelter) continue; // drawn as a shelter object
    if (draftAssetErases.has(a.id)) mk(a, "erasing", `${objectLabel(a)} (to erase)`);
    else if (movingAsset && a.id === movingAsset.id) mk(a, "moving", `${objectLabel(a)} (moving)`);
    else mk(a, "saved", objectLabel(a));
  }
  if (mode === "edit") for (const a of draftAssets) mk(a, "draft", `${objectLabel(a)} (unsaved)`);
}

function effectiveTerrainAt(x, y) {
  const k = key(x, y);
  if (draft.has(k)) return draft.get(k);
  if (cells.has(k)) return cells.get(k);
  return (config && config.default_terrain) || "sea";
}

// Saved terrain only (no draft): a boat is validated before this save's
// terrain is applied, so drafted water does not make a cell boat-legal.
function savedTerrainAt(x, y) {
  const k = key(x, y);
  return cells.has(k) ? cells.get(k) : ((config && config.default_terrain) || "sea");
}

// ---- distance calculator -------------------------------------------------
// Same rule as map_config.walk_minutes: 20 cells/min (the engine's 20 m/min at
// 1 cell = 1 m), destination terrain factor.
const WALK_SPEED_CELLS_PER_MIN = 20.0;
let measureMode = false;
let measureA = null;
let measureB = null;

function measureDistance(a, b) {
  return Math.hypot(b.x - a.x, b.y - a.y); // 1 cell = 1 m
}
function measureTravelMinutes(a, b) {
  let factor = 1.0;
  const info = config && config.terrain && config.terrain[savedTerrainAt(b.x, b.y)];
  if (info && info.speed > 0 && info.speed <= 1) factor = info.speed;
  return Math.max(1, Math.ceil(measureDistance(a, b) / (WALK_SPEED_CELLS_PER_MIN * factor)));
}
function formatDistance(m) {
  return m >= 1000 ? `${(m / 1000).toFixed(2)} km` : `${Math.round(m)} m`;
}
function formatMinutes(min) {
  return min >= 60 ? `${Math.floor(min / 60)} h ${min % 60} min` : `${min} min`;
}

function renderMeasure() {
  const layer = $("measure-layer");
  const markerA = $("measure-marker-a"), markerB = $("measure-marker-b");
  const ready = measureMode && measureA;
  const line = $("measure-line");
  layer.hidden = !ready;
  markerA.hidden = !ready;
  markerB.hidden = !(ready && measureB);
  line.hidden = !(ready && measureB);
  if (!ready) return;
  layer.setAttribute("viewBox", `0 0 ${viewport.clientWidth} ${viewport.clientHeight}`);
  placeMarker(markerA, measureA.x, measureA.y);
  if (!measureB) return;
  placeMarker(markerB, measureB.x, measureB.y);
  line.setAttribute("x1", screenX(measureA.x));
  line.setAttribute("y1", screenY(measureA.y));
  line.setAttribute("x2", screenX(measureB.x));
  line.setAttribute("y2", screenY(measureB.y));
}

function renderMeasurePanel() {
  $("measure-panel").hidden = !measureMode;
  if (!measureMode) return;
  const points = $("measure-points");
  if (!measureA) points.textContent = "Click point A on the map.";
  else if (!measureB) points.textContent = `A (${measureA.x}, ${measureA.y}) · click point B.`;
  else points.textContent = `A (${measureA.x}, ${measureA.y}) to B (${measureB.x}, ${measureB.y})`;
  const ready = measureA && measureB;
  $("measure-distance").textContent = ready ? formatDistance(measureDistance(measureA, measureB)) : "-";
  $("measure-travel").textContent = ready ? formatMinutes(measureTravelMinutes(measureA, measureB)) : "-";
}

function setMeasure(on) {
  measureMode = on;
  if (on && mode !== "preview") setMode("preview");
  measureA = null;
  measureB = null;
  viewport.classList.toggle("measuring", on);
  $("measure-toggle").setAttribute("aria-pressed", String(on));
  renderMeasure();
  renderMeasurePanel();
}

function renderHover() {
  const el = $("hover-cell");
  if (mode !== "edit" || !hoverCell) { el.hidden = true; return; }
  const s = Math.max(1, camera.cellPx);
  let w = 1, h = 1;
  let ax = hoverCell.x, ay = hoverCell.y;
  if (paintMode === "asset" && selectedAssetTool && selectedAssetTool !== "erase" && config && config.assets[selectedAssetTool]) {
    ({ w, h } = assetSize({ kind: selectedAssetTool, rot: assetRot }));
  } else {
    const cells = brushCells(hoverCell.x, hoverCell.y);
    if (!cells.length) { el.hidden = true; return; }
    ax = cells[0].x; w = Math.max(...cells.map((c) => c.x)) - ax + 1;
    h = Math.max(...cells.map((c) => c.y)) - cells[0].y + 1; ay = cells[0].y;
  }
  el.style.width = `${w * s}px`;
  el.style.height = `${h * s}px`;
  // left/top, not transform: a transformed element stays on a composited layer
  // and its old position can be left behind as a trail while dragging.
  el.style.left = `${cellLeft(ax)}px`;
  el.style.top = `${cellTop(ay + h - 1)}px`;
  el.hidden = false;
}

function placeMarker(el, x, y) {
  el.style.transform =
    `translate(${screenX(x)}px, ${screenY(y)}px) translate(-50%, -50%)`;
}

function variantLabel(id) {
  // Exact name: the asset's configured label when there is one (Camping tent,
  // Cottage), otherwise the id in sentence case (Bush tent, Driftwood hut).
  const asset = config && config.assets && config.assets[id];
  if (asset && asset.label) return asset.label;
  return id.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

function objectLabel(obj) {
  const kind = obj.kind || "object";
  const owners = (obj.owners || []).filter(Boolean);
  let name = variantLabel(kind);
  if (kind === "shelter" && obj.variant) {
    name = variantLabel(obj.variant);
  }
  if (kind === "shelter_site") {
    const variant = (obj.variant || "").replace(/_/g, " ");
    name = `Shelter site${variant ? ` (${variant})` : ""} · ${obj.phase || "build"} ${obj.progress || 0}%`;
  }
  if (kind === "grave" && obj.name) name = `Grave of ${obj.name}`;
  return owners.length ? `${name} of ${owners.join(", ")}` : name;
}

let objectRotations = {};
try {
  objectRotations = JSON.parse(localStorage.getItem("vv-map-object-rotations") || "{}") || {};
} catch { objectRotations = {}; }

function objectKey(obj) { return `${obj.kind}:${obj.x}:${obj.y}`; }

function objectRot(obj) { return objectRotations[objectKey(obj)] || ""; }

function objectSize(obj) {
  let w = Math.max(1, obj.w || 1), h = Math.max(1, obj.h || 1);
  if (objectRot(obj) === "h") [w, h] = [h, w];
  return { w, h };
}

function rotateObject(obj) {
  objectRotations[objectKey(obj)] = objectRot(obj) === "h" ? "" : "h";
  try {
    localStorage.setItem("vv-map-object-rotations", JSON.stringify(objectRotations));
  } catch { /* storage may be unavailable */ }
}

function objectByKey(k) {
  return objects.find((o) => objectKey(o) === k)
    || mapAssets.find((a) => objectKey(a) === k) || null;
}

function objectAtCell(cx, cy) {
  for (const obj of objects) {
    const { w, h } = objectSize(obj);
    if (cx >= obj.x && cx <= obj.x + w - 1 && cy >= obj.y && cy <= obj.y + h - 1) return obj;
  }
  for (const a of mapAssets) {
    if (draftAssetErases.has(a.id)) continue;
    const { w, h } = assetSize(a);
    if (cx >= a.x && cx <= a.x + w - 1 && cy >= a.y && cy <= a.y + h - 1) return a;
  }
  return null;
}

const objectLabelEl = $("object-label");
let pinnedObject = null;
let labelPos = { x: 0, y: 0 };

function showObjectLabel(obj, px, py) {
  if (!objectLabelEl) return;
  labelPos = { x: px, y: py };
  objectLabelEl.textContent = objectLabel(obj);
  if (obj.kind === "shelter") {
    const rotate = document.createElement("button");
    rotate.type = "button";
    rotate.className = "object-rotate";
    rotate.textContent = objectRot(obj) === "h" ? "Rotate (H)" : "Rotate (V)";
    rotate.setAttribute("aria-label", `Rotate ${objectLabel(obj)}`);
    rotate.addEventListener("pointerdown", (event) => event.stopPropagation());
    rotate.addEventListener("click", (event) => {
      event.stopPropagation();
      rotateObject(obj);
      renderVillagers();
      showObjectLabel(obj, labelPos.x, labelPos.y);
    });
    objectLabelEl.appendChild(rotate);
  }
  objectLabelEl.hidden = false;
  const pad = 8;
  const maxX = Math.max(pad, viewport.clientWidth - objectLabelEl.offsetWidth - pad);
  const maxY = Math.max(pad, viewport.clientHeight - objectLabelEl.offsetHeight - pad);
  objectLabelEl.style.transform =
    `translate(${Math.max(pad, Math.min(px + 10, maxX))}px, ${Math.max(pad, Math.min(py + 10, maxY))}px)`;
}

function hideObjectLabel(force = false) {
  if (!objectLabelEl || (pinnedObject && !force)) return;
  objectLabelEl.hidden = true;
}

function pinObject(obj, px, py) {
  if (pinnedObject === objectKey(obj)) {
    pinnedObject = null;
    hideObjectLabel(true);
    return;
  }
  pinnedObject = objectKey(obj);
  showObjectLabel(obj, px, py);
}


function followedVillager() { return villagers.find((v) => v.name === followName) || null; }

// The follow panel shows the replayed state, so it matches the delayed marker.
function replayedVillager(name) {
  if (!lastReplaySample) return null;
  return (lastReplaySample.villagers || []).find((v) => v.name === name) || null;
}

function applyFollow(hard = false) {
  const v = followedVillager();
  if (followName && !v) followName = null;
  if (!v) return;
  const replay = replayPositions.get(v.name);
  const pos = replay || v.cell;
  if (hard) { camera.cx = pos.x; camera.cy = pos.y; return; }
  // Dead zone: keep the camera still while the dot is near the centre, so the
  // followed villager visibly walks instead of being pinned to one spot. Past
  // the zone, follow at the edge (only the excess travels) instead of snapping
  // back to the centre, so the view never jumps.
  const zoneX = viewport.clientWidth / 2 / camera.cellPx * 0.35;
  const zoneY = viewport.clientHeight / 2 / camera.cellPx * 0.35;
  const dx = pos.x - camera.cx;
  if (Math.abs(dx) > zoneX) camera.cx = pos.x - Math.sign(dx) * zoneX;
  const dy = pos.y - camera.cy;
  if (Math.abs(dy) > zoneY) camera.cy = pos.y - Math.sign(dy) * zoneY;
}
function setFollow(name) {
  followName = name;
  $("follow-toggle").setAttribute("aria-pressed", String(!!followName));
  applyFollow(true); scheduleRender();
}
function followNext() {
  if (!villagers.length) { setStatus("No villager to follow yet."); return; }
  const idx = villagers.findIndex((v) => v.name === followName);
  setFollow(villagers[(idx + 1) % villagers.length].name);
}
function renderFollowPanel() {
  const panel = $("follow-panel"); const live = followedVillager();
  if (!followName || !live) { panel.hidden = true; $("follow-name").textContent=""; $("follow-name").style.color=""; $("follow-index").textContent=""; $("follow-place").textContent=""; $("follow-stats").innerHTML=""; return; }
  const v = { ...live, ...(replayedVillager(followName) || {}) };
  panel.hidden = false;
  $("follow-name").textContent = v.name;
  $("follow-name").style.color = VVVillager.colorOf(v.name, villagers);
  $("follow-index").textContent = `${villagers.findIndex((x) => x.name === v.name) + 1} / ${villagers.length}`;
  $("follow-next").disabled = villagers.length < 2;
  // The sub-title shows the newest action, without its timestamp; the place
  // stands in when nothing has happened yet.
  const event = v.latest_event;
  const eventText = event ? (event.detail || event.action || event.event || "") : "";
  const placeEl = $("follow-place");
  placeEl.textContent = eventText || v.place || "";
  placeEl.title = eventText
    ? [event.day != null ? `Day ${event.day}` : "", event.clock, eventText].filter(Boolean).join(" ")
    : (v.place || "");
  const box = $("follow-stats"); box.innerHTML = "";
  for (const f of ["health","hunger","thirst","energy"]) {
    if (typeof v[f] !== "number") continue;
    const value = Math.round(v[f]);
    const el = document.createElement("span");
    el.className = "pill stat";
    el.dataset.level = f === "health"
      ? (value < 40 ? "danger" : value < 70 ? "warn" : "")
      : (value < 20 ? "danger" : value < 40 ? "warn" : "");
    const label = document.createElement("span");
    label.className = "stat-label";
    label.textContent = f;
    const amount = document.createElement("strong");
    amount.className = "stat-value";
    amount.textContent = String(value);
    el.append(label, amount);
    box.appendChild(el);
  }
  {
    const wetness = typeof v.wetness === "number" ? Math.round(v.wetness) : null;
    const conditions = Array.isArray(v.conditions) ? v.conditions : [];
    const addState = (text, kind) => {
      const el = document.createElement("span");
      el.className = `pill state ${kind}`;
      el.textContent = text;
      box.appendChild(el);
    };
    if (conditions.includes("cold")) addState("cold", "cold");
    if (wetness !== null) {
      if (wetness >= 50) addState(`soaked ${wetness}`, "soaked");
      else if (wetness > 0) addState(`wet ${wetness}`, "wet");
      else addState("dry", "dry");
    } else {
      for (const condition of conditions) if (condition !== "cold") addState(condition, condition);
    }
  }
  { const terrain = v.terrain || "sea"; const tpl = v.template || null;
    const tplLabel = tpl && config && config.zone_templates && config.zone_templates[tpl] ? config.zone_templates[tpl].label || tpl : tpl;
    const el=document.createElement("span"); el.className="pill zone";
    el.textContent = tpl ? `${terrain} · ${tplLabel} zone` : `${terrain} · no drawn zone`;
    box.appendChild(el); }
  {
    for (const [name, n] of Object.entries(v.inventory || {}).filter(([, count]) => count > 0)) {
      const el = document.createElement("span");
      el.className = "pill item";
      el.textContent = `${name} ${n}`;
      box.appendChild(el);
    }
  }
  if (typeof v.carried_weight === "number") {
    const el = document.createElement("span");
    el.className = "pill weight";
    const kg = (n) => Math.round((n || 0) * 10) / 10;
    el.textContent = `${kg(v.carried_weight)} / ${kg(v.carry_capacity)} kg`;
    el.title = "carried weight / carry capacity";
    box.appendChild(el);
  }
}
function renderVillagers() {
  const size = Math.round(Math.max(10, Math.min(28, camera.cellPx * 0.9)));
  villagerLayer.innerHTML = "";
  renderAssets();
  for (const obj of objects) {
    const { w, h } = objectSize(obj);
    const unit = Math.max(size, camera.cellPx);
    const el = document.createElement("div");
    el.className = `object-cell kind-${obj.kind}`;
    const label = objectLabel(obj);
    el.title = label;
    el.setAttribute("aria-label", label);
    el.style.width = `${w * unit}px`;
    el.style.height = `${h * unit}px`;
    if (obj.kind === "shelter" || obj.kind === "boat" || obj.kind === "shelter_site") {
      el.style.transform = `translate(${cellLeft(obj.x)}px, ${cellTop(obj.y + h - 1)}px)`;
    } else {
      placeMarker(el, obj.x, obj.y);
    }
    if (obj.kind === "shelter_site") {
      const p = Math.max(0, Math.min(100, obj.progress || 0));
      el.style.backgroundImage = `linear-gradient(to top, rgba(139, 90, 43, 0.35) ${p}%, transparent 0)`;
    }
    if (movingObject && objectKey(obj) === objectKey(movingObject)) el.classList.add("moving");
    villagerLayer.appendChild(el);
  }
  for (const fire of fires) {
    // A fire made at a place keeps burning there after the villager leaves and
    // dims with the minutes left, so it fades out instead of vanishing.
    const el = document.createElement("div");
    el.className = "fire-cell";
    const left = Math.max(0, Math.round(fire.remaining));
    const label = `${fire.name ? `${fire.name}'s ` : ""}fire${fire.place ? ` at ${fire.place}` : ""} (${left} min left)`;
    el.title = label;
    el.setAttribute("aria-label", label);
    el.style.opacity = String(0.25 + 0.75 * (fire.fraction ?? 1));
    const s = Math.max(8, camera.cellPx);
    el.style.width = el.style.height = `${s}px`;
    placeMarker(el, fire.x, fire.y);
    villagerLayer.appendChild(el);
  }
  for (const v of villagers) {
    const replay = replayPositions.get(v.name);
    const prev = villagerPrevCells.get(v.name);
    const at = replay || v.cell;
    let heading = villagerHeadings.get(v.name);
    if (prev && (prev.x !== at.x || prev.y !== at.y)) {
      // Front is where the villager heads, so keep a clean 4-way unit heading.
      const dx = at.x - prev.x;
      const dy = at.y - prev.y;
      heading = Math.abs(dx) >= Math.abs(dy)
        ? { x: Math.sign(dx), y: 0 } : { x: 0, y: Math.sign(dy) };
      villagerHeadings.set(v.name, heading);
    }
    heading = heading || { x: 0, y: 1 };
    if (v.cart) {
      // 1x1 cart, owned by its villager, one cell behind the heading.
      const cart = document.createElement("div");
      const wheeled = v.cart.type === "wheeled";
      cart.className = `cart-cell kind-${wheeled ? "wheeled" : "sled"}`;
      const label = `${v.cart.owner || v.name}'s ${wheeled ? "wheeled cart" : "sled"}`;
      cart.title = label;
      cart.setAttribute("aria-label", label);
      cart.style.width = cart.style.height = `${Math.max(8, size * 0.8)}px`;
      placeMarker(cart, at.x - heading.x, at.y - heading.y);
      villagerLayer.appendChild(cart);
    }
    const el = document.createElement("div");
    el.className = "villager-cell" + (v.name === followName ? " followed" : "");
    el.dataset.name = v.name;
    el.setAttribute("role", "button");
    el.tabIndex = 0;
    el.style.backgroundColor = v.color;
    el.style.width = el.style.height = `${size}px`;
    const where = `${Math.round(at.x * 10) / 10}, ${Math.round(at.y * 10) / 10}`;
    el.title = showCoords ? `${v.name} (${where})` : v.name;
    el.setAttribute("aria-label", showCoords ? `${v.name} at ${where}` : v.name);
    villagerLayer.appendChild(el);
    if (showCoords) {
      const coords = document.createElement("div");
      coords.className = "villager-coords";
      coords.textContent = `${v.name} ${where}`;
      coords.setAttribute("aria-hidden", "true");
      coords.style.transform = `translate(${screenX(at.x)}px, ${screenY(at.y)}px) translate(${size / 2 + 4}px, -50%)`;
      villagerLayer.appendChild(coords);
    }
    if (replay) {
      // The replay loop owns villager positions while it runs.
      el.classList.add("no-transition");
      placeMarker(el, replay.x, replay.y);
    } else if (prev && (prev.x !== v.cell.x || prev.y !== v.cell.y)) {
      // FLIP: paint the old cell first, flush it, then move so the CSS
      // transform transition animates the cell-to-cell walk.
      el.classList.add("no-transition");
      placeMarker(el, prev.x, prev.y);
      void el.offsetWidth;
      el.classList.remove("no-transition");
      placeMarker(el, v.cell.x, v.cell.y);
    } else {
      // First render or camera-only change (zoom/pan): never animate.
      el.classList.add("no-transition");
      placeMarker(el, v.cell.x, v.cell.y);
    }
    villagerPrevCells.set(v.name, replay ? { x: replay.x, y: replay.y } : { x: v.cell.x, y: v.cell.y });
  }
  const t = (config && config.totem) || { x: 0, y: 0 };
  totemMarker.style.width = totemMarker.style.height = `${Math.max(14, size)}px`;
  placeMarker(totemMarker, t.x, t.y);
}

function render() {
  applyFollow();
  renderFollowPanel();
  updateGrid();
  renderTerrain();
  renderZones();
  renderHover();
  renderVillagers();
  renderMeasure();
}

// Coalesce draws to one per animation frame: pointermove, wheel, key and resize
// handlers can fire several times per frame, and each render redraws every layer.

let renderQueued = false;
function scheduleRender() {
  if (renderQueued) return;
  renderQueued = true;
  requestAnimationFrame(() => { renderQueued = false; render(); });
}

// ---- delayed replay -------------------------------------------------------

function trackClock(state) {
  if (state.clock == null || state.day == null) return;
  const t = VVReplay.clockMinutes(state.day, state.clock);
  // The world clock is event-driven (it can sit still, then jump by an
  // action's minutes), so the replay never extrapolates from it: it eases
  // toward newest - delay instead. `speed` only dates the samples.
  const speed = Number(state.speed);
  if (speed >= 1 && speed <= 3) replayPace = speed;
  lastWorldT = t;
  if (!replayLoaded) {
    replayLoaded = true;
    VVReplay.load(t - VVReplay.keep);
  }
  VVReplay.prune(t - VVReplay.keep);
}

// One sample per map poll, keyed by sim time; the replay renders it later.
// Stamped with the last polled clock (no extrapolation): the clock is
// event-driven, and extrapolating would overshoot while the sim is paused.
// Full villager entries are stored so the follow panel can show the replayed
// state (place, needs, latest event) instead of the live one.
function recordSample(data) {
  if (lastWorldT === null) return;
  VVReplay.append({
    t: Math.round(lastWorldT * 100) / 100,
    villagers: data.villagers || [],
  });
}

// The world poll also seeds the timeline with the latest known villager cells,
// so the replay keeps working when the map stream cannot deliver.
function recordSampleFromState() {
  if (lastWorldT === null || !villagers.length) return;
  VVReplay.append({
    t: Math.round(lastWorldT * 100) / 100,
    villagers: villagers.map((v) => ({ ...v, cell: { ...(v.cell || {}) } })),
  });
}

function replayFrame(ts) {
  requestAnimationFrame(replayFrame);
  const samples = VVReplay.samples();
  if (!samples.length) return;
  const newest = samples[samples.length - 1].t;
  const span = newest - samples[0].t;
  // Clamp dt: a hidden tab stops rAF, and the first frame back would otherwise
  // fast-forward by the whole hidden time.
  const dt = replayLastTs ? Math.min(0.25, (ts - replayLastTs) / 1000) : 0;
  replayLastTs = ts;
  const target = newest - REPLAY_DELAY;
  if (span < REPLAY_DELAY) {
    // Until the buffer holds the whole delay, show live (the newest sample).
    replayCursor = newest;
  } else {
    // Tick at the world's speed and correct gently (0.5x-1.5x). The clock is
    // event-driven: it stalls between actions and bursts after them, so
    // chasing the newest sample hard made the time freeze then race.
    if (replayCursor === null) replayCursor = target;
    const err = target - replayCursor;
    if (err < -60) {
      // Buffer just filled: one-time snap from the live edge back to the delay.
      replayCursor = target;
    } else if (err > 30) {
      replayCursor += dt * replayPace * 1.25; // catch up gently, never race
    } else if (err > -30) {
      replayCursor += dt * replayPace; // steady 1x tick
    }
    // Beyond 30 min ahead: hold until the world clock advances.
  }
  const sample = VVReplay.at(replayCursor);
  if (!sample) return;
  // The dot walks every frame; the clock text only changes per virtual minute.
  applyReplayFrame(sample, dt);
  const minute = Math.floor(replayCursor);
  if (minute !== lastAppliedMinute) {
    lastAppliedMinute = minute;
    applyReplayClock(sample);
    applyTheme(target);
  }
}

function applyReplayClock(sample) {
  const { day, clock } = VVReplay.minutesClock(sample.t);
  const dayEl = $("world-day"), clockEl = $("world-clock");
  const date = villageDate(day);
  if (dayEl.textContent !== date) dayEl.textContent = date;
  if (clockEl.textContent !== clock) clockEl.textContent = clock;
  renderWorldEvents(); // relative ages tick with the delayed clock
}

// The theme follows the delayed target (the same instant the dashboard uses),
// not the live edge the replay shows while its buffer is still filling.
function applyTheme(t) {
  const { clock } = VVReplay.minutesClock(t);
  const [hour, minute] = clock.split(":").map(Number);
  const phase = phaseFor(hour + minute / 60);
  if (document.documentElement.dataset.phase === phase) return;
  document.documentElement.dataset.phase = phase;
  try { localStorage.setItem("vv-phase", phase); } catch (err) { /* private mode */ }
}

function applyReplayFrame(sample, dt) {
  // One cell is one metre and the log's own timeline is the truth: route the
  // dot toward each sample at the map's walk speed, around non-walkable cells.
  // Stepping every frame (not once per minute) keeps the dot walking instead
  // of jumping a minute's distance at a time.
  // Sim minutes this frame times cells per minute: the dot walks at the map's
  // travel speed (20 cells per sim minute), not 1 cell per minute.
  const budget = WALK_SPEED_CELLS_PER_MIN * replayPace * dt;
  if (budget > 0) {
    for (const v of sample.villagers || []) {
      const cur = replayPositions.get(v.name) || { x: v.x, y: v.y };
      advanceReplayedVillager(v.name, cur, { x: v.x, y: v.y }, !!(v.boat_access || v.boat), budget, replayCursor);
      replayPositions.set(v.name, cur);
    }
  }
  renderTrails(replayCursor);
  for (const [name, pos] of replayPositions) {
    const el = villagerLayer.querySelector(`.villager-cell[data-name="${CSS.escape(name)}"]`);
    if (!el) continue;
    el.classList.add("no-transition");
    placeMarker(el, pos.x, pos.y);
  }
  lastReplaySample = sample;
  if (followName) {
    applyFollow(); // centre on the replayed position, not the live cell
    if (sample.sampleT !== lastPanelT) { lastPanelT = sample.sampleT; renderFollowPanel(); }
  }
}

// ---- replayed movement: route and trail -----------------------------------

const ROUTE_LOOKAHEAD = 10; // cells planned per step
// How long (sim minutes) a stepped cell stays lit: 2 by default, configurable
// up to 10 via localStorage vv-map-trail-minutes.
const TRAIL_MINUTES = (() => {
  try {
    const v = Number(localStorage.getItem("vv-map-trail-minutes"));
    if (Number.isFinite(v) && v > 0) return Math.min(10, Math.max(1, v));
  } catch (err) { /* storage unavailable */ }
  return 2;
})();
const TRAIL_ALPHA = 0.6; // starting opacity of the newest segment
const ROUTE_ALPHA = 0.3; // starting opacity of the next planned cell
const replayRoutes = new Map(); // name -> {target, cells}
const trailPoints = new Map(); // name -> [{t, x, y}]

function walkableAt(x, y, boat) {
  const name = cells.get(key(x, y)) || (config && config.default_terrain) || "sea";
  const info = config && config.terrain && config.terrain[name];
  if (!info) return false;
  if (info.walkable) return true;
  return !!(info.needs_boat && boat);
}

// Bounded BFS over the next ROUTE_LOOKAHEAD cells: the path (after the start)
// to the target when it is inside the window, else toward the closest cell.
// Returns null when the start is boxed in.
function routeNext(fromX, fromY, toX, toY, boat) {
  const sx = Math.round(fromX), sy = Math.round(fromY);
  const tx = Math.round(toX), ty = Math.round(toY);
  if (sx === tx && sy === ty) return null;
  const margin = ROUTE_LOOKAHEAD;
  const x0 = Math.min(sx, tx) - margin, x1 = Math.max(sx, tx) + margin;
  const y0 = Math.min(sy, ty) - margin, y1 = Math.max(sy, ty) + margin;
  const start = key(sx, sy);
  const prev = new Map([[start, null]]);
  const depth = new Map([[start, 0]]);
  const queue = [{ x: sx, y: sy }];
  let best = { x: sx, y: sy }, bestD = Math.hypot(tx - sx, ty - sy);
  for (let qi = 0; qi < queue.length; qi++) {
    const cell = queue[qi];
    const d = Math.hypot(tx - cell.x, ty - cell.y);
    if (d < bestD) { bestD = d; best = cell; }
    if (cell.x === tx && cell.y === ty) { best = cell; break; }
    if (depth.get(key(cell.x, cell.y)) >= ROUTE_LOOKAHEAD) continue;
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const nx = cell.x + dx, ny = cell.y + dy;
      if (nx < x0 || nx > x1 || ny < y0 || ny > y1) continue;
      const k = key(nx, ny);
      if (prev.has(k) || !walkableAt(nx, ny, boat)) continue;
      prev.set(k, cell);
      depth.set(k, depth.get(key(cell.x, cell.y)) + 1);
      queue.push({ x: nx, y: ny });
    }
  }
  if (best.x === sx && best.y === sy) return null;
  const path = [];
  for (let cell = best; cell && !(cell.x === sx && cell.y === sy); cell = prev.get(key(cell.x, cell.y))) path.push(cell);
  return path.reverse();
}

function nearestWalkable(x, y, boat, radius) {
  for (let r = 0; r <= radius; r++) {
    for (let dy = -r; dy <= r; dy++) for (let dx = -r; dx <= r; dx++) {
      if (Math.max(Math.abs(dx), Math.abs(dy)) !== r) continue;
      if (walkableAt(x + dx, y + dy, boat)) return { x: x + dx, y: y + dy };
    }
  }
  return null;
}

function advanceReplayedVillager(name, cur, target, boat, budget, t) {
  let left = budget;
  for (let guard = 0; left > 0 && guard < 80; guard++) {
    const dx = target.x - cur.x, dy = target.y - cur.y;
    const dist = Math.hypot(dx, dy);
    if (dist < 0.01) return;
    const targetKey = key(Math.round(target.x), Math.round(target.y));
    let route = replayRoutes.get(name);
    if (!route || route.target !== targetKey || !route.cells.length) {
      const routeCells = routeNext(cur.x, cur.y, target.x, target.y, boat);
      route = { target: targetKey, cells: routeCells || [] };
      replayRoutes.set(name, route);
      if (!routeCells) {
        // No walkable route in the window: never cut across terrain. Only
        // step back toward land if the dot is stranded off it.
        if (walkableAt(Math.round(cur.x), Math.round(cur.y), boat)) return;
        const land = nearestWalkable(Math.round(cur.x), Math.round(cur.y), boat, 10);
        if (!land) return;
        const lx = land.x - cur.x, ly = land.y - cur.y;
        const ld = Math.hypot(lx, ly) || 1;
        const step = Math.min(left, ld);
        cur.x += (lx / ld) * step;
        cur.y += (ly / ld) * step;
        recordTrail(name, t, cur.x, cur.y);
        return;
      }
    }
    const next = route.cells[0];
    const nx = next.x - cur.x, ny = next.y - cur.y;
    const d = Math.hypot(nx, ny) || 1;
    if (d <= left) { cur.x = next.x; cur.y = next.y; left -= d; route.cells.shift(); recordTrail(name, t, cur.x, cur.y); }
    else { cur.x += (nx / d) * left; cur.y += (ny / d) * left; left = 0; }
  }
}

function recordTrail(name, t, x, y) {
  const points = trailPoints.get(name) || [];
  const cx = Math.round(x), cy = Math.round(y), k = key(cx, cy);
  // First step on a cell wins: re-crossing it never refreshes its fade, so the
  // trail always ages out (the dot can pace over the same cells).
  if (!points.some((p) => p.k === k)) points.push({ k, t, x: cx, y: cy });
  while (points.length && points[0].t < t - TRAIL_MINUTES) points.shift();
  if (points.length) trailPoints.set(name, points);
  else trailPoints.delete(name);
}

function renderTrails(minute) {
  const ctx = sizeCanvas(trailCanvas);
  ctx.clearRect(0, 0, viewport.clientWidth, viewport.clientHeight);
  const size = Math.max(3, Math.min(camera.cellPx, 12));
  for (const [name, points] of trailPoints) {
    const color = VVVillager.colorOf(name, villagers) || "#8a8a8a";
    ctx.fillStyle = color;
    for (const p of points) {
      // Each cell fades from its own age, eased out so recent steps stay strong.
      const age = Math.max(0, minute - p.t);
      const alpha = TRAIL_ALPHA * Math.pow(Math.max(0, 1 - age / TRAIL_MINUTES), 1.5);
      if (alpha <= 0.01) continue;
      ctx.globalAlpha = Math.min(TRAIL_ALPHA, alpha);
      ctx.fillRect(screenX(p.x) - size / 2, screenY(p.y) - size / 2, size, size);
    }
  }
  // The planned route ahead of the dot, per cell, fading with distance.
  for (const [name, route] of replayRoutes) {
    if (!route.cells.length) continue;
    const color = VVVillager.colorOf(name, villagers) || "#8a8a8a";
    ctx.fillStyle = color;
    route.cells.forEach((cell, i) => {
      const alpha = ROUTE_ALPHA * (1 - i / route.cells.length);
      if (alpha <= 0.02) return;
      ctx.globalAlpha = alpha;
      ctx.fillRect(screenX(cell.x) - 2, screenY(cell.y) - 2, 4, 4);
    });
  }
  ctx.globalAlpha = 1;
}

async function fetchCells() {
  const req = prefetchBounds();
  const url = `/api/map/cells?x0=${req.x0}&y0=${req.y0}&x1=${req.x1}&y1=${req.y1}`;
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`map cells ${res.status}`);
    applyMapPayload(await res.json(), req);
    render();
  } catch (err) {
    setStatus(`Could not load map cells: ${err.message}`);
  }
}

// Shared by the viewport fetch and the stream's snapshot event.
function applyMapPayload(data, fallbackBounds) {
  const b = data.bounds || fallbackBounds;
  // Mirror the viewport into IndexedDB: persist only what changed and drop
  // rows the server no longer reports inside the rect.
  const incoming = data.cells || [];
  const seen = new Set(incoming.map((c) => key(c.x, c.y)));
  VVMapCache.putTerrain(incoming
    .filter((c) => cells.get(key(c.x, c.y)) !== c.terrain)
    .map((c) => ({ x: c.x, y: c.y, terrain: c.terrain })));
  VVMapCache.deleteTerrain([...cells.keys()]
    .filter((k) => !seen.has(k))
    .map((k) => k.split(",").map(Number))
    .filter(([x, y]) => inView(x, y, b)));
  const incomingZones = data.zone_cells || [];
  const seenZones = new Set(incomingZones.map((c) => key(c.x, c.y)));
  VVMapCache.putZones(incomingZones
    .filter((c) => savedZoneCells.get(key(c.x, c.y)) !== c.template)
    .map((c) => ({ x: c.x, y: c.y, template: c.template })));
  VVMapCache.deleteZones([...savedZoneCells.keys()]
    .filter((k) => !seenZones.has(k))
    .map((k) => k.split(",").map(Number))
    .filter(([x, y]) => inView(x, y, b)));
  VVMapCache.putAssets(data.assets || []);
  replaceRect(cells, b, new Map(incoming.map((c) => [key(c.x, c.y), c.terrain])));
  replaceRect(savedZoneCells, b, new Map(incomingZones.map((c) => [key(c.x, c.y), c.template])));
  savedBeachZone.clear();
  for (const [k, template] of savedZoneCells) if (template === "beach") savedBeachZone.add(k);
  resources = data.resources || [];
  mapAssets = data.assets || [];
  villagers = data.villagers || [];
  fires = data.fires || [];
  objects = data.objects || [];
  recordSample(data);
}

// ---- map event stream -----------------------------------------------------
// Static map data rarely changes, so the stream pushes only changes; villager
// coordinates arrive as their own named event. No periodic polling.

let mapStream = null;
let lastMapEventId = (() => {
  try { return Number(localStorage.getItem("vv-map-event-id")) || 0; } catch (err) { return 0; }
})();

function rememberMapEvent(id) {
  if (!id) return;
  lastMapEventId = id;
  try { localStorage.setItem("vv-map-event-id", String(id)); } catch (err) { /* private mode */ }
}

function applyCellsEvent(data) {
  for (const c of data.terrain || []) {
    const k = key(c.x, c.y);
    if (cells.get(k) === c.terrain) continue;
    cells.set(k, c.terrain);
    repaintTerrainCell(c.x, c.y);
    repaintZoneCell(c.x, c.y);
  }
  for (const [x, y] of data.terrain_removed || []) {
    if (!cells.delete(key(x, y))) continue;
    repaintTerrainCell(x, y);
  }
  for (const z of data.zones || []) {
    const k = key(z.x, z.y);
    savedZoneCells.set(k, z.template);
    if (z.template === "beach") savedBeachZone.add(k); else savedBeachZone.delete(k);
    repaintZoneCell(z.x, z.y);
  }
  for (const [x, y] of data.zones_removed || []) {
    const k = key(x, y);
    savedZoneCells.delete(k);
    savedBeachZone.delete(k);
    repaintZoneCell(x, y);
  }
  if ((data.assets || []).length || (data.assets_removed || []).length) {
    const removed = new Set(data.assets_removed || []);
    mapAssets = mapAssets.filter((a) => !removed.has(a.id));
    for (const a of data.assets || []) {
      const i = mapAssets.findIndex((b) => b.id === a.id);
      if (i >= 0) mapAssets[i] = a; else mapAssets.push(a);
    }
    renderVillagers();
  }
  VVMapCache.putTerrain(data.terrain || []);
  VVMapCache.deleteTerrain(data.terrain_removed || []);
  VVMapCache.putZones(data.zones || []);
  VVMapCache.deleteZones(data.zones_removed || []);
  VVMapCache.putAssets(data.assets || []);
  VVMapCache.deleteAssets(data.assets_removed || []);
}

function applyVillagersEvent(data) {
  trackClock(data);
  if (lastWorldT === null) return;
  VVReplay.append({
    t: Math.round(lastWorldT * 100) / 100,
    villagers: data.villagers || [],
  });
}

function connectMapStream() {
  if (!("EventSource" in window)) return; // the viewport fetch stays the fallback
  if (mapStream) mapStream.close();
  const b = prefetchBounds();
  const params = new URLSearchParams({ x0: b.x0, y0: b.y0, x1: b.x1, y1: b.y1 });
  if (lastMapEventId) params.set("lastEventId", String(lastMapEventId));
  mapStream = new EventSource(`/api/map/stream?${params}`);
  // EventSource reconnects on its own and resends Last-Event-ID; after a
  // reload the stored id is passed in the query above.
  mapStream.addEventListener("snapshot", (event) => {
    rememberMapEvent(Number(event.lastEventId));
    applyMapPayload(JSON.parse(event.data), prefetchBounds());
    render();
  });
  mapStream.addEventListener("cells", (event) => {
    rememberMapEvent(Number(event.lastEventId));
    applyCellsEvent(JSON.parse(event.data));
  });
  mapStream.addEventListener("villagers", (event) => {
    rememberMapEvent(Number(event.lastEventId));
    applyVillagersEvent(JSON.parse(event.data));
  });
}

function scheduleFetch(immediate) {
  saveCameraSoon();
  const now = Date.now();
  if (immediate && now - lastFetchAt > 250) {
    lastFetchAt = now;
    fetchCells();
    return;
  }
  clearTimeout(fetchTimer);
  fetchTimer = setTimeout(() => { lastFetchAt = Date.now(); fetchCells(); }, 150);
}

function zoomAt(px, py, factor) {
  const before = screenToCell(px, py);
  const cxBefore = camera.cx + (px - viewport.clientWidth / 2) / camera.cellPx;
  const cyBefore = camera.cy - (py - viewport.clientHeight / 2) / camera.cellPx;
  camera.cellPx = Math.max(0.05, Math.min(120, camera.cellPx * factor));
  camera.cx = cxBefore - (px - viewport.clientWidth / 2) / camera.cellPx;
  camera.cy = cyBefore + (py - viewport.clientHeight / 2) / camera.cellPx;
  void before;
  scheduleRender();
  scheduleFetch(false);
}

function zoomCenter(factor) {
  zoomAt(viewport.clientWidth / 2, viewport.clientHeight / 2, factor);
}

// ---- confirm modal -------------------------------------------------------

let confirmResolve = null;
function askConfirm(message) {
  $("confirm-message").textContent = message;
  const modal = $("confirm-modal");
  return new Promise((resolve) => {
    confirmResolve = resolve;
    if (!modal.open) modal.showModal();
  });
}
function settleConfirm(value) {
  const modal = $("confirm-modal");
  if (modal.open) modal.close();
  if (confirmResolve) { confirmResolve(value); confirmResolve = null; }
}
document.querySelectorAll("[data-confirm-ok]").forEach((b) =>
  b.addEventListener("click", () => settleConfirm(true)));
document.querySelectorAll("[data-confirm-cancel]").forEach((b) =>
  b.addEventListener("click", () => settleConfirm(false)));
$("confirm-modal").addEventListener("cancel", () => settleConfirm(false));

// ---- totem popup ---------------------------------------------------------

const totemPopup = $("totem-popup");
totemMarker.addEventListener("click", () => {
  const t = (config && config.totem) || { x: 0, y: 0 };
  $("totem-message").textContent =
    `Cell (${t.x}, ${t.y}): the village square and the origin of the world map. X grows east, Y grows north.`;
  if (!totemPopup.open) {
    totemPopup.showModal();
    $("totem-close").focus();
  }
});
$("totem-close").addEventListener("click", () => totemPopup.close());
totemPopup.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  event.preventDefault();
  totemPopup.close();
});

// ---- toasts --------------------------------------------------------------

async function sendToastDecision(button) {
  if (!button || button.disabled) return;
  const { recipe, decision } = button.dataset;
  if (!(await askConfirm(`${decision} recipe "${recipe}"?`))) return;
  VVToast.markSent(recipe, true);
  const response = await fetch(`/api/control/${decision}:${encodeURIComponent(recipe)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  if (!response.ok) VVToast.markSent(recipe, false);
  else button.closest(".toast")?.remove();
  setStatus(response.ok ? `sent: ${decision} ${recipe}` : `failed: ${decision} ${recipe}`);
}

// Four cycles applied to the shared theme tokens. Night follows the engine
// day (day_start 06:00, day_end 18:00), so the map theme, the shade and the
// day/night pill agree; dawn/dusk are the two hours either side of full day.
function phaseFor(hour) {
  if (hour < 6 || hour >= 18) return "night";
  if (hour < 8) return "dawn";
  if (hour < 17) return "day";
  return "dusk";
}

// Village calendar, mirrors village_time.py: 30-day months, 12 months a year.
const DAYS_PER_MONTH = 30, MONTHS_PER_YEAR = 12;
function villageDate(day) {
  const d = Math.max(1, Number(day) || 1) - 1;
  return `${Math.floor(d / (DAYS_PER_MONTH * MONTHS_PER_YEAR)) + 1} · ${Math.floor(d / DAYS_PER_MONTH) % MONTHS_PER_YEAR + 1} · ${d % DAYS_PER_MONTH + 1}`;
}

// The map page has no stream: poll the world payload so the same toasts show here.
function renderWorldPanel(state, events) {
  if (!state) return;
  const replaying = VVReplay.samples().length > 0;
  if (!replaying) {
    $("world-day").textContent = state.day != null ? villageDate(state.day) : "";
    $("world-clock").textContent = state.clock || "";
    // No live-phase seeding here: applyReplay is the single writer of
    // data-phase (the inline head script in map.html restores the last
    // replay phase before first paint), so live and delayed phases never
    // fight or flip the shade at startup.
  }
  const temp = typeof state.temperature === "number" ? `${Math.round(state.temperature)}°C` : "";
  const conditions = $("world-conditions");
  conditions.innerHTML = "";
  // Once the replay is driving the theme, the pill follows the same phase
  // (live is_night is 2 hours ahead of the replay clock and disagreed with
  // the light theme at night); before that it shows the live value.
  const pillNight = lastAppliedMinute !== null
    ? document.documentElement.dataset.phase === "night"
    : state.is_night;
  const pills = [pillNight ? "night" : "day",
                 state.weather,
                 temp];
  for (const text of pills.filter(Boolean)) {
    const el = document.createElement("span");
    el.className = "pill";
    el.textContent = text;
    conditions.appendChild(el);
  }
  worldEvents = events || [];
  renderWorldEvents();
  // The dead are graves on the map, not villagers: keep them out of the count.
  const names = (state.villagers || []).filter((v) => v && v.alive !== false)
    .map((v) => v.name).filter(Boolean);
  const population = $("world-population");
  population.textContent = names.length ? `${names.length} villager${names.length === 1 ? "" : "s"}` : "";
  population.title = names.join(", ");
}

let worldEvents = []; // newest first, from the world poll

// Event rows read relative to the delayed view: "Ada gathered plants ~30 minutes
// ago", named, with the exact clock in the tooltip.
function renderWorldEvents() {
  const list = $("world-events");
  if (!list) return;
  const nowT = lastReplaySample ? lastReplaySample.t : null;
  list.innerHTML = "";
  for (const event of worldEvents.slice(0, 10)) {
    const text = event.detail || event.action || event.event;
    if (!text) continue;
    const item = document.createElement("li");
    // The action is logged at its end: age it from its start and drop the
    // duration token, since the age replaces it.
    const minutes = Number(event.minutes) || 0;
    const eventT = VVReplay.clockMinutes(event.day, event.clock) - minutes;
    // Only actions with a duration get an age; bare events keep their clock.
    const showAge = nowT != null && event.clock && window.VVTime && minutes > 0;
    if (event.clock) {
      const clock = document.createElement("time");
      clock.className = "world-event-clock";
      clock.textContent = event.clock;
      item.appendChild(clock);
    }
    const body = document.createElement("span");
    body.className = "world-event-text";
    const actor = event.name || event.villager;
    if (actor) {
      const name = document.createElement("strong");
      name.textContent = actor;
      name.style.color = VVVillager.colorOf(actor, villagers);
      body.appendChild(name);
      body.append(" ");
    }
    body.append(showAge ? text.replace(/\s+\d+\s*min\b/, "") : text);
    if (showAge) {
      const ago = document.createElement("span");
      ago.className = "ago";
      ago.textContent = " " + VVTime.relative(nowT - eventT);
      body.appendChild(ago);
    }
    item.appendChild(body);
    item.title = [event.clock, actor, text].filter(Boolean).join(" ");
    list.appendChild(item);
  }
  if (!list.children.length) {
    const empty = document.createElement("li");
    empty.className = "empty";
    empty.textContent = "no events yet";
    list.appendChild(empty);
  }
}

async function pollToasts() {
  try {
    // no-store: a heuristically cached /api/world response would keep the
    // toasts frozen until a page refresh.
    const res = await fetch("/api/world", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    const state = data.state || {};
    trackClock(state);
    recordSampleFromState();
    renderWorldPanel(state, data.events);
    VVToast.syncPending(state.pending, { onDecide: sendToastDecision });
    VVToast.syncSick(data.events, data.event_day || state.day);
  } catch (err) {
    // Keep the map usable if the world poll fails.
  }
}

// ---- toolbar -------------------------------------------------------------

// <details> content sits in an internal slot, so a grid on the details itself does
// not lay out the buttons; they live in a .tool-grid wrapper instead.
function toolGrid(palette) { return palette.querySelector(".tool-grid") || palette; }

function buildPalette() {
  const palette = $("palette");
  palette.querySelectorAll("button").forEach((b) => b.remove());
  for (const [name, info] of Object.entries(config.terrain)) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = name.replaceAll("_", " ");
    btn.dataset.terrain = name;
    btn.style.backgroundColor = info.color;
    btn.setAttribute("aria-pressed", String(name === selectedTerrain));
    btn.addEventListener("click", () => {
      paintMode = "terrain";
      selectedTerrain = name;
      setStatus("");
      palette.querySelectorAll("button").forEach((b) =>
        b.setAttribute("aria-pressed", String(b.dataset.terrain === name)));
      $("zone-palette").querySelectorAll("button").forEach((b) =>
        b.setAttribute("aria-pressed", "false"));
      $("asset-palette").querySelectorAll("button").forEach((b) =>
        b.setAttribute("aria-pressed", "false"));
      updateWaterTypeControl();
    });
    toolGrid(palette).appendChild(btn);
  }
}

function paletteButton(palette, value, label, color, onPick) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.dataset.value = value || "";
  if (color) {
    const swatch = document.createElement("span");
    swatch.className = "zone-swatch";
    swatch.style.backgroundColor = color;
    swatch.setAttribute("aria-hidden", "true");
    btn.appendChild(swatch);
  }
  btn.appendChild(document.createTextNode(label));
  btn.setAttribute("aria-pressed", "false");
  btn.addEventListener("click", () => {
    setStatus("");
    onPick(value);
    palette.querySelectorAll("button").forEach((b) =>
      b.setAttribute("aria-pressed", String((b.dataset.value || null) === value)));
  });
  toolGrid(palette).appendChild(btn);
  return btn;
}

function clearOtherPalettes(except) {
  for (const id of ["palette", "zone-palette", "asset-palette"]) {
    if (id !== except) $(id).querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", "false"));
  }
  updateRotateButton();
  updateWaterTypeControl();
}

// Filled palette buttons need a text colour that stays readable on the fill.
function inkOn(hex) {
  if (!hex || !/^#[0-9a-f]{6}$/i.test(hex)) return "";
  const [r, g, b] = [1, 3, 5].map((i) => {
    let v = parseInt(hex.slice(i, i + 2), 16) / 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.3 ? "" : "#fff";
}

// The water type choice only applies to the Water zone tool.
function updateWaterTypeControl() {
  $("water-type").hidden = !(paintMode === "zone" && selectedZone === "water");
}

function buildZonePalette() {
  const palette = $("zone-palette");
  palette.querySelectorAll("button").forEach((b) => b.remove());
  for (const [name, tpl] of Object.entries((config && config.zone_templates) || {})) {
    const btn = paletteButton(palette, name, tpl.label || name, tpl.color, (value) => {
      paintMode = "zone";
      selectedZone = value;
      clearOtherPalettes("zone-palette");
      updateWaterTypeControl();
    });
    // Match the terrain palette: a colour-filled button, not a swatch + label.
    if (tpl.color) {
      btn.style.backgroundColor = tpl.color;
      const color = inkOn(tpl.color);
      if (color) btn.style.color = color;
      btn.querySelector(".zone-swatch")?.remove();
    }
  }
  paletteButton(palette, null, "Erase zone", null, (value) => {
    paintMode = "zone";
    selectedZone = value;
    clearOtherPalettes("zone-palette");
  });
}

function selectedAssetInfo() {
  return (config && config.assets && config.assets[selectedAssetTool]) || null;
}

function updateRotateButton() {
  const btn = $("asset-palette").querySelector(".asset-rotate");
  if (!btn) return;
  const info = selectedAssetInfo();
  const rotatable = !!(info && info.rotatable && paintMode === "asset");
  btn.hidden = !rotatable;
  btn.textContent = "Rotate";
  btn.setAttribute("aria-label",
    `Rotate asset (currently ${assetRot === "h" ? "horizontal" : "vertical"})`);
}

function rotateAsset() {
  const info = selectedAssetInfo();
  if (!info || !info.rotatable) return;
  assetRot = assetRot === "h" ? "" : "h";
  updateRotateButton();
  renderHover();
}

function isTypingTarget(el) {
  if (!el) return false;
  const tag = (el.tagName || "").toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || el.isContentEditable;
}

function buildAssetPalette() {
  const palette = $("asset-palette");
  palette.querySelectorAll("button").forEach((b) => b.remove());
  for (const [kind, info] of Object.entries((config && config.assets) || {})) {
    const size = `${info.w || 1}x${info.h || 1}`;
    paletteButton(palette, kind, `${info.label || kind} ${size}`, info.color, (value) => {
      paintMode = "asset";
      selectedAssetTool = value;
      clearOtherPalettes("asset-palette");
      updateWaterTypeControl();
    });
  }
  paletteButton(palette, "erase", "Erase asset", null, (value) => {
    paintMode = "asset";
    selectedAssetTool = value;
    clearOtherPalettes("asset-palette");
  });
  paletteButton(palette, "move", "Move asset", null, (value) => {
    paintMode = "asset";
    selectedAssetTool = value;
    movingAsset = null;
    clearOtherPalettes("asset-palette");
  });
  const rotate = document.createElement("button");
  rotate.type = "button";
  rotate.className = "asset-rotate";
  rotate.textContent = "Rotate";
  rotate.hidden = true;
  rotate.addEventListener("click", rotateAsset);
  toolGrid(palette).appendChild(rotate);
  updateRotateButton();
}

function setMode(next) {
  mode = next;
  const editing = mode === "edit";
  if (editing && measureMode) setMeasure(false);
  const toggle = $("mode-toggle");
  toggle.textContent = editing ? "Edit" : "Preview";
  toggle.setAttribute("aria-pressed", String(editing));
  // Palettes stay visible in Preview; only their options are disabled, so the
  // section summaries still collapse and expand.
  for (const id of ["palette", "zone-palette", "asset-palette", "water-type"]) {
    const group = $(id);
    if (id !== "water-type") group.hidden = false;
    group.querySelectorAll("button").forEach((b) => { b.disabled = !editing; });
  }
  $("brush-size").hidden = !editing;
  viewport.classList.toggle("editing", editing);
  if (!editing) hoverCell = null;
  updateRotateButton();
  renderTerrain(); // preview hides the drafts, edit redraws them
  renderZones();
  renderVillagers();
  renderHover();
  draftStatus();
}
document.querySelectorAll("[data-brush]").forEach((btn) => {
  btn.addEventListener("click", () => {
    brushSize = Number(btn.dataset.brush) || 1;
    document.querySelectorAll("[data-brush]").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
    renderHover();
  });
});
document.querySelectorAll("[data-water]").forEach((btn) => {
  btn.addEventListener("click", () => {
    waterType = btn.dataset.water;
    document.querySelectorAll("[data-water]").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
  });
});
$("mode-toggle").addEventListener("click", () => setMode(mode === "edit" ? "preview" : "edit"));
$("zones-toggle").setAttribute("aria-pressed", String(showZones));
$("zones-toggle").addEventListener("click", (event) => {
  showZones = !showZones;
  try { localStorage.setItem("vv-map-show-zones", String(showZones)); } catch { /* storage unavailable */ }
  event.currentTarget.setAttribute("aria-pressed", String(showZones));
  renderZones();
});
$("coords-toggle").setAttribute("aria-pressed", String(showCoords));
$("coords-toggle").addEventListener("click", (event) => {
  showCoords = !showCoords;
  try { localStorage.setItem("vv-map-show-coords", String(showCoords)); } catch { /* storage unavailable */ }
  event.currentTarget.setAttribute("aria-pressed", String(showCoords));
  renderVillagers();
});
$("zoom-in").addEventListener("click", () => zoomCenter(1.25));
$("zoom-out").addEventListener("click", () => zoomCenter(0.8));
$("reset-view").addEventListener("click", () => { fitSeed(); render(); scheduleFetch(true); });
$("follow-toggle").addEventListener("click", () => {
  if (followName) setFollow(null);
  else if (villagers.length) setFollow(villagers[0].name);
  else setStatus("No villager to follow yet.");
});
$("follow-close").addEventListener("click", () => setFollow(null));
$("follow-next").addEventListener("click", followNext);
$("measure-toggle").addEventListener("click", () => setMeasure(!measureMode));
$("measure-close").addEventListener("click", () => setMeasure(false));
$("measure-clear").addEventListener("click", () => {
  measureA = null;
  measureB = null;
  renderMeasure();
  renderMeasurePanel();
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !measureMode || isTypingTarget(event.target)) return;
  if (document.querySelector("dialog[open]")) return;
  setMeasure(false);
});
$("world-events-toggle").addEventListener("click", () => {
  const toggle = $("world-events-toggle");
  const expanded = toggle.getAttribute("aria-expanded") === "true";
  toggle.setAttribute("aria-expanded", String(!expanded));
  $("world-events").hidden = expanded;
});
villagerLayer.addEventListener("keydown", (event) => {
  if (mode !== "preview") return;
  if (event.key !== "Enter" && event.key !== " ") return;
  const el = event.target.closest(".villager-cell"); if (!el) return;
  event.preventDefault();
  setFollow(el.dataset.name === followName ? null : el.dataset.name);
});

$("save-draft").addEventListener("click", async () => {
  const total = draft.size + draftZones.size + draftAssets.length + draftAssetErases.size;
  if (!total) { setStatus("No unsaved changes to save."); return; }
  const terrainList = [...draft.entries()].map(([k, terrain]) => {
    const [x, y] = k.split(",").map(Number);
    return { x, y, terrain };
  });
  const zoneList = [...draftZones.entries()].map(([k, entry]) => {
    const [x, y] = k.split(",").map(Number);
    return { x, y, template: entry.template, erase: entry.erase, water_type: entry.waterType };
  });
  const message = `Save ${terrainList.length} terrain cell${terrainList.length === 1 ? "" : "s"}, ${zoneList.length} zone cell${zoneList.length === 1 ? "" : "s"}, ${draftAssets.length} asset${draftAssets.length === 1 ? "" : "s"} and ${draftAssetErases.size} asset erase${draftAssetErases.size === 1 ? "" : "s"} to the world map?`;
  if (!(await askConfirm(message))) return;
  try {
    const res = await fetch("/api/map/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ terrain: terrainList, zones: zoneList, assets: draftAssets, asset_erases: [...draftAssetErases] }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `save failed (${res.status})`);
    // Saved edits can land outside the next fetched rect: drop cached cells.
    cells.clear();
    savedZoneCells.clear();
    savedBeachZone.clear();
    for (const c of data.cells || []) cells.set(key(c.x, c.y), c.terrain);
    for (const z of zoneList) {
      const k = key(z.x, z.y);
      savedZoneCells.delete(k);
      savedBeachZone.delete(k);
    }
    for (const c of data.zone_cells || []) {
      const k = key(c.x, c.y);
      savedZoneCells.set(k, c.template);
      if (c.template === "beach") savedBeachZone.add(k); else savedBeachZone.delete(k);
    }
    mapAssets = data.assets || [];
    // Keep the IndexedDB mirror in step with the saved edits.
    const erasedAssets = [...draftAssetErases];
    VVMapCache.putTerrain(data.cells || []);
    VVMapCache.deleteZones(zoneList.map((z) => [z.x, z.y]));
    VVMapCache.putZones(data.zone_cells || []);
    VVMapCache.putAssets(data.assets || []);
    VVMapCache.deleteAssets(erasedAssets);
    draft.clear();
    draftZones.clear();
    draftAssets = [];
    draftAssetErases.clear();
    movingAsset = null;
    movingObject = null;
    setStatus("Saved.");
    render();
    await fetchCells();
    draftStatus();
  } catch (err) {
    setStatus(`Save failed: ${err.message}`, true);
  }
});

$("discard-draft").addEventListener("click", async () => {
  const total = draft.size + draftZones.size + draftAssets.length + draftAssetErases.size;
  if (!total) { setStatus("No unsaved changes to discard."); return; }
  if (!(await askConfirm(`Discard ${total} unsaved edited cell${total === 1 ? "" : "s"}?`))) return;
  draft.clear();
  draftZones.clear();
  draftAssets = [];
  draftAssetErases.clear();
  movingAsset = null;
  movingObject = null;
  setStatus("Discarded.");
  render();
});

// ---- pointer: pan, paint, pinch -------------------------------------------

const pointers = new Map();
let dragStart = null;
let pinchStart = null;

function paintZoneAt(x, y) {
  const k = key(x, y);
  if (x === 0 && y === 0) return false; // totem: silently ignored for zones
  if (selectedZone !== null) {
    if (!LAND_FAMILY.has(effectiveTerrainAt(x, y))) return false; // land-family only, silently
    const cur = draftZones.get(k);
    const changed = !cur || cur.erase || cur.template !== selectedZone
      || (selectedZone === "water" && cur.waterType !== waterType);
    if (changed) {
      draftZones.set(k, { template: selectedZone, erase: false, waterType });
      repaintZoneCell(x, y);
      return true;
    }
    return false;
  }
  // Erase zone tool: always allowed where a zone is saved or drafted.
  const draftEntry = draftZones.get(k);
  const saved = savedZoneCells.get(k);
  const template = (draftEntry && !draftEntry.erase ? draftEntry.template : null) || saved || null;
  if (!template) return false;
  if (draftEntry && !draftEntry.erase && !saved) {
    draftZones.delete(k); // never saved: dropping the draft paint is enough
  } else {
    draftZones.set(k, { template, erase: true });
  }
  repaintZoneCell(x, y);
  return true;
}

function assetPlacementValid(candidate) {
  const cells = assetCells(candidate);
  if (cells.includes(key(0, 0))) return false;
  const { w, h } = assetSize(candidate);
  if (SHELTER_KINDS.has(candidate.kind)) {
    // Walkable ground only, from the saved terrain (no draft, like the boat):
    // the server validates assets before this save's terrain is applied.
    for (let dx = 0; dx < w; dx++) for (let dy = 0; dy < h; dy++) {
      if (!SHELTER_TERRAINS.has(savedTerrainAt(candidate.x + dx, candidate.y + dy))) {
        setStatus("Shelter can only be placed on walkable cells (land, sand, beach, dirt or fresh water).");
        return false;
      }
    }
  }
  if (candidate.kind === "boat") {
    // Boats float, dock or sit on a drawn Beach zone. Only saved beach zones
    // count: the server validates assets before zones, so a beach zone drafted
    // in this same save does not help. Save the beach zone first, then the boat.
    for (let dx = 0; dx < w; dx++) for (let dy = 0; dy < h; dy++) {
      const k = key(candidate.x + dx, candidate.y + dy);
      if (!savedBeachZone.has(k) && !BOAT_TERRAINS.has(savedTerrainAt(candidate.x + dx, candidate.y + dy))) {
        setStatus("Boat must be on beach, beach zones or water.");
        return false;
      }
    }
  }
  const blocked = new Set();
  for (const a of mapAssets) if (!draftAssetErases.has(a.id)) assetCells(a).forEach((c) => blocked.add(c));
  for (const a of draftAssets) assetCells(a).forEach((c) => blocked.add(c));
  for (const o of objects) {
    const { w: ow, h: oh } = objectSize(o);
    for (let dx = 0; dx < ow; dx++) for (let dy = 0; dy < oh; dy++) blocked.add(key(o.x + dx, o.y + dy));
  }
  return !cells.some((c) => blocked.has(c));
}

function paintAssetAt(x, y) {
  const k = key(x, y);
  if (selectedAssetTool !== "move") movingObject = null;
  if (selectedAssetTool === "move") {
    if (movingObject) {
      if (movingObject.x === x && movingObject.y === y) {
        movingObject = null;
        setStatus("");
        renderVillagers();
        return;
      }
      const target = movingObject;
      const cmd = `move_cell:${target.kind}:${target.x}:${target.y}:${x}:${y}`;
      askConfirm(`Move ${objectLabel(target)} to ${x}, ${y}?`).then((ok) => {
        if (!ok) return;
        fetch(`/api/control/${encodeURIComponent(cmd)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        }).then((res) => {
          movingObject = null;
          setStatus(res.ok ? `Move sent: ${objectLabel(target)}` : "Move failed to send.", !res.ok);
          renderVillagers();
        }).catch((err) => {
          movingObject = null;
          setStatus(`Move failed: ${err.message}`, true);
          renderVillagers();
        });
      });
      return;
    }
    if (!movingAsset) {
      // Only palette assets move: a grave is erased, never picked up.
      const saved = mapAssets.find((a) => config?.assets?.[a.kind]
        && !draftAssetErases.has(a.id) && assetCells(a).includes(k));
      if (saved) {
        movingAsset = saved;
        setStatus(`Moving ${objectLabel(saved)}: click a cell to place it, or click it again to cancel.`);
        renderVillagers();
        return;
      }
      const built = objects.find((o) => (o.kind === "shelter" || o.kind === "farm")
        && (o.owners || []).length
        && x >= o.x && x <= o.x + objectSize(o).w - 1 && y >= o.y && y <= o.y + objectSize(o).h - 1);
      if (!built) return;
      movingObject = built;
      setStatus(`Moving ${objectLabel(built)}: click a destination cell, or click it again to cancel.`);
      renderVillagers();
      return;
    }
    if (assetCells(movingAsset).includes(k)) {
      movingAsset = null;
      setStatus("");
      renderVillagers();
      return;
    }
    const candidate = { kind: movingAsset.kind, x, y };
    if (((config && config.assets && config.assets[movingAsset.kind]) || {}).rotatable) {
      candidate.rot = movingAsset.rot || "";
    }
    draftAssetErases.add(movingAsset.id);
    if (!assetPlacementValid(candidate)) {
      draftAssetErases.delete(movingAsset.id);
      return;
    }
    draftAssets.push(candidate);
    movingAsset = null;
    setStatus("");
    draftStatus();
    renderVillagers();
    return;
  }
  if (selectedAssetTool === "erase") {
    const draftIdx = draftAssets.findIndex((a) => assetCells(a).includes(k));
    if (draftIdx >= 0) { draftAssets.splice(draftIdx, 1); draftStatus(); renderVillagers(); return; }
    const saved = mapAssets.find((a) => assetCells(a).includes(k));
    if (!saved) return;
    if (draftAssetErases.has(saved.id)) draftAssetErases.delete(saved.id);
    else draftAssetErases.add(saved.id);
    draftStatus();
    renderVillagers();
    return;
  }
  if (!selectedAssetTool) return;
  const info = config && config.assets && config.assets[selectedAssetTool];
  if (!info) return;
  const candidate = { kind: selectedAssetTool, x, y };
  if (info.rotatable) candidate.rot = assetRot;
  if (!assetPlacementValid(candidate)) return;
  draftAssets.push(candidate);
  draftStatus();
  renderVillagers();
}

function paintAt(clientX, clientY) {
  const rect = viewport.getBoundingClientRect();
  const { x, y } = screenToCell(clientX - rect.left, clientY - rect.top);
  if (paintMode === "zone") {
    let zoneChanged = false;
    for (const c of brushCells(x, y)) zoneChanged = paintZoneAt(c.x, c.y) || zoneChanged;
    if (zoneChanged) draftStatus();
    return;
  }
  if (paintMode === "asset") { paintAssetAt(x, y); return; }
  let changed = false;
  for (const c of brushCells(x, y)) {
    if (c.x === 0 && c.y === 0) continue; // totem cell skipped per cell
    const allowedPrior = PAINT_ALLOWED_PRIOR[selectedTerrain];
    if (allowedPrior && !allowedPrior.has(effectiveTerrainAt(c.x, c.y))) continue; // blocked prior terrain, silently
    const k = key(c.x, c.y);
    if (draft.get(k) !== selectedTerrain) {
      draft.set(k, selectedTerrain);
      repaintTerrainCell(c.x, c.y);
      repaintZoneCell(c.x, c.y); // a zone draft hides over sea, so it follows terrain
      changed = true;
    }
  }
  if (changed) draftStatus();
}

function updateHover(clientX, clientY) {
  const rect = viewport.getBoundingClientRect();
  const cell = screenToCell(clientX - rect.left, clientY - rect.top);
  if (mode === "edit") {
    hoverCell = cell;
    renderHover();
    pinnedObject = null;
    hideObjectLabel(true);
    viewport.classList.remove("over-item");
    return;
  }
  hoverCell = null;
  renderHover();
  const obj = objectAtCell(cell.x, cell.y);
  viewport.classList.toggle("over-item", Boolean(obj) && !measureMode);
  if (pinnedObject) return;
  if (obj) showObjectLabel(obj, clientX - rect.left, clientY - rect.top);
  else hideObjectLabel();
}

viewport.addEventListener("pointerdown", (event) => {
  // Panel buttons live inside the viewport: capturing the pointer here would retarget
  // pointerup/click to the viewport, so Next/Close clicks would never fire.
  if (event.target.closest(".follow-panel, .world-info, .map-hint-wrap, .map-brush-actions, .map-draft-actions, .object-label, .totem-marker, .measure-panel")) return;
  try { viewport.setPointerCapture(event.pointerId); } catch { /* synthetic events may lack an active pointer */ }
  pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
  if (pointers.size === 2) {
    const [a, b] = [...pointers.values()];
    pinchStart = { dist: Math.hypot(a.x - b.x, a.y - b.y), cellPx: camera.cellPx };
    dragStart = null;
    return;
  }
  dragStart = { x: event.clientX, y: event.clientY, cx: camera.cx, cy: camera.cy, moved: false };
  if (mode === "edit") paintAt(event.clientX, event.clientY);
});

viewport.addEventListener("pointermove", (event) => {
  updateHover(event.clientX, event.clientY);
  if (!pointers.has(event.pointerId)) return;
  pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
  if (pinchStart && pointers.size === 2) {
    const [a, b] = [...pointers.values()];
    const dist = Math.hypot(a.x - b.x, a.y - b.y);
    const rect = viewport.getBoundingClientRect();
    camera.cellPx = Math.max(0.05, Math.min(120, pinchStart.cellPx * (dist / pinchStart.dist)));
    void rect;
    scheduleRender();
    scheduleFetch(false);
    return;
  }
  if (!dragStart) return;
  const dx = event.clientX - dragStart.x;
  const dy = event.clientY - dragStart.y;
  if (!dragStart.moved && Math.hypot(dx, dy) < 4) return;
  dragStart.moved = true;
  if (mode !== "edit" && followName) setFollow(null);
  if (mode === "edit") {
    paintAt(event.clientX, event.clientY);
  } else {
    camera.cx = dragStart.cx - dx / camera.cellPx;
    camera.cy = dragStart.cy + dy / camera.cellPx;
    scheduleRender();
    scheduleFetch(true);
  }
});

function endPointer(event) {
  // Preview click (no drag): pointer capture retargets `click` to the viewport,
  // so hit-test the villager cell here instead. Clicking the followed villager stops following.
  if (mode === "preview" && pointers.size === 1 && dragStart && !dragStart.moved) {
    const rect = viewport.getBoundingClientRect();
    const px = event.clientX - rect.left, py = event.clientY - rect.top;
    const cell = screenToCell(px, py);
    if (measureMode) {
      // A third click starts a fresh A-B pair.
      if (!measureA || measureB) { measureA = cell; measureB = null; }
      else measureB = cell;
      renderMeasure();
      renderMeasurePanel();
    } else {
      const obj = objectAtCell(cell.x, cell.y);
      if (obj) {
        pinObject(obj, px, py);
      } else {
        pinnedObject = null;
        hideObjectLabel(true);
        const el = document.elementFromPoint(event.clientX, event.clientY)?.closest(".villager-cell");
        if (el) setFollow(el.dataset.name === followName ? null : el.dataset.name);
      }
    }
  }
  pointers.delete(event.pointerId);
  if (pointers.size < 2) pinchStart = null;
  if (pointers.size === 0) {
    if (mode === "preview" && dragStart && dragStart.moved) scheduleFetch(false);
    // One full redraw at the end of a paint stroke: clears any residue the
    // per-cell repaints left behind, at a cost paid once per stroke.
    if (mode === "edit" && dragStart && dragStart.moved) scheduleRender();
    dragStart = null;
  }
}
viewport.addEventListener("pointerup", endPointer);
viewport.addEventListener("pointercancel", endPointer);
viewport.addEventListener("pointerleave", () => { hoverCell = null; renderHover(); hideObjectLabel(); viewport.classList.remove("over-item"); });

viewport.addEventListener("wheel", (event) => {
  if (event.target.closest(".map-brush-actions, .map-draft-actions, .map-hint-wrap, .follow-panel, .world-info, .measure-panel")) return;
  event.preventDefault();
  const rect = viewport.getBoundingClientRect();
  zoomAt(event.clientX - rect.left, event.clientY - rect.top,
    Math.exp(-event.deltaY * 0.0015));
}, { passive: false });

viewport.addEventListener("keydown", (event) => {
  if ((event.key === "r" || event.key === "R") && !isTypingTarget(event.target)) {
    const pinned = pinnedObject && objectByKey(pinnedObject);
    if (pinned && pinned.kind === "shelter") {
      rotateObject(pinned);
      renderVillagers();
      showObjectLabel(pinned, labelPos.x, labelPos.y);
      event.preventDefault();
      return;
    }
    const info = selectedAssetInfo();
    if (info && info.rotatable && paintMode === "asset") {
      rotateAsset();
      event.preventDefault();
    }
    return;
  }
  const step = Math.max(1, Math.round(20 / camera.cellPx));
  if (event.key === "ArrowLeft") camera.cx -= step;
  else if (event.key === "ArrowRight") camera.cx += step;
  else if (event.key === "ArrowUp") camera.cy += step;
  else if (event.key === "ArrowDown") camera.cy -= step;
  else if (event.key === "+" || event.key === "=") zoomCenter(1.25);
  else if (event.key === "-" || event.key === "_") zoomCenter(0.8);
  else return;
  event.preventDefault();
  if (event.key.startsWith("Arrow") && followName) followName = null, $("follow-toggle").setAttribute("aria-pressed", "false");
  scheduleRender();
  scheduleFetch(false);
});

let resizeTimer = null;
new ResizeObserver(() => {
  scheduleRender();
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => scheduleFetch(false), 150);
}).observe(viewport);

// ---- boot ------------------------------------------------------------------

(async () => {
  fitSeed();
  // Paint from the IndexedDB mirror first: config, the last view and its cells,
  // so a reload shows the map before the server answers.
  const cachedConfig = await VVMapCache.getMeta("config");
  const cachedCamera = await VVMapCache.getMeta("camera");
  if (cachedCamera && Number.isFinite(cachedCamera.cellPx)) {
    camera.cx = cachedCamera.cx;
    camera.cy = cachedCamera.cy;
    camera.cellPx = cachedCamera.cellPx;
  }
  if (cachedConfig) {
    config = cachedConfig;
    if (config.terrain && !config.terrain[selectedTerrain]) selectedTerrain = Object.keys(config.terrain)[0];
    buildPalette();
    buildZonePalette();
    buildAssetPalette();
  }
  const cachedBounds = prefetchBounds();
  const cached = await VVMapCache.loadWindow(cachedBounds.x0, cachedBounds.y0, cachedBounds.x1, cachedBounds.y1);
  for (const row of cached.terrain) cells.set(key(row.x, row.y), row.terrain);
  for (const row of cached.zones) {
    const k = key(row.x, row.y);
    savedZoneCells.set(k, row.template);
    if (row.template === "beach") savedBeachZone.add(k);
  }
  if (cached.assets.length) mapAssets = cached.assets;
  if (cached.terrain.length || cached.zones.length || cached.assets.length) {
    setMode("preview");
    render();
  }
  try {
    const res = await fetch("/api/map/config");
    if (!res.ok) throw new Error(`map config ${res.status}`);
    config = await res.json();
    VVMapCache.setMeta("config", config);
    if (config.terrain && !config.terrain[selectedTerrain]) {
      selectedTerrain = Object.keys(config.terrain)[0];
    }
    buildPalette();
    buildZonePalette();
    buildAssetPalette();
  } catch (err) {
    setStatus(`Could not load map config: ${err.message}`);
    config = config || { terrain: {}, zone_templates: {}, assets: {}, totem: { x: 0, y: 0 } };
    buildZonePalette();
    buildAssetPalette();
  }
  setMode("preview");
  render();
  await fetchCells();
  // Static map data arrives by event stream; villagers as their own event.
  connectMapStream();
  pollToasts();
  setInterval(pollToasts, 5000);
  requestAnimationFrame(replayFrame);
  if (window.VVToast && VVToast.setClockSource) VVToast.setClockSource(() => replayCursor ?? 0);
  // Background tabs throttle timers: catch up as soon as the map is visible again.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    scheduleFetch(false);
    pollToasts();
  });
})();
