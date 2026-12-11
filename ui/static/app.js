const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));
const level = (xp) => Math.min(100, Math.floor(Math.sqrt(Math.max(xp, 0) / 10)));
const width = (value) => `${Math.max(0, Math.min(100, Number(value) || 0))}%`;
const sentRecipes = new Set();
const toasted = new Set();

function bars(v) {
  return [["health", v.health], ["energy", v.energy], ["hunger", v.hunger], ["thirst", v.thirst]]
    .map(([name, value]) => `
      <div class="stat">
        <span class="stat-name">${name}</span>
        <div class="bar"><span style="width:${width(value)}"></span></div>
        <span class="stat-value">${Math.round(value)}</span>
      </div>`).join("");
}

function latestAction(events) {
  for (const event of events || []) {
    if (event.action) return event;
    if (event.event === "command" && event.command === "reset") return null;
  }
  return null;
}

function renderVillager(v, latest, conditions) {
  if (!v) return `<p class="empty">no villager</p>`;
  const place = (latest && latest.place) || v.place;
  const skills = Object.entries(v.skills || {}).filter(([, xp]) => level(xp) > 0)
    .map(([name, xp]) =>
      `<li><span>${esc(name)}</span><span>lvl ${level(xp)}</span></li>`).join("")
    || `<li class="empty">no skills yet</li>`;
  const inventory = Object.entries(v.inventory || {}).filter(([, n]) => n > 0)
    .map(([name, n]) => `<span class="chip">${esc(name)} ${esc(n)}</span>`).join("")
    || `<span class="chip">empty</span>`;
  // Latest achievement carries its description; the list shows the earlier ones.
  const history = v.achievements || [];
  const latestAchievement = v.achievement || history[history.length - 1] || "";
  const earlierAchievements = history.filter((a) => a !== latestAchievement).reverse();
  return `
    <div class="villager-head">
      <strong>${esc(v.name)}</strong>
      <span>${esc(v.gender)}, ${((v.age_days || 0) / 365).toFixed(1)} y</span>
      <span class="chip">${esc(v.zone)}${place ? ` · ${esc(place)}` : ""}</span>
      ${v.boat ? `<span class="chip">boat</span>` : ""}
      ${v.axe ? `<span class="chip">axe</span>` : ""}
      <span class="chip">${v.shelter ? `shelter: ${esc(v.shelter)} · ${place === "shelter" ? "inside" : "outside"}` : "no shelter"}</span>
      ${(conditions || []).map((c) => `<span class="chip condition">${esc(c)}</span>`).join("")}
    </div>
    ${latest ? `<p class="latest"><span class="when">d${esc(latest.day)} ${esc(latest.clock)}</span> ${esc(latest.detail || latest.action)}</p>` : ""}
    ${bars(v)}
    <h3>Skills</h3>
    <ul class="skills">${skills}</ul>
    <h3>Inventory</h3>
    <div class="chips">${inventory}</div>
    <h3>Highlights</h3>
    <div class="chips">${(v.highlights || []).length ? (v.highlights || []).map((h) => `<span class="chip">${esc(h)}</span>`).join("") : `<span class="empty">no highlights yet</span>`}</div>
    <h3>Achievements</h3>
    ${latestAchievement ? `<p class="achievement">${esc(latestAchievement)}</p>` : `<p class="empty">no achievements yet</p>`}
    ${earlierAchievements.length ? `<div class="chips">${earlierAchievements.map((a) => `<span class="chip">${esc(a)}</span>`).join("")}</div>` : ""}`;
}

function renderResources(resources) {
  if (!resources) return "";
  return Object.entries(resources).map(([key, res]) => {
    const pct = res.cap ? Math.min(100, (res.amount / res.cap) * 100) : 0;
    return `<li><span>${esc(key)}</span>
      <div class="bar"><span style="width:${pct}%"></span></div>
      <span class="stat-value">${Math.round(res.amount)}</span></li>`;
  }).join("");
}

