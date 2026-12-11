const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));
const level = (xp) => Math.min(100, Math.floor(Math.sqrt(Math.max(xp, 0) / 10)));
const width = (value) => `${Math.max(0, Math.min(100, Number(value) || 0))}%`;

function bars(v) {
  return [["health", v.health], ["energy", v.energy], ["hunger", v.hunger], ["thirst", v.thirst]]
    .map(([name, value]) => `
      <div class="stat">
        <span class="stat-name">${name}</span>
        <div class="bar"><span style="width:${width(value)}"></span></div>
        <span class="stat-value">${Math.round(value)}</span>
      </div>`).join("");
}

function renderVillager(v) {
  if (!v) return `<p class="empty">no villager</p>`;
  const skills = Object.entries(v.skills || {}).filter(([, xp]) => level(xp) > 0)
    .map(([name, xp]) =>
      `<li><span>${esc(name)}</span><span>lvl ${level(xp)}</span></li>`).join("")
    || `<li class="empty">no skills yet</li>`;
  const inventory = Object.entries(v.inventory || {}).filter(([, n]) => n > 0)
    .map(([name, n]) => `<span class="chip">${esc(name)} ${esc(n)}</span>`).join("")
    || `<span class="chip">empty</span>`;
  return `
    <div class="villager-head">
      <strong>${esc(v.name)}</strong>
      <span>${esc(v.gender)}, ${((v.age_days || 0) / 365).toFixed(1)} y</span>
      <span class="chip">${esc(v.zone)}</span>
      ${v.boat ? `<span class="chip">boat</span>` : ""}
      ${v.axe ? `<span class="chip">axe</span>` : ""}
    </div>
    ${bars(v)}
    <h3>Skills</h3>
    <ul class="skills">${skills}</ul>
    <h3>Inventory</h3>
    <div class="chips">${inventory}</div>`;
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

function renderEvents(events) {
  if (!events.length) return `<li class="empty">no events yet</li>`;
  return events.map((e) => {
    const who = e.name ? `${esc(e.name)} ` : "";
    const label = e.detail || e.action || e.event || "event";
    const extra = e.command ? ` ${esc(e.command)}` : "";
    return `<li><span class="when">d${esc(e.day)} ${esc(e.clock)}</span>
      <span>${who}${esc(label)}${extra}${e.zone && !e.detail ? ` · ${esc(e.zone)}` : ""}</span></li>`;
  }).join("");
}

async function poll() {
  try {
    const data = await (await fetch("/api/world")).json();
    const state = data.state;
    if (state) {
      $("clock").textContent = `day ${esc(state.day)} ${esc(state.clock)}`;
      const dn = $("daynight");
      if (dn) { dn.textContent = state.is_night ? "night" : "day"; dn.className = "daynight " + (state.is_night ? "night" : "day"); }
      $("villager-card").innerHTML = `<h2>Villager</h2>${renderVillager(state.villager)}`;
      $("resources").innerHTML = renderResources(state.resources);
    }
    const paused = data.last_command === "pause";
    $("status").textContent = paused ? "paused" : (data.fresh ? "live" : `stale ${data.state_age_seconds ?? "?"}s`);
    $("status").className = "status " + (paused ? "paused" : (data.fresh ? "live" : "stale"));
    $("events").innerHTML = renderEvents(data.events);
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

poll();
setInterval(poll, 2000);