function recipeDetail(recipe) {
  if (recipe.kind === "material") return `found in the ${esc(recipe.zone)}`;
  const ingredients = Object.entries(recipe.ingredients || {})
    .map(([name, count]) => `${esc(name)} ${esc(count)}`).join(" + ");
  const result = recipe.equipment
    ? esc(recipe.equipment)
    : Object.entries(recipe.output || {}).map(([name, count]) => `${esc(name)} ${esc(count)}`).join(", ");
  return `${ingredients} &rarr; ${result}`;
}

function recipeLine(id, recipe, pending) {
  const detail = recipeDetail(recipe);
  const isSent = pending && sentRecipes.has(id);
  const actions = pending ? `<span class="recipe-actions">
      <button data-recipe="${esc(id)}" data-decision="approve" ${isSent ? "disabled" : ""}>${isSent ? "Sent" : "Approve"}</button>
      <button data-recipe="${esc(id)}" data-decision="reject" class="danger" ${isSent ? "disabled" : ""}>Reject</button>
    </span>` : "";
  return `<li class="${pending ? "pending" : ""}">
      <span class="recipe-name">${esc(recipe.name)} <span class="chip">${esc(recipe.kind)}</span></span>
      <span class="recipe-need">${detail}</span>${actions}</li>`;
}

function renderRecipes(recipes, pending, materials) {
  const proposals = Object.entries(pending || {})
    .map(([id, recipe]) => recipeLine(id, recipe, true)).join("");
  const approved = Object.entries(recipes || {})
    .map(([id, recipe]) => recipeLine(id, recipe, false)).join("");
  const materialList = Object.entries(materials || {}).flatMap(([zone, entries]) =>
    (entries || []).map(([, item]) => `<li>
      <span class="recipe-name">${esc(item)} <span class="chip">material</span></span>
      <span class="recipe-need">${esc(zone)}</span></li>`)).join("");
  return `${proposals ? `<li class="section">proposed by the villager</li>${proposals}` : ""}
    ${approved || `<li class="empty">no recipes yet</li>`}
    ${materialList ? `<li class="section">sculpted materials</li>${materialList}` : ""}`;
}

function renderToasts(pending) {
  const container = $("toasts");
  if (!container) return;
  for (const [id, recipe] of Object.entries(pending || {})) {
    if (toasted.has(id)) continue;
    toasted.add(id);
    const toast = document.createElement("div");
    toast.className = "toast";
    toast.dataset.toast = id;
    toast.innerHTML = `
      <div class="toast-text">
        <div class="toast-title">${esc(recipe.name)} <span class="chip">${esc(recipe.kind)}</span></div>
        <div class="toast-detail">${recipeDetail(recipe)}</div>
      </div>
      <div class="toast-actions">
        <button data-recipe="${esc(id)}" data-decision="approve">Approve</button>
        <button data-recipe="${esc(id)}" data-decision="reject" class="danger">Reject</button>
        <button class="toast-close" data-toast-close="${esc(id)}" aria-label="Dismiss notification">Dismiss</button>
      </div>`;
    container.appendChild(toast);
  }
}

function renderTemperature(state) {
  const el = $("temperature");
  if (!el) return;
  const value = state && state.temperature;
  el.textContent = typeof value === "number" ? `${value.toFixed(1)}°C` : "";
}

const PLACE_LABELS = {
  village: "in the village",
  forest: "in the forest",
  beach: "on the beach",
  coast: "at the coast",
  boat: "on the boat",
  shelter: "inside the shelter",
  square: "at the village square",
  clearing: "in the forest clearing",
  trail: "on the forest trail",
  sand: "on the beach sand",
  waterline: "at the waterline",
  shore: "on the shore",
  sea: "at sea",
};

function renderNotes(notes) {
  if (!notes || !notes.length) return `<li class="empty">no notes yet</li>`;
  // Oldest first from the file; the newest note is the most useful, so show it on top.
  return notes.slice().reverse().map((note) => {
    const when = note.day == null ? "" : `<span class="when">d${esc(note.day)} ${esc(note.clock)}</span>`;
    return `<li>${when}<span class="chip">${esc(PLACE_LABELS[note.place] || note.place)}</span><span>${esc(note.text)}</span></li>`;
  }).join("");
}

function renderEvents(events, today) {
  // The API returns newest first; keep only the current day's events.
  const current = (events || []).filter((e) => today == null || String(e.day) === String(today));
  if (!current.length) return `<li class="empty">no events today</li>`;
  return current.map((e) => {
    const who = e.name ? `${esc(e.name)} ` : "";
    const label = e.detail || e.action || e.event || "event";
    const extra = e.command ? ` ${esc(e.command)}` : "";
    const meters = Math.round(Number(e.distance) || 0);
    const dist = meters >= 1000 ? ` · ${(meters / 1000).toFixed(1)} km` : (meters > 0 ? ` · ${meters} m` : "");
    return `<li><span class="when">d${esc(e.day)} ${esc(e.clock)}</span>
      <span>${who}${esc(label)}${extra}${e.zone && !e.detail ? ` · ${esc(e.zone)}` : ""}${dist}</span></li>`;
  }).join("");
}

async function poll() {
  try {
    const data = await (await fetch("/api/world")).json();
    const state = data.state;
    if (state) {
      $("clock").textContent = `year ${esc(state.year)} · ${esc(state.month)} · day ${esc(state.day)} ${esc(state.clock)}`;
      const dn = $("daynight");
      if (dn) { dn.textContent = state.is_night ? "night" : "day"; dn.className = "daynight " + (state.is_night ? "night" : "day"); }
      $("villager-card").innerHTML = `<h2>Villager</h2>${renderVillager(state.villager, latestAction(data.events), state.conditions)}`;
      $("resources").innerHTML = renderResources(state.resources);
      $("recipes").innerHTML = renderRecipes(state.recipes, state.pending, state.materials);
      renderToasts(state.pending);
    }
    renderTemperature(state);
    const paused = data.last_command === "pause";
    $("status").textContent = paused ? "paused" : (data.fresh ? "live" : `stale ${data.state_age_seconds ?? "?"}s`);
    $("status").className = "status " + (paused ? "paused" : (data.fresh ? "live" : "stale"));
    $("events").innerHTML = renderEvents(data.events, state && state.day);
    $("notes").innerHTML = renderNotes(data.notes);
    if (state) renderDayNight(state);
  } catch (err) {
    $("status").textContent = "offline";
    $("status").className = "status stale";
  }
}

document.querySelectorAll("[data-command]").forEach((button) => {
  button.addEventListener("click", async () => {
    const command = button.dataset.command;
    if (!confirm(`Send "${command}" to the village?`)) return;
    const response = await fetch(`/api/control/${command}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    $("control-hint").textContent = response.ok ? `sent: ${command}` : `failed: ${command}`;
  });
});

async function sendDecision(button) {
  if (!button || button.disabled) return;
  const { recipe, decision } = button.dataset;
  if (!confirm(`${decision} recipe "${recipe}"?`)) return;
  sentRecipes.add(recipe);
  button.closest(".recipe-actions, .toast-actions").querySelectorAll("[data-recipe]").forEach((item) => {
    item.disabled = true;
    if (item === button) item.textContent = "Sent";
  });
  const response = await fetch(`/api/control/${decision}:${encodeURIComponent(recipe)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  if (!response.ok) sentRecipes.delete(recipe);
  else button.closest(".toast")?.remove();
  $("control-hint").textContent = response.ok
    ? `sent: ${decision} ${recipe}`
    : `failed: ${decision} ${recipe}`;
}

$("recipes").addEventListener("click", (event) => sendDecision(event.target.closest("[data-recipe]")));

$("toasts").addEventListener("click", (event) => {
  const close = event.target.closest("[data-toast-close]");
  if (close) {
    close.closest(".toast")?.remove();
    return;
  }
  sendDecision(event.target.closest("[data-recipe]"));
});

$("search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const q = $("search-input").value.trim();
  if (!q) return;
  const response = await fetch(`/api/search?q=${encodeURIComponent(q)}`);
  const list = $("search-results");
  if (!response.ok) {
    list.innerHTML = `<li class="empty">invalid query</li>`;
    return;
  }
  const data = await response.json();
  list.innerHTML = data.results.length
    ? data.results.map((r) => `<li><span class="when">d${esc(r.day)}</span><span>${esc(r.text)}</span></li>`).join("")
    : `<li class="empty">no matches</li>`;
});

let _scene, _renderer, _camera, _bg, _sun, _moon, _stars, _mountains, _rain, _fog, _halfWidth = 8, _scale = 1, _phase = null, _weather = null;
const _clouds = [];
const _cloudMats = [];
const _fogDrift = [];
const _bgTex = {};

// Four cycles from the reference: dawn, day, dusk (sunset), night.
const SKY = {
  dawn: { top: "#a9cfe3", bottom: "#f8efcc", sun: "#ffd23f", halo: "#ffe89a", cloud: "#ffffff", moon: false, stars: false, mountains: false },
  day: { top: "#4fb4ee", bottom: "#a6e0ff", sun: "#ffd23f", halo: "#fff0a8", cloud: "#ffffff", moon: false, stars: false, mountains: false },
  dusk: { top: "#d9762a", bottom: "#f2a33c", sun: "#e0522a", halo: "#ffb066", cloud: "#f6cb95", moon: false, stars: false, mountains: true },
  night: { top: "#0d1430", bottom: "#1b2650", sun: null, halo: null, cloud: "#121a3d", moon: true, stars: true, mountains: false },
};
const SUN_POS = { dawn: [-4.2, 0.8], day: [4, 2.1], dusk: [2.6, 0.1] };

function phaseFor(hour) {
  if (hour < 6 || hour >= 20) return "night";
  if (hour < 8) return "dawn";
  if (hour < 17) return "day";
  return "dusk";
}

// The engine owns the weather; anything that is not rain or fog is clear.
function weatherFor(state) {
  const w = String(state.weather || "").toLowerCase();
  return w === "rain" || w === "fog" ? w : "clear";
}

function gradientTexture(phase) {
  if (_bgTex[phase]) return _bgTex[phase];
  const canvas = document.createElement("canvas");
  canvas.width = 2;
  canvas.height = 256;
  const ctx = canvas.getContext("2d");
  const g = ctx.createLinearGradient(0, 0, 0, 256);
  g.addColorStop(0, SKY[phase].top);
  g.addColorStop(1, SKY[phase].bottom);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 2, 256);
  return (_bgTex[phase] = new THREE.CanvasTexture(canvas));
}

function disc(radius, color, opacity) {
  return new THREE.Mesh(
    new THREE.CircleGeometry(radius, 40),
    new THREE.MeshBasicMaterial({ color, transparent: opacity !== undefined, opacity: opacity === undefined ? 1 : opacity })
  );
}

function makeCloud(x, y, s) {
  const group = new THREE.Group();
  [[-1, 0, 0.7], [-0.2, 0.4, 1], [0.7, 0.1, 0.78], [1.3, -0.1, 0.55]].forEach(([cx, cy, r], i) => {
    const d = disc(r * s, 0xffffff);
    d.position.set(cx * s, cy * s, i * 0.01);
    group.add(d);
    _cloudMats.push(d.material);
  });
  group.position.set(x, y, 0.3);
  group.userData.baseX = x;
  group.userData.speed = 0.15 + Math.random() * 0.35;
  _clouds.push(group);
  return group;
}

function makeMoon() {
  const size = 256;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#f7d94c";
  ctx.beginPath();
  ctx.arc(size * 0.5, size * 0.5, size * 0.4, 0, Math.PI * 2);
  ctx.fill();
  ctx.globalCompositeOperation = "destination-out";
  ctx.beginPath();
  ctx.arc(size * 0.38, size * 0.42, size * 0.36, 0, Math.PI * 2);
  ctx.fill();
  return new THREE.Mesh(
    new THREE.PlaneGeometry(2.6, 2.6),
    new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(canvas), transparent: true })
  );
}

function makeStars() {
  const geometry = new THREE.BufferGeometry();
  const positions = [];
  for (let i = 0; i < 120; i++) {
    positions.push((Math.random() - 0.5) * 24, Math.random() * 8 - 2.5, 0.2);
  }
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  return new THREE.Points(geometry, new THREE.PointsMaterial({ color: 0xffffff, size: 2.5, sizeAttenuation: false }));
}

function makeRain() {
  const geometry = new THREE.BufferGeometry();
  const positions = [];
  for (let i = 0; i < 220; i++) {
    const x = (Math.random() - 0.5) * 26;
    const y = (Math.random() - 0.5) * 12;
    positions.push(x, y + 0.4, 0.6, x - 0.08, y - 0.4, 0.6);
  }
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  return new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ color: 0xbcd6ea, transparent: true, opacity: 0.55 }));
}

function makeFog() {
  const group = new THREE.Group();
  [[-6, 0.6, 4.4], [-2, -0.8, 5.2], [2.5, 0.9, 4.6], [6.5, -0.3, 4.2]].forEach(([x, y, r], i) => {
    const d = disc(r, 0xe3eaf1, 0.22);
    d.position.set(x, y, 0.8 + i * 0.01);
    d.userData.baseX = x;
    group.add(d);
    _fogDrift.push(d);
  });
  return group;
}

function mountain(points, color, z) {
  const shape = new THREE.Shape();
  shape.moveTo(points[0][0], points[0][1]);
  for (const [x, y] of points.slice(1)) shape.lineTo(x, y);
  shape.closePath();
  const mesh = new THREE.Mesh(new THREE.ShapeGeometry(shape), new THREE.MeshBasicMaterial({ color }));
  mesh.position.z = z;
  return mesh;
}

// Keeps the composition proportional: the 16:9 design is the reference,
// wider or narrower cards spread or squeeze the elements with it.
function resizeSky() {
  const el = $("sky");
  if (!el || !_camera) return;
  const w = el.clientWidth || 640;
  const h = el.clientHeight || Math.round(w * 9 / 16);
  if (_renderer) _renderer.setSize(w, h);
  _halfWidth = 4.5 * (w / h);
  _scale = _halfWidth / 8;
  _camera.left = -_halfWidth;
  _camera.right = _halfWidth;
  _camera.top = 4.5;
  _camera.bottom = -4.5;
  _camera.updateProjectionMatrix();
  _bg.scale.x = _scale;
  _clouds.forEach((cloud) => { cloud.position.x = cloud.userData.baseX * _scale; });
  _fogDrift.forEach((puff) => { puff.position.x = puff.userData.baseX * _scale; });
  _moon.position.x = 4 * _scale;
  _stars.scale.x = _scale;
  _rain.scale.x = _scale;
  _mountains.scale.x = Math.max(1, _scale);
  placeSun();
}

function placeSun() {
  const pos = SUN_POS[_phase];
  if (pos) _sun.position.set(pos[0] * _scale, pos[1], 0.1);
}

function initSky() {
  const el = $("sky");
  if (!el || typeof THREE === "undefined" || _scene) return;
  _scene = new THREE.Scene();
  _camera = new THREE.OrthographicCamera(-8, 8, 4.5, -4.5, 0.1, 100);
  _camera.position.z = 10;
  try {
    _renderer = new THREE.WebGLRenderer({ antialias: true });
    _renderer.setPixelRatio(window.devicePixelRatio || 1);
    el.appendChild(_renderer.domElement);
  } catch (err) {
    _renderer = null; // no WebGL: keep the scene state, skip drawing
  }

  _bg = new THREE.Mesh(new THREE.PlaneGeometry(16, 9), new THREE.MeshBasicMaterial({ depthWrite: false }));
  _bg.position.z = -1;
  _scene.add(_bg);

  _sun = new THREE.Group();
  const halo = disc(1.7, 0xffffff, 0.25);
  halo.position.z = -0.01;
  _sun.add(halo);
  _sun.add(disc(1.0, 0xffffff));
  _scene.add(_sun);

  _moon = makeMoon();
  _moon.position.set(4, 2.3, 0.5);
  _scene.add(_moon);

  _stars = makeStars();
  _scene.add(_stars);

  _scene.add(makeCloud(-6, 1.6, 0.8));
  _scene.add(makeCloud(-2.5, 2.4, 0.55));
  _scene.add(makeCloud(2.5, 1.2, 0.9));
  _scene.add(makeCloud(6, 2.6, 0.6));
  _scene.add(makeCloud(0.5, -0.6, 0.5));

  _mountains = new THREE.Group();
  _mountains.add(mountain([[-14, -4.5], [-7, -1.4], [-3, -0.5], [1, -1.3], [6, -2.4], [14, -4.5]], 0x7a4318, 0));
  _mountains.add(mountain([[-14, -4.5], [-8, -2.8], [-4, -1.9], [1, -2.7], [5, -3.3], [14, -4.5]], 0x2e241d, 0.4));
  _scene.add(_mountains);

  _rain = makeRain();
  _rain.visible = false;
  _scene.add(_rain);

  _fog = makeFog();
  _fog.visible = false;
  _scene.add(_fog);

  resizeSky();
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(resizeSky).observe(el);
  else window.addEventListener("resize", resizeSky);
  if (!_renderer) return;

  (function animate() {
    requestAnimationFrame(animate);
    const wrap = _halfWidth + 4;
    for (const cloud of _clouds) {
      cloud.position.x += cloud.userData.speed * 0.01;
      if (cloud.position.x > wrap) cloud.position.x = -wrap;
    }
    for (const puff of _fogDrift) {
      puff.position.x += 0.004;
      if (puff.position.x > wrap + 4) puff.position.x = -wrap - 4;
    }
    if (_rain.visible) {
      const attr = _rain.geometry.attributes.position;
      const arr = attr.array;
      for (let i = 0; i < arr.length; i += 6) {
        arr[i + 1] -= 0.12;
        arr[i + 4] -= 0.12;
        if (arr[i + 4] < -5) {
          arr[i + 1] += 10;
          arr[i + 4] += 10;
        }
      }
      attr.needsUpdate = true;
    }
    _renderer.render(_scene, _camera);
  })();
}

function applyPhase(phase) {
  const cycle = SKY[phase];
  _bg.material.map = gradientTexture(phase);
  _bg.material.needsUpdate = true;
  _sun.visible = Boolean(cycle.sun);
  if (cycle.sun) {
    _sun.children[0].material.color.set(cycle.halo);
    _sun.children[1].material.color.set(cycle.sun);
    _sun.position.set(SUN_POS[phase][0] * _scale, SUN_POS[phase][1], 0.1);
  }
  _moon.visible = cycle.moon;
  _stars.visible = cycle.stars;
  _mountains.visible = cycle.mountains;
  _cloudMats.forEach((material) => material.color.set(cycle.cloud));
}

function applyWeather(weather) {
  _rain.visible = weather === "rain";
  _fog.visible = weather === "fog";
  const fogColor = _phase === "night" ? 0x39456b : 0xe3eaf1;
  _fog.children.forEach((puff) => puff.material.color.set(fogColor));
}

function renderDayNight(state) {
  initSky();
  if (!_scene) return;
  const parts = (state.clock || "12:00").split(":");
  const hour = Number(parts[0]) + Number(parts[1] || 0) / 60;
  const phase = phaseFor(hour);
  const weather = weatherFor(state);
  if (phase === _phase && weather === _weather) return;
  _phase = phase;
  _weather = weather;
  applyPhase(phase);
  applyWeather(weather);
}
initSky();

poll();
setInterval(poll, 2000);
