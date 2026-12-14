const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));
const level = (xp) => Math.min(100, Math.floor(Math.sqrt(Math.max(xp, 0) / 10)));
const width = (value) => `${Math.max(0, Math.min(100, Number(value) || 0))}%`;
const CART_MAX = { sled: 12, wheeled: 40 };
const toolMaxFor = (v, tool) => tool === "cart"
  ? CART_MAX[v.cart_type] || CART_MAX.sled
  : lastToolMax[tool] || null;
const uses = (v, tool) => {
  const left = (v.durability || {})[tool];
  const max = toolMaxFor(v, tool);
  if (left == null) return "";
  return max ? ` · ${Math.round((left / max) * 100)}%` : ` · ${left}`;
};
function saveSelectedVillager(name, index) {
  try { localStorage.setItem("vv-selected-villager", JSON.stringify({ name, index })); } catch (e) { /* ignore */ }
}
function restoreSelectedVillager(list) {
  try {
    const raw = localStorage.getItem("vv-selected-villager");
    if (!raw) return;
    let name = raw, index = -1;
    try { const p = JSON.parse(raw); if (p && typeof p.name === "string") { name = p.name; index = p.index; } } catch (e) { /* legacy plain-name value */ }
    if (Number.isInteger(index) && list[index] && list[index].name === name) { villagerIndex = index; return; }
    const idx = list.findIndex((v) => v && v.name === name);
    if (idx >= 0) villagerIndex = idx;
  } catch (e) { /* ignore */ }
}
let lastVillager = null;
let lastVillagers = [];
let lastPlaces = {};
let villagerIndex = 0;
let lastLatest = null;
let lastEvents = [];
let lastConditions = [];
let lastDnaDirectives = [];
let lastShelterProject = null;
let lastBrainModels = {};
let lastBrainStatus = {};
let lastModelOptions = { decision: [], generative: [] };
let lastToolMax = {};
// One inline SVG per inventory item; the dashboard ships no image assets.
const ITEM_ICONS = {
  wood: `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="3" y="12" width="26" height="11" rx="5.5" fill="#8b5a2b"/><ellipse cx="9" cy="17.5" rx="3.5" ry="3" fill="#c99a63"/><ellipse cx="9" cy="17.5" rx="1.5" ry="1.2" fill="#8b5a2b"/><path d="M16 13h10M16 17h10M16 21h10" stroke="#6f4420" stroke-width="1"/></svg>`,
  sticks: `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="2" y="19" width="24" height="4" rx="2" fill="#a9763f" transform="rotate(-20 14 21)"/><rect x="5" y="10" width="24" height="4" rx="2" fill="#8b5a2b" transform="rotate(18 17 12)"/></svg>`,
  stones: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 24l4-12 9-3 9 8-3 9z" fill="#9aa0a6"/><path d="M9 12l9-3 4 8-9 2z" fill="#c3c8cc"/></svg>`,
  shells: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 27L6 13a12 10 0 0 1 20 0z" fill="#f0c8b8" stroke="#c98a78" stroke-width="1.5"/><path d="M16 27L11 10M16 27V8M16 27l5-17" stroke="#c98a78" stroke-width="1.5"/></svg>`,
  wild_food: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 27V13" stroke="#4f6b46" stroke-width="2"/><circle cx="11" cy="17" r="4" fill="#c0392b"/><circle cx="21" cy="17" r="4" fill="#c0392b"/><circle cx="16" cy="23" r="4" fill="#c0392b"/><path d="M16 12c-4 0-7-2-7-6 5 0 7 2 7 6z" fill="#6b8f3f"/><path d="M16 12c4 0 7-2 7-6-5 0-7 2-7 6z" fill="#7ba05b"/></svg>`,
  crop: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 28V8" stroke="#b08a3a" stroke-width="2"/><ellipse cx="12" cy="10" rx="3" ry="4" fill="#d9b44a" transform="rotate(-30 12 10)"/><ellipse cx="20" cy="10" rx="3" ry="4" fill="#d9b44a" transform="rotate(30 20 10)"/><ellipse cx="12" cy="17" rx="3" ry="4" fill="#c9a23a" transform="rotate(-30 12 17)"/><ellipse cx="20" cy="17" rx="3" ry="4" fill="#c9a23a" transform="rotate(30 20 17)"/><ellipse cx="16" cy="7" rx="3" ry="4" fill="#e0be55"/></svg>`,
  meat: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M21 5a7 7 0 0 1 0 12l-7 7a5 5 0 1 1-6-6l7-7a7 7 0 0 1 6-6z" fill="#b5653f"/><circle cx="7" cy="24" r="2.2" fill="#f2e6d8"/></svg>`,
  fish: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 16q8-9 18 0-10 9-18 0z" fill="#5b9bd5"/><path d="M23 16l6-5v10z" fill="#5b9bd5"/><circle cx="10" cy="14" r="1.4" fill="#12263a"/></svg>`,
  salted_meat: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M21 5a7 7 0 0 1 0 12l-7 7a5 5 0 1 1-6-6l7-7a7 7 0 0 1 6-6z" fill="#8a4a33"/><circle cx="7" cy="24" r="2.2" fill="#f2e6d8"/><circle cx="14" cy="12" r="1.1" fill="#fff"/><circle cx="19" cy="9" r="1.1" fill="#fff"/><circle cx="11" cy="16" r="1.1" fill="#fff"/></svg>`,
  salted_fish: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 16q8-9 18 0-10 9-18 0z" fill="#4a7fa5"/><path d="M23 16l6-5v10z" fill="#4a7fa5"/><circle cx="10" cy="14" r="1.4" fill="#12263a"/><circle cx="14" cy="18" r="1.1" fill="#fff"/><circle cx="18" cy="13" r="1.1" fill="#fff"/></svg>`,
  smoked_meat: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M21 9a7 7 0 0 1 0 10l-7 7a5 5 0 1 1-6-6l7-7a7 7 0 0 1 6-4z" fill="#5d3a28"/><path d="M13 6q2-3 0-5M19 5q2-2 1-4" stroke="#b8bcc0" stroke-width="1.6" fill="none"/></svg>`,
  smoked_fish: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 18q8-9 18 0-10 9-18 0z" fill="#3d5a73"/><path d="M23 18l6-5v10z" fill="#3d5a73"/><circle cx="10" cy="16" r="1.4" fill="#12263a"/><path d="M13 8q2-3 0-5M19 7q2-2 1-4" stroke="#b8bcc0" stroke-width="1.6" fill="none"/></svg>`,
  meal: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M4 16h24a12 12 0 0 1-24 0z" fill="#b5653f"/><path d="M10 12q2-3 0-6M16 12q2-3 0-6M22 12q2-3 0-6" stroke="#9aa0a6" stroke-width="2" fill="none"/></svg>`,
  spoiled_food: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 24q2-9 11-9t11 9q-11 4-22 0z" fill="#6f6b3a"/><path d="M9 20q4-3 8 0M18 18l3 2" stroke="#4c4926" stroke-width="1.5" fill="none"/><circle cx="12" cy="9" r="1.4" fill="#4c4926"/><circle cx="20" cy="7" r="1.2" fill="#4c4926"/></svg>`,
  fiber: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M9 27q4-16 2-20M16 27q0-18 4-22M23 27q-2-13 3-17" stroke="#6b8f3f" stroke-width="2.5" fill="none" stroke-linecap="round"/></svg>`,
  clay: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M7 22q0-11 9-13 9 2 9 13-9 5-18 0z" fill="#c47a4a"/><path d="M11 18q5-3 10 0" stroke="#a45c33" stroke-width="1.5" fill="none"/></svg>`,
  driftwood: `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="3" y="13" width="26" height="8" rx="4" fill="#cbb18c"/><path d="M9 13v8M14 13v8M20 13v8" stroke="#a8895e" stroke-width="1.5"/></svg>`,
  reeds: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M10 28V10M16 28V6M22 28V13" stroke="#7ba05b" stroke-width="3" stroke-linecap="round"/><ellipse cx="10" cy="9" rx="2.2" ry="4.5" fill="#8a6b3a"/><ellipse cx="16" cy="5" rx="2.2" ry="4.5" fill="#8a6b3a"/><ellipse cx="22" cy="12" rx="2.2" ry="4.5" fill="#8a6b3a"/></svg>`,
  herbs: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 27V12" stroke="#4f6b46" stroke-width="2"/><path d="M16 20c-6 0-9-3-9-8 5 0 9 3 9 8z" fill="#6b8f3f"/><path d="M16 14c0-4 3-7 8-7 0 5-4 7-8 7z" fill="#7ba05b"/></svg>`,
  poultice: `<svg viewBox="0 0 32 32" aria-hidden="true"><ellipse cx="16" cy="19" rx="11" ry="8" fill="#b8a06a"/><path d="M7 17q9-7 18 0M7 21q9-7 18 0" stroke="#8a6b3a" stroke-width="1.5" fill="none"/><path d="M16 11V5" stroke="#6b8f3f" stroke-width="2"/><ellipse cx="19" cy="6" rx="4" ry="2.5" fill="#7ba05b"/></svg>`,
  salve: `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="8" y="12" width="16" height="14" rx="3" fill="#d8c7a8"/><rect x="10" y="8" width="12" height="5" rx="2" fill="#8a6b3a"/><path d="M12 19q4-3 8 0" stroke="#6b8f3f" stroke-width="2" fill="none"/></svg>`,
  tonic: `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="12" y="4" width="8" height="6" rx="1" fill="#8a6b3a"/><path d="M12 10h8l2 5v11a2 2 0 0 1-2 2h-8a2 2 0 0 1-2-2V15z" fill="#9fd3c7"/><path d="M10 20h12" stroke="#4f8a7a" stroke-width="1.5"/></svg>`,
  bandage: `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="4" y="12" width="24" height="9" rx="4" fill="#e8dcc6" transform="rotate(-30 16 16)"/><rect x="12" y="13" width="8" height="7" rx="2" fill="#d8c7a8" transform="rotate(-30 16 16)"/><path d="M10 19l2 2M20 12l2 2" stroke="#b8a06a" stroke-width="1.4"/></svg>`,
  herbal_tea: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M7 13h16v7a7 7 0 0 1-7 7h-2a7 7 0 0 1-7-7z" fill="#d8c7a8"/><path d="M23 15h3a3 3 0 0 1 0 6h-3" stroke="#8a6b3a" stroke-width="1.8" fill="none"/><path d="M12 9c-2-3 2-4 0-7M18 9c-2-3 2-4 0-7" stroke="#9aa0a6" stroke-width="1.6" fill="none"/><path d="M12 19q4-2 8 0" stroke="#6b8f3f" stroke-width="1.6" fill="none"/></svg>`,
  water: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 4q9 12 0 22-9-10 0-22z" fill="#d9e9f2" stroke="#6b9bb8" stroke-width="2"/></svg>`,
  clean_water: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 4q9 12 0 22-9-10 0-22z" fill="#5b9bd5"/><path d="M12 15q3-3 6 0" stroke="#eaf6ff" stroke-width="1.6" fill="none"/></svg>`,
  salt_water: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 4q9 12 0 22-9-10 0-22z" fill="#3f9e9e"/><circle cx="13" cy="19" r="1.2" fill="#fff"/><circle cx="19" cy="21" r="1.2" fill="#fff"/><circle cx="17" cy="15" r="1.2" fill="#fff"/></svg>`,
  axe: `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="15" y="6" width="4" height="22" rx="2" fill="#8b5a2b" transform="rotate(22 17 17)"/><path d="M7 7q9-6 17 0l-3 9q-6-4-11 0z" fill="#9aa0a6"/></svg>`,
  boat: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M4 18h24l-5 8H9z" fill="#a9763f"/><path d="M16 4v14M16 5l9 10" stroke="#e8dcc6" stroke-width="2" fill="none"/></svg>`,
  spear: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M6 26L24 8" stroke="#8b5a2b" stroke-width="3" stroke-linecap="round"/><path d="M22 4l6 6-8 1z" fill="#9aa0a6"/><path d="M8 24l-3 3" stroke="#c2a877" stroke-width="3" stroke-linecap="round"/></svg>`,
  bow: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M8 5Q24 16 8 27" stroke="#8b5a2b" stroke-width="2.5" fill="none"/><path d="M8 5v22" stroke="#e8dcc6" stroke-width="1.2"/><path d="M4 16h24" stroke="#9aa0a6" stroke-width="1.6"/><path d="M26 13l4 3-4 3z" fill="#9aa0a6"/></svg>`,
  fishing_rod: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M4 24Q12 4 27 6" stroke="#8b5a2b" stroke-width="2.5" fill="none"/><path d="M27 6v13" stroke="#9aa0a6" stroke-width="1.2"/><path d="M27 19a3 3 0 1 0 3 3" stroke="#9aa0a6" stroke-width="1.6" fill="none"/><circle cx="7" cy="23" r="2" fill="#5b9bd5"/></svg>`,
  knife: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 22L20 7q4 2 3 6L10 26z" fill="#9aa0a6"/><rect x="4" y="21" width="8" height="6" rx="2" fill="#8b5a2b" transform="rotate(-45 8 24)"/></svg>`,
  hammer: `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="14" y="12" width="4" height="17" rx="2" fill="#8b5a2b" transform="rotate(18 16 20)"/><rect x="6" y="6" width="18" height="8" rx="2" fill="#9aa0a6" transform="rotate(-8 15 10)"/></svg>`,
  pickaxe: `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="14" y="10" width="4" height="19" rx="2" fill="#8b5a2b" transform="rotate(20 16 20)"/><path d="M6 14q10-9 20-1l-2 5q-8-5-16 1z" fill="#9aa0a6"/></svg>`,
  wheeled: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M3 7h4l3 15h16" fill="none" stroke="#8b5a2b" stroke-width="2.5"/><path d="M9 12h17l-2 9H11z" fill="#c2a877"/><circle cx="13" cy="27" r="3" fill="#6b4a2a"/><circle cx="24" cy="27" r="3" fill="#6b4a2a"/></svg>`,
  sled: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M6 10h20l-2 8H8z" fill="#c2a877"/><path d="M5 22h22q3 0 2 4H9q-4-1-4-4z" fill="#8b5a2b"/><path d="M9 18v4M23 18v4" stroke="#8b5a2b" stroke-width="2.5"/></svg>`,
  copper_ore: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 24l4-13 10-2 8 8-4 9z" fill="#8d8f93"/><circle cx="12" cy="15" r="2" fill="#c47a4a"/><circle cx="19" cy="19" r="1.6" fill="#c47a4a"/><circle cx="16" cy="11" r="1.2" fill="#c47a4a"/></svg>`,
  iron_ore: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 24l4-13 10-2 8 8-4 9z" fill="#7c7f84"/><circle cx="12" cy="15" r="2" fill="#b8bcc0"/><circle cx="19" cy="19" r="1.6" fill="#b8bcc0"/><circle cx="16" cy="11" r="1.2" fill="#b8bcc0"/></svg>`,
  coal: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M6 22q0-9 8-11 9-2 12 6 2 8-7 10-10 2-13-5z" fill="#3b3b3f"/><path d="M11 15q4-4 9-1" stroke="#6b6b70" stroke-width="1.6" fill="none"/></svg>`,
  copper_ingot: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M6 21l5-8h12l4 8z" fill="#c47a4a"/><path d="M11 13h12" stroke="#e0a07a" stroke-width="2"/></svg>`,
  iron_ingot: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M6 21l5-8h12l4 8z" fill="#9aa0a6"/><path d="M11 13h12" stroke="#c8cdd1" stroke-width="2"/></svg>`,
  gem: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M9 7h14l5 7-12 13L4 14z" fill="#6f5bd4"/><path d="M9 7l3 7 4-7 4 7 3-7M4 14h24M12 14l4 13 4-13" stroke="#c8c0f5" stroke-width="1.2" fill="none"/></svg>`,
  salt: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M8 12h16l-2 14a2 2 0 0 1-2 2h-8a2 2 0 0 1-2-2z" fill="#e8eef2"/><rect x="9" y="8" width="14" height="4" rx="2" fill="#b8c4cc"/><circle cx="13" cy="19" r="1.2" fill="#b8c4cc"/><circle cx="19" cy="22" r="1.2" fill="#b8c4cc"/><circle cx="18" cy="16" r="1.2" fill="#b8c4cc"/></svg>`,
  shelter: `<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M4 16L16 6l12 10z" fill="#8b5a2b"/><rect x="7" y="16" width="18" height="12" fill="#c2a877"/><rect x="13" y="20" width="6" height="8" fill="#6f4420"/></svg>`,
};
const CRATE_ICON = `<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="5" y="7" width="22" height="18" rx="3" fill="#c2a877"/><path d="M5 13h22M5 19h22" stroke="#8b5a2b" stroke-width="2"/></svg>`;

// Small stroke icons for the icon-only buttons; the Controls card keeps text labels.
const ICONS = {
  search: `<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M10.5 10.5L14 14" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>`,
  map: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.5a4.5 4.5 0 0 1 4.5 4.5c0 3-4.5 8.5-4.5 8.5S3.5 9 3.5 6A4.5 4.5 0 0 1 8 1.5z" fill="none" stroke="currentColor" stroke-width="1.5"/><circle cx="8" cy="6" r="1.6" fill="currentColor"/></svg>`,
  bag: `<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2.5" y="6" width="11" height="8" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M2.5 8.75h11" stroke="currentColor" stroke-width="1.5"/><path d="M6 6V5a2 2 0 0 1 4 0v1" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>`,
  close: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>`,
  prev: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M10 3L5 8l5 5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  next: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 3l5 5-5 5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  approve: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.5l3.5 3.5L13 5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  reject: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`,
  trash: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 4h11M6 4V2.8h4V4M4 4l.7 9.2h6.6L12 4" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/><path d="M6.5 6.6v4.2M9.5 6.6v4.2" stroke="currentColor" stroke-width="1.2" stroke-linecap="round"/></svg>`,
  gathering: `<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="5.5" cy="5" r="2.2" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M1.5 13c0-2.2 1.8-4 4-4s4 1.8 4 4" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/><circle cx="11.5" cy="6" r="1.7" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M9.5 13c0-1.7 1.1-3 2.5-3s2.5 1.3 2.5 3" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/></svg>`,
};


function bars(v) {
  const sick = Math.max(0, Math.min(100, Number(v.sickness) || 0));
  return [["health", v.health], ["energy", v.energy], ["hunger", v.hunger], ["thirst", v.thirst]]
    .map(([name, value]) => {
      const filled = Math.max(0, Math.min(100, Number(value) || 0));
      const sickShare = Math.min(sick, filled);
      return `
      <div class="stat">
        <span class="stat-name">${name}</span>
        <div class="bar">
          <span data-bar="${name}" style="width:${width(value)}"></span>
          ${name === "health" && sickShare > 0
            ? `<span class="bar-sick" style="width:${sickShare}%;right:${100 - filled}%" title="sickness ${Math.round(sick)}"></span>`
            : ""}
        </div>
        <span class="stat-value">${Math.round(value)}</span>
      </div>`;
    }).join("");
}

// Each poll rebuilds whole cards with innerHTML, so a CSS width transition never
// plays on the fresh elements: capture the old widths first, then replay them as
// one animation from the old width to the new one.
const reducedMotion = () =>
  Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
function captureBars(root) {
  const widths = {};
  if (root) root.querySelectorAll("[data-bar]").forEach((el) => { widths[el.dataset.bar] = el.style.width; });
  return widths;
}
function animateBars(root, widths) {
  if (!root || reducedMotion()) return;
  root.querySelectorAll("[data-bar]").forEach((el) => {
    const from = widths[el.dataset.bar];
    if (from == null || from === el.style.width || typeof el.animate !== "function") return;
    el.animate([{ width: from }, { width: el.style.width }],
      { duration: 300, easing: "cubic-bezier(0.4, 0, 0.2, 1)" });
  });
}

function renderShelterProject(project, villager) {
  if (!project) return "";
  const name = villager && villager.name;
  const helperNames = project.helpers || [];
  // Shared project: only the villagers working on it see it on their card.
  if (!name || (project.lead !== name && !helperNames.includes(name))) return "";
  const need = project.need || {};
  const inventory = (villager && villager.inventory) || {};
  let percent = 0;
  let label = "";
  if (project.phase === "gather") {
    const have = Object.entries(need)
      .reduce((sum, [item, count]) => sum + Math.min(inventory[item] || 0, count), 0);
    const total = Object.values(need).reduce((sum, count) => sum + count, 0) || 1;
    percent = Math.round((have / total) * 100);
    label = Object.entries(need)
      .map(([item, count]) => `${esc(item)} ${Math.min(inventory[item] || 0, count)}/${count}`).join(" · ");
  } else {
    percent = Math.round(((project.progress_min || 0) / (project.total_min || 1)) * 100);
    const left = Math.max(0, (project.total_min || 0) - (project.progress_min || 0));
    label = `${Math.floor(left / 60)}h ${left % 60}m left`;
  }
  const helpers = helperNames.length;
  const role = project.lead && project.lead === name ? "lead"
    : helperNames.includes(name) ? "helper" : "";
  const crew = [
    project.lead ? `lead ${VVVillager.label(project.lead, lastVillagers)}` : "",
    helpers ? `helpers ${helperNames.map((n) => VVVillager.label(n, lastVillagers)).join(", ")}` : "",
  ].filter(Boolean).join(" · ");
  return `<section class="shelter-project" aria-label="Shelter project">
    <h3>Shelter project</h3>
    <p>${esc(project.name || project.variant)} · ${esc(project.phase)}${role ? ` <span class="chip role-${role}">${role}</span>` : ""}</p>
    <div class="bar"><span style="width:${Math.min(100, percent)}%"></span></div>
    <p class="empty">${label}${helpers ? ` · ${helpers} helper${helpers === 1 ? "" : "s"}` : ""}</p>
    ${crew ? `<p class="empty crew">${crew}</p>` : ""}
  </section>`;
}

// Temporary special event under the latest action: the active shelter
// project's milestone. Completion clears shelter_project, so the line hides
// on its own without a timer.
function renderSpecialEvent(project, v) {
  if (!project || !v || (project.lead && project.lead !== v.name)) return "";
  let text;
  if (project.phase === "gather") {
    const need = project.need || {};
    const inventory = v.inventory || {};
    const have = Object.entries(need)
      .reduce((sum, [item, count]) => sum + Math.min(inventory[item] || 0, count), 0);
    const total = Object.values(need).reduce((sum, count) => sum + count, 0) || 1;
    text = `gathering materials · ${Math.round((have / total) * 100)}%`;
  } else {
    const percent = Math.round(((project.progress_min || 0) / (project.total_min || 1)) * 100);
    const left = Math.max(0, (project.total_min || 0) - (project.progress_min || 0));
    text = `building · ${percent}% · ${Math.floor(left / 60)}h ${left % 60}m left`;
  }
  const helpers = (project.helpers || []).length;
  return `<p class="special-event"><span class="chip">special event</span> ${esc(project.name || project.variant)} · ${esc(text)}${helpers ? ` · ${helpers} helper${helpers === 1 ? "" : "s"}` : ""}</p>`;
}

function latestAction(events) {
  for (const event of events || []) {
    if (event.action) return event;
    if (event.event === "command" && event.command === "reset") return null;
  }
  return null;
}

// The world carries one villager today, but the card pages through a list so a
// future multi-villager world needs no UI change.
function villagerList(state) {
  if (!state) return [];
  if (Array.isArray(state.villagers) && state.villagers.length) return state.villagers;
  return state.villager ? [state.villager] : [];
}

// A setting switch shows the engine's value and sends the opposite command.
function renderToggle(id, key, state) {
  const button = $(id);
  if (!button) return;
  const on = Boolean(state && state[key]);
  button.setAttribute("aria-checked", String(on));
  button.dataset.command = `${key}:${on ? "off" : "on"}`;
}

// Model pickers: options come from the world config plus the current value.
// A selection is kept locally until the daemon echoes it back in state.json,
// so the 2 s poll cannot visually revert it.
let brainSelection = null;

function modelValue(role) {
  const current = (lastBrainModels || {})[role] || "";
  if (brainSelection && brainSelection.role === role) {
    if (current === brainSelection.value || Date.now() - brainSelection.at > 30000) {
      brainSelection = null;
    } else {
      return brainSelection.value;
    }
  }
  return current;
}

function renderModels() {
  const options = lastModelOptions || {};
  const fill = (id, role) => {
    const select = $(id);
    if (!select) return;
    const value = modelValue(role);
    const names = [...new Set([...(options[role] || []), value].filter(Boolean))];
    const markup = `<option value="">heuristic</option>` + names
      .map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join("");
    if (select.innerHTML !== markup) select.innerHTML = markup;
    if (document.activeElement !== select) select.value = value;
  };
  fill("decision-model", "decision");
  fill("generative-model", "generative");
  const status = lastBrainStatus || {};
  const hint = $("models-hint");
  if (!hint) return;
  if (brainSelection) {
    hint.textContent = `applying ${brainSelection.role}: ${brainSelection.value || "heuristic"}...`;
  } else {
    hint.textContent = status.available === false && status.reason
      ? `using heuristic: ${status.reason}`
      : status.decision
        ? `decision ${status.decision}${status.generative ? ` · generative ${status.generative}` : ""}`
        : "heuristic brain";
  }
}

async function applyModel(role, value) {
  brainSelection = { role, value, at: Date.now() };
  renderModels();
  await sendCommand(`model:${role}:${encodeURIComponent(value || "none")}`, false);
}

const decisionSelect = $("decision-model");
if (decisionSelect) {
  decisionSelect.addEventListener("change", (event) => applyModel("decision", event.target.value));
}
const generativeSelect = $("generative-model");
if (generativeSelect) {
  generativeSelect.addEventListener("change", (event) => applyModel("generative", event.target.value));
}

// Pause and Resume are one command: the toggle reads the village's running state.
function renderRunToggle(paused) {
  const button = $("run-toggle");
  if (!button) return;
  button.textContent = paused ? "Resume" : "Pause";
  button.setAttribute("aria-pressed", String(paused));
}

function sexOf(gender) {
  return gender === "female" ? "F" : gender === "male" ? "M" : "?";
}

function ageCategory(days) {
  const years = (days || 0) / 365;
  if (years < 13) return "child";
  if (years < 18) return "teen";
  if (years < 65) return "adult";
  return "elder";
}

function tally(list, key) {
  return list.reduce((counts, item) => {
    const k = key(item);
    counts[k] = (counts[k] || 0) + 1;
    return counts;
  }, {});
}

// General info, not a per-villager roster: the header stays a summary at any count.
// Only the values present are listed, so a zero count is never shown.
function censusChips(villagers) {
  const sexes = tally(villagers, (v) => sexOf(v.gender).toLowerCase());
  const ages = tally(villagers, (v) => ageCategory(v.age_days));
  return [
    `total ${villagers.length}`,
    ...Object.entries(sexes).map(([k, n]) => `${k} ${n}`),
    ...Object.entries(ages).map(([k, n]) => `${k} ${n}`),
  ];
}

function renderVillager(v, latest, conditions) {
  if (!v) return `<p class="empty">no villager</p>`;
  const place = (latest && latest.place) || v.place;
  const cell = lastPlaces[place];
  const skills = Object.entries(v.skills || {}).filter(([, xp]) => level(xp) > 0)
    .map(([name, xp]) =>
      `<span class="chip skill">${esc(name)} lvl ${level(xp)}</span>`).join("")
    || `<span class="chip">no skills yet</span>`;
  const inventory = Object.entries(v.inventory || {}).filter(([, n]) => n > 0)
    .map(([name, n]) => `<span class="chip">${esc(name)} ${esc(n)}</span>`).join("")
    || `<span class="chip">empty</span>`;
  const storage = Object.entries(v.storage || {}).filter(([, n]) => n > 0)
    .map(([name, n]) => `<span class="chip">${esc(name)} ${esc(n)}</span>`).join("")
    || `<span class="empty">empty</span>`;
  const kg = (n) => `${Math.round((n || 0) * 10) / 10}`;
  // Latest achievement carries its description; the list shows the earlier ones.
  const history = v.achievements || [];
  const latestAchievement = v.achievement || history[history.length - 1] || "";
  const earlierAchievements = history.filter((a) => a !== latestAchievement).reverse();
  // Family links are stored as names on the villager; show each role as its own chip.
  const kin = [
    v.partner ? ["partner", v.partner] : null,
    ...(v.parents || []).map((n) => ["parent", n]),
    ...(v.children || []).map((n) => ["child", n]),
    ...(v.siblings || []).map((n) => ["sibling", n]),
  ].filter(Boolean);
  return `
    <div class="villager-head">
      ${v.alive === false ? `<button type="button" class="icon-button" data-villager-remove="${esc(v.name)}" aria-label="Remove ${esc(v.name)} from the village" title="Remove ${esc(v.name)} from the village">${ICONS.trash}</button>` : ""}
      ${VVVillager.label(v.name, lastVillagers, "strong")}
      ${v.alive === false ? `<span class="chip condition">dead</span>` : ""}
      <span>${esc(v.gender)}, ${((v.age_days || 0) / 365).toFixed(1)} y</span>
      <span class="chip">${v.zone ? `${esc(v.zone)} · ` : ""}${esc(v.terrain || place || "")}</span>
      ${cell ? `<span class="chip coords" title="${esc(place)} coordinates">${esc(cell[0])}, ${esc(cell[1])}</span>` : ""}
      ${v.boat ? `<span class="chip">boat${uses(v, "boat")}</span>` : ""}
      ${v.axe ? `<span class="chip">axe${uses(v, "axe")}</span>` : ""}
      ${v.spear ? `<span class="chip">spear${uses(v, "spear")}</span>` : ""}
      ${v.bow ? `<span class="chip">bow${uses(v, "bow")}</span>` : ""}
      ${v.fishing_rod ? `<span class="chip">fishing rod${uses(v, "fishing_rod")}</span>` : ""}
      ${v.knife ? `<span class="chip">knife${uses(v, "knife")}</span>` : ""}
      ${v.hammer ? `<span class="chip">hammer${uses(v, "hammer")}</span>` : ""}
      ${v.pickaxe ? `<span class="chip">${esc(v.pickaxe_tier || "stone")} pickaxe${uses(v, "pickaxe")}</span>` : ""}
      ${v.cart ? `<span class="chip">${esc(v.cart_type === "wheeled" ? "wheeled" : "sled")}${uses(v, "cart")}</span>` : ""}
      <span class="chip">${v.shelter ? `shelter: ${esc(v.shelter)} · ${place === "shelter" ? "inside" : "outside"}` : "no shelter"}</span>
      ${(conditions || []).map((c) => `<span class="chip condition">${esc(c)}</span>`).join("")}
      ${(v.traits || []).map((t) => `<span class="chip trait">${esc(t)}</span>`).join("")}
    </div>
    ${latest ? `<p class="latest"><span class="when">d${esc(latest.day)} ${esc(latest.clock)}</span> ${esc(latest.detail || latest.action)}</p>` : ""}
    ${renderSpecialEvent(lastShelterProject, v)}
    <section class="v-section" aria-label="Relationships">
      <h3>Relationships</h3>
      <div class="chips">${kin.length ? kin.map(([role, n]) => `<span class="chip">${role} ${VVVillager.label(n, lastVillagers)}</span>`).join("") : `<span class="empty">no relationships yet</span>`}</div>
    </section>
    <section class="v-section" aria-label="Needs">${bars(v)}</section>
    <section class="v-section" aria-label="DNA">
      <h3>DNA</h3>
      <ul class="skills">${(lastDnaDirectives || []).map((directive) => `<li><span>${esc(directive)}</span></li>`).join("") || `<li class="empty">no DNA</li>`}</ul>
      <div class="chips">${Object.entries(v.dna || {}).map(([name, value]) => `<span class="chip">${esc(name)} ${Math.round((value || 0) * 100)}%</span>`).join("")}</div>
    </section>
    ${renderShelterProject(lastShelterProject, v)}
    <section class="v-section" aria-label="Skills">
      <h3>Skills</h3>
      <div class="chips">${skills}</div>
    </section>
    <section class="v-section" aria-label="Carried items">
      <div class="section-head">
        <h3>Carried items</h3>
        <button type="button" class="icon-button inventory-button" data-inventory-open aria-label="Open inventory" title="Open inventory">${ICONS.bag}</button>
      </div>
      <div class="chips">${inventory}</div>
      <p class="weight-line">${kg(v.carried_weight)} / ${kg(v.carry_capacity)} kg carried</p>
    </section>
    <section class="v-section" aria-label="Shelter storage">
      <h3>Shelter storage</h3>
      <p class="weight-line">${v.shelter ? esc(v.shelter) : "no shelter"} · ${kg(v.stored_weight)} / ${kg(v.storage_capacity)} kg stored</p>
      <div class="chips">${storage}</div>
    </section>
    <section class="v-section" aria-label="Highlights">
      <h3>Highlights</h3>
      <div class="chips">${(v.highlights || []).length ? (v.highlights || []).map((h) => `<span class="chip">${esc(h)}</span>`).join("") : `<span class="empty">no highlights yet</span>`}</div>
    </section>
    <section class="v-section" aria-label="Achievements">
      <h3>Achievements</h3>
      ${latestAchievement ? `<p class="achievement">${esc(latestAchievement)}</p>` : `<p class="empty">no achievements yet</p>`}
      ${earlierAchievements.length ? `<div class="chips">${earlierAchievements.map((a) => `<span class="chip">${esc(a)}</span>`).join("")}</div>` : ""}
    </section>`;
}

function renderVillagerNav(count) {
  const single = count < 2;
  return `
    <nav class="villager-nav" aria-label="Villager navigation">
      <button type="button" class="icon-button" data-villager-prev aria-label="Previous villager" title="Previous villager (←)" aria-keyshortcuts="ArrowLeft" ${single ? "disabled" : ""}>${ICONS.prev}</button>
      ${single ? "" : `<span class="villager-count">${villagerIndex + 1} / ${count}</span>`}
      <button type="button" class="icon-button" data-villager-next aria-label="Next villager" title="Next villager (→)" aria-keyshortcuts="ArrowRight" ${single ? "disabled" : ""}>${ICONS.next}</button>
    </nav>`;
}

function renderVillagerCard() {
  const card = $("villager-card");
  if (!card) return;
  const v = lastVillagers[villagerIndex];
  // Events carry the villager's name; with several villagers the action line must
  // follow the selected one instead of the world's newest action.
  const latest = v && lastVillagers.length > 1
    ? latestAction(lastEvents.filter((e) => e.name === v.name))
    : lastLatest;
  // Paging to another villager is not a bar movement: animate only the same one.
  const who = `${villagerIndex}:${v ? v.name : ""}`;
  const sameVillager = card.dataset.villager === who;
  card.dataset.villager = who;
  const prevBars = captureBars(card);
  // The world reports gender only; the sex chip shows it as F/M.
  const census = lastVillagers.length
    ? `<span class="census-inline">${censusChips(lastVillagers).map((c) => `<span class="chip">${esc(c)}</span>`).join("")}</span>`
    : "";
  card.innerHTML = `<div class="villager-card-head"><div class="villager-head-meta"><h2>Villagers</h2>${census}</div>${v ? renderVillagerNav(lastVillagers.length) : ""}</div>${renderVillager(v, latest, lastConditions)}`;
  if (sameVillager) animateBars(card, prevBars);
}

function renderInventory(v, toolMax = lastToolMax) {
  const durability = (v && v.durability) || {};
  const freshness = (v && v.freshness) || {};
  const entries = Object.entries((v && v.inventory) || {}).filter(([, n]) => n > 0)
    .map(([name, n]) => {
      const fresh = freshness[name];
      return { name, badge: n,
        bar: fresh == null ? null : fresh,
        label: fresh == null ? `${name}: ${n}` : `${name}: ${n} (${Math.round(fresh)}% fresh)` };
    });
  const tools = [["axe", v && v.axe], ["boat", v && v.boat], ["spear", v && v.spear],
    ["bow", v && v.bow], ["fishing_rod", v && v.fishing_rod], ["knife", v && v.knife],
    ["hammer", v && v.hammer], ["pickaxe", v && v.pickaxe], ["cart", v && v.cart],
    ["shelter", v && v.shelter]];
  for (const [tool, equipped] of tools) {
    if (!equipped) continue;
    const left = durability[tool];
    const max = tool === "cart" ? CART_MAX[v.cart_type] || CART_MAX.sled : toolMax[tool] || null;
    const bar = left != null && max ? Math.max(0, Math.min(100, (left / max) * 100)) : null;
    const what = tool === "shelter" ? `shelter (${v.shelter})`
      : tool === "cart" ? (v.cart_type === "wheeled" ? "wheeled" : "sled")
      : tool;
    const pct = left != null && max ? Math.round((left / max) * 100) : null;
    entries.push({ name: tool, display: what, bar,
      label: left == null ? what : `${what}: ${Math.round(left)}${max ? `/${max}` : ""} left${pct == null ? "" : ` (${pct}%)`}` });
  }
  if (!entries.length) return `<p class="empty">nothing carried</p>`;
  return entries.map(({ name, display, badge, bar, label }) => `
    <div class="inventory-slot${bar != null ? " tool" : ""}" title="${esc(label)}" aria-label="${esc(label)}">
      ${ITEM_ICONS[display] || ITEM_ICONS[name] || CRATE_ICON}<span class="slot-name">${esc(display || name)}</span>${badge == null ? "" : `<span class="slot-count">${esc(badge)}</span>`}
      ${bar == null ? "" : `<span class="slot-bar${bar <= 25 ? " low" : ""}" aria-hidden="true"><span data-bar="${esc(name)}" style="width:${bar}%"></span></span>`}
    </div>`).join("");
}

function openInventory(v) {
  $("inventory-grid").innerHTML = renderInventory(v);
  const modal = $("inventory-modal");
  if (!modal || modal.open) return;
  modal.showModal();
  // The click that opened it refocuses its button, so move focus into the dialog afterwards.
  setTimeout(() => modal.querySelector("[data-inventory-close]")?.focus(), 0);
}

function openSearch() {
  const modal = $("search-modal");
  if (!modal || modal.open) return;
  modal.showModal();
  setTimeout(() => $("search-input").focus(), 0);
}

function renderResources(resources) {
  if (!resources) return "";
  return Object.entries(resources).map(([key, res]) => {
    const pct = res.cap ? Math.min(100, (res.amount / res.cap) * 100) : 0;
    return `<li><span>${esc(key)}</span>
      <div class="bar"><span data-bar="${esc(key)}" style="width:${pct}%"></span></div>
      <span class="stat-value">${Math.round(res.amount)}</span></li>`;
  }).join("");
}

function recipeLine(id, recipe, pending) {
  const detail = VVToast.recipeDetail(recipe);
  const isSent = pending && VVToast.isSent(id);
  const actions = pending ? `<span class="recipe-actions">
      <button class="icon-button" data-recipe="${esc(id)}" data-decision="approve" aria-label="${isSent ? "Sent" : "Approve"}" title="${isSent ? "Sent" : "Approve"}" ${isSent ? "disabled" : ""}>${ICONS.approve}</button>
      <button class="icon-button" data-recipe="${esc(id)}" data-decision="reject" aria-label="Reject" title="Reject" ${isSent ? "disabled" : ""}>${ICONS.reject}</button>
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


function renderGatherings(gatherings) {
  const available = (gatherings && gatherings.available) || [];
  const planned = gatherings && gatherings.planned;
  const plannedName = gatherings && gatherings.planned_name;
  const rows = available.map((event) => {
    const isPlanned = event.id === planned;
    const label = `${isPlanned ? "Planned" : "Activate"} ${event.name}`;
    return `<li class="${isPlanned ? "planned" : ""}">
      <span class="recipe-name">${esc(event.name)} ${isPlanned ? `<span class="chip">planned</span>` : ""}</span>
      <span class="recipe-need">${esc(event.detail)} · ${esc(event.minutes)} min${event.place ? ` · ${esc(event.place)}` : ""}</span>
      <span class="recipe-actions">
        <button type="button" class="icon-button" data-gathering="${esc(event.id)}" aria-label="${esc(label)}" title="${esc(label)}" ${isPlanned ? `aria-disabled="true"` : ""}>${ICONS.gathering}</button>
      </span>
    </li>`;
  }).join("");
  const plannedOnly = planned && !available.some((event) => event.id === planned)
    ? `<li class="planned">
        <span class="recipe-name">${esc(plannedName || planned)} <span class="chip">planned</span></span>
        <span class="recipe-need">waiting for the leader to hold it</span>
      </li>`
    : "";
  return (rows || plannedOnly) ? `${plannedOnly}${rows}` : `<li class="empty">no gatherings available</li>`;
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
  land: "on open land",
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
  const nowT = liveNowMinutes();
  return current.map((e, i) => {
    // Pre-fix arrival rows carry no actor; the walked-to action logged at the
    // same clock sits right after them (newest first), so borrow its name.
    const paired = e.event === "arrival" ? current[i + 1] : null;
    const actor = e.name || e.villager || (paired && paired.clock === e.clock ? paired.name : null);
    const who = actor ? `<span class="chip">${VVVillager.label(actor, lastVillagers)}</span> ` : "";
    const spare = e.command ? ` ${esc(e.command)}` : "";
    const meters = Math.round(Number(e.distance) || 0);
    const dist = meters >= 1000 ? ` · ${(meters / 1000).toFixed(1)} km` : (meters > 0 ? ` · ${meters} m` : "");
    // An action is logged when it ends: its age starts when it began, so
    // "gathered plants 30 min" reads "~30 minutes ago", not "just now". The
    // duration token is dropped because the age replaces it.
    const minutes = Number(e.minutes) || 0;
    const eventT = (Number(e.day) || 1) * 1440 + clockMinutesOf(e.clock) - minutes;
    // Only actions with a duration get an age: a bare event has no span to
    // describe, so it keeps its clock alone.
    const showAge = nowT != null && window.VVTime && e.clock && minutes > 0;
    let label = e.detail || e.action || e.event || "event";
    if (showAge) label = label.replace(/\s+\d+\s*min\b/, "");
    const age = showAge ? ` <span class="ago">${esc(VVTime.relative(nowT - eventT))}</span>` : "";
    return `<li><span class="when" title="day ${esc(e.day)} ${esc(e.clock)}">${esc(e.clock || "")}</span>
      <span>${who}${esc(label)}${spare}${e.zone && !e.detail ? ` · ${esc(e.zone)}` : ""}${dist}${age}</span></li>`;
  }).join("");
}

// A push carries the whole world, so each card keeps a fingerprint of the
// slice it shows and is rebuilt only when that slice actually changed.
const renderedSlices = {};
// Settings sent but not yet echoed by the village, keyed by setting so rapid
// successive saves do not overwrite each other. Entries expire so a value the
// engine never echoes cannot confirm late on an unrelated poll.
const pendingSettings = new Map();

function renderSpeed(speed) {
  document.querySelectorAll("[data-speed]").forEach((button) => {
    button.setAttribute("aria-pressed", String(Number(button.dataset.speed) === speed));
  });
}

// The engine clock is event-driven: it only moves when an action completes, so
// the header sat still for a whole rest. Anchor it on every payload and tick it
// forward in real time at the engine's speed (1 tick = 1 sim minute); the next
// payload resyncs it.
let clockAnchor = null;
function clockMinutesOf(hhmm) {
  const [h, m] = String(hhmm || "0:0").split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
}
function formatClock(minutes) {
  const day = Math.floor(minutes / 1440);
  const rest = minutes - day * 1440;
  const h = Math.floor(rest / 60), m = Math.floor(rest % 60);
  return { day, text: `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}` };
}
function anchorClock(state) {
  clockAnchor = {
    t: clockMinutesOf(state.clock),
    absDay: Number(state.day) || 0,
    wall: performance.now(),
    speed: Math.max(1, Number(state.speed) || 1),
    ymd: [state.year, state.month, state.day_of_month],
  };
}
function renderSmoothClock() {
  const el = $("clock");
  if (!el || !clockAnchor) return;
  const a = clockAnchor;
  const t = a.t + ((performance.now() - a.wall) / 1000) * a.speed;
  const { day, text } = formatClock(t);
  const [y, mo, d] = a.ymd;
  el.textContent = `year ${y} · month ${mo} · day ${Number(d) + day} ${text}`;
}

// Absolute sim minutes at this instant (day * 1440 + clock + elapsed), minus
// an optional delay. Events are stamped the same way.
function nowMinutes(offset) {
  if (!clockAnchor) return null;
  const a = clockAnchor;
  return (a.absDay || 0) * 1440 + a.t + ((performance.now() - a.wall) / 1000) * a.speed - (offset || 0);
}

// "Now" for relative event times: the same delayed clock the theme follows.
function delayedNowMinutes() {
  return nowMinutes(window.VVReplay ? VVReplay.delay() : 0);
}

// The dashboard still renders live payloads, so its event ages are measured
// against the live clock; switch to delayedNowMinutes once it is replayed.
function liveNowMinutes() {
  return nowMinutes(0);
}
function sliceChanged(key, value) {
  const next = JSON.stringify(value);
  if (renderedSlices[key] === next) return false;
  renderedSlices[key] = next;
  return true;
}

function applyWorld(data) {
    const state = data.state;
    if (data.state_mtime != null) lastStateMtime = data.state_mtime;
    if (state) {
      const latest = latestAction(data.events);
      lastVillagers = villagerList(state);
      lastPlaces = state.places || {};
      restoreSelectedVillager(lastVillagers);
      if (villagerIndex >= lastVillagers.length) villagerIndex = 0;
      lastVillager = lastVillagers[villagerIndex] || null;
      lastLatest = latest;
      lastEvents = data.events || [];
      lastConditions = state.conditions || [];
      lastDnaDirectives = state.dna_directives || [];
      lastShelterProject = state.shelter_project || null;
      lastBrainModels = state.brain_models || {};
      lastBrainStatus = state.brain_status || {};
      lastModelOptions = state.model_options || { decision: [], generative: [] };
      renderModels();
      lastToolMax = { ...(state.tool_durability || {}), ...(state.durability_max || {}) };
      const night = delayedPhase(state) === "night";
      if (sliceChanged("clock", [state.year, state.month, state.day_of_month, state.clock, night])) {
        anchorClock(state);
        renderSmoothClock();
        const dn = $("daynight");
        if (dn) { dn.textContent = night ? "night" : "day"; dn.className = "daynight " + (night ? "night" : "day"); }
      }
      if (sliceChanged("villager", [villagerIndex, lastVillagers, latest, lastConditions, lastDnaDirectives, lastShelterProject, lastPlaces])) {
        renderVillagerCard();
      }
      // Toggles always show the engine's value: an optimistic flip that the
      // village never applied must not stick after the next poll.
      renderToggle("spawn-monthly", "spawn_monthly", state);
      renderToggle("auto-approve", "auto_approve", state);
      renderSpeed(state.speed || 1);
      for (const pending of [...pendingSettings.values()]) {
        if (Date.now() - pending.at > 30000) {
          pendingSettings.delete(pending.key);
        } else if (state[pending.key] === pending.value) {
          const suffix = typeof pending.value === "boolean" ? (pending.value ? ":on" : ":off") : `:${pending.value}`;
          $("control-hint").textContent = `confirmed: ${pending.key}${suffix}`;
          VVToast.show("Settings saved", `${pending.key}${suffix}`);
          pendingSettings.delete(pending.key);
        }
      }
      if (sliceChanged("resources", state.resources)) {
        const resources = $("resources");
        const prevResources = captureBars(resources);
        resources.innerHTML = renderResources(state.resources);
        animateBars(resources, prevResources);
      }
      if (sliceChanged("recipes", [state.recipes, state.pending, state.materials])) {
        $("recipes").innerHTML = renderRecipes(state.recipes, state.pending, state.materials);
      }
      if (sliceChanged("gatherings", state.gatherings)) {
        $("gatherings").innerHTML = renderGatherings(state.gatherings);
      }
      if (sliceChanged("toasts", state.pending)) VVToast.syncPending(state.pending, { onDecide: sendDecision });
      VVToast.syncSick(data.events, data.event_day || state.day);
      if ($("inventory-modal").open && sliceChanged("inventory", [lastVillager, lastToolMax])) {
        const grid = $("inventory-grid");
        const prevInventory = captureBars(grid);
        grid.innerHTML = renderInventory(lastVillager, lastToolMax);
        animateBars(grid, prevInventory);
      }
    }
    if (sliceChanged("temperature", state && state.temperature)) renderTemperature(state);
    const paused = data.last_command === "pause";
    if (sliceChanged("run", paused)) renderRunToggle(paused);
    renderStatus({ paused, fresh: data.fresh, age: data.state_age_seconds });
    if (sliceChanged("events", [data.events, data.event_day, state && state.day])) {
      $("events").innerHTML = renderEvents(data.events, data.event_day || (state && state.day));
    }
    if (sliceChanged("notes", data.notes)) $("notes").innerHTML = renderNotes(data.notes);
    if (state) renderDayNight(state);
}

let lastStateMtime = null;
let lastWorldMeta = { paused: false, fresh: true, age: null };

function renderStatus(meta) {
  if (meta) lastWorldMeta = { ...lastWorldMeta, ...meta };
  const paused = lastWorldMeta.paused;
  let age = lastWorldMeta.age;
  let fresh = lastWorldMeta.fresh;
  // The server age is a snapshot; the state file mtime keeps the pill ageing
  // between pushes, so an idle daemon still turns "live" into "stale".
  if (!paused && lastStateMtime != null) {
    age = Math.max(0, Date.now() / 1000 - lastStateMtime);
    fresh = age < 600;
  }
  const status = $("status");
  status.textContent = paused ? "paused" : (fresh ? "live" : `stale ${age == null ? "?" : Math.round(age)}s`);
  status.className = "status " + (paused ? "paused" : (fresh ? "live" : "stale"));
}

async function poll() {
  const data = await (await fetch("/api/world")).json();
  applyWorld(data);
}

// SSE is the main feed; polling is the fallback. A hidden tab does neither.
let stream = null;
let streamWatchdog = null;
let fallbackTimer = null;
let fallbackDelay = 5000;
let streamRetryAt = 0;

function stopStream() {
  if (stream) { stream.close(); stream = null; }
  if (streamWatchdog) { clearTimeout(streamWatchdog); streamWatchdog = null; }
}

function stopFallback() {
  if (fallbackTimer) { clearTimeout(fallbackTimer); fallbackTimer = null; }
}

function startFallback() {
  stopFallback();
  const tick = async () => {
    fallbackTimer = null;
    if (document.hidden) return;
    // Polling is a stopgap, not a destination: try the stream again periodically.
    if (streamRetryAt && Date.now() >= streamRetryAt) {
      streamRetryAt = 0;
      startStream();
      return;
    }
    try {
      await poll();
      fallbackDelay = 5000;
    } catch (err) {
      $("status").textContent = "offline";
      $("status").className = "status stale";
      fallbackDelay = Math.min(fallbackDelay * 2, 30000);
    }
    if (!document.hidden) fallbackTimer = setTimeout(tick, fallbackDelay);
  };
  tick();
}

// Give the stream a minute to recover before trying it again.
function fallBack() {
  stopStream();
  streamRetryAt = Date.now() + 60000;
  startFallback();
}

function startStream() {
  stopStream();
  stopFallback();
  if (document.hidden) return;
  if (!("EventSource" in window)) { startFallback(); return; }
  stream = new EventSource("/api/stream");
  // The server pings when idle, so a long silence means the connection died
  // without an error event: fall back to polling instead of waiting for a refresh.
  const armWatchdog = (ms) => {
    if (streamWatchdog) clearTimeout(streamWatchdog);
    streamWatchdog = setTimeout(fallBack, ms);
  };
  stream.addEventListener("world", (event) => {
    fallbackDelay = 5000;
    armWatchdog(22000);
    try { applyWorld(JSON.parse(event.data)); } catch (err) { /* keep the last view */ }
  });
  stream.addEventListener("ping", () => armWatchdog(22000));
  stream.onerror = fallBack;
  // Some browsers accept the SSE connection but never deliver its body:
  // if nothing arrives quickly, stop pretending and poll instead.
  armWatchdog(6000);
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) { stopStream(); stopFallback(); }
  else startStream();
});

setInterval(() => { if (!document.hidden) renderStatus(); }, 1000);
setInterval(() => { if (!document.hidden) renderSmoothClock(); }, 250);
if (window.VVToast && window.VVToast.setClockSource) VVToast.setClockSource(liveNowMinutes);
startStream();

// The app's own confirmation dialog, so prompts match the dashboard instead of window.confirm.
function askConfirm({ title = "Confirm", message = "", confirmLabel = "Confirm", danger = false } = {}) {
  const modal = $("confirm-modal");
  if (!modal) return Promise.resolve(window.confirm(message || title));
  $("confirm-title").textContent = title;
  $("confirm-message").textContent = message;
  const ok = $("confirm-ok");
  ok.setAttribute("aria-label", confirmLabel);
  ok.title = confirmLabel;
  ok.classList.toggle("danger", danger);
  modal.returnValue = "";
  if (modal.open) modal.close();
  modal.showModal();
  // Focus the safe action first on destructive prompts.
  setTimeout(() => (danger ? modal.querySelector("[data-confirm-cancel]") : ok).focus(), 0);
  return new Promise((resolve) => {
    modal.addEventListener("close", () => resolve(modal.returnValue === "ok"), { once: true });
  });
}

$("confirm-modal").addEventListener("click", (event) => {
  const modal = event.currentTarget;
  if (event.target.closest("[data-confirm-ok]")) modal.returnValue = "ok";
  else if (event.target === modal || event.target.closest("[data-confirm-cancel]")) modal.returnValue = "cancel";
  else return;
  modal.close();
});

async function sendCommand(command, ask = true) {
  const danger = command === "reset" || command === "stop";
  if (ask && !(await askConfirm({ title: "Send command", message: `Send "${command}" to the village?`, confirmLabel: "Send", danger }))) return false;
  const response = await fetch(`/api/control/${command}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  $("control-hint").textContent = response.ok ? `sent: ${command}` : `failed: ${command}`;
  if (response.ok) {
    const [key, value] = command.split(":");
    if (key === "spawn_monthly" || key === "auto_approve") {
      // The switch keeps showing the engine's value until the village echoes
      // it back; the hint reports when the setting is actually persisted.
      pendingSettings.set(key, { key, value: value === "on", at: Date.now() });
    } else if (key === "speed") {
      pendingSettings.set(key, { key, value: Number(value), at: Date.now() });
    }
  }
  return response.ok;
}

document.querySelectorAll("[data-command]").forEach((button) => {
  button.addEventListener("click", () => sendCommand(button.dataset.command));
});

document.querySelectorAll("[data-speed]").forEach((button) => {
  button.addEventListener("click", () => sendCommand(`speed:${button.dataset.speed}`));
});

$("run-toggle").addEventListener("click", async () => {
  const paused = $("run-toggle").getAttribute("aria-pressed") === "true";
  if (await sendCommand(paused ? "resume" : "pause")) renderRunToggle(!paused);
});

// The same proposal shows in the list and in its toast: a decision marks every
// button for it, so a decided item never stays clickable in the other place.
async function sendDecision(button) {
  if (!button || button.disabled) return;
  const { recipe, decision } = button.dataset;
  if (!(await askConfirm({ title: `${decision} recipe`, message: `${decision} recipe "${recipe}"?`, confirmLabel: decision === "reject" ? "Reject" : "Approve" }))) return;
  VVToast.markSent(recipe, true);
  const response = await fetch(`/api/control/${decision}:${encodeURIComponent(recipe)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  if (!response.ok) {
    VVToast.markSent(recipe, false);
  } else button.closest(".toast")?.remove();
  $("control-hint").textContent = response.ok
    ? `sent: ${decision} ${recipe}`
    : `failed: ${decision} ${recipe}`;
}

$("recipes").addEventListener("click", (event) => sendDecision(event.target.closest("[data-recipe]")));

$("gatherings").addEventListener("click", (event) => {
  const button = event.target.closest("[data-gathering]");
  if (!button || button.getAttribute("aria-disabled") === "true") return;
  sendCommand(`gathering:${button.dataset.gathering}`);
});

document.addEventListener("click", (event) => {
  if (event.target.closest("[data-search-open]")) openSearch();
  if (event.target.closest("[data-inventory-open]")) openInventory(lastVillager);
  const step = event.target.closest("[data-villager-prev], [data-villager-next]");
  if (step) stepVillager(step.hasAttribute("data-villager-next") ? 1 : -1);
  const remove = event.target.closest("[data-villager-remove]");
  if (remove) removeVillager(remove.dataset.villagerRemove);
});

$("inventory-modal").addEventListener("click", (event) => {
  if (event.target === event.currentTarget || event.target.closest("[data-inventory-close]")) {
    event.currentTarget.close();
  }
});

$("search-modal").addEventListener("click", (event) => {
  if (event.target === event.currentTarget || event.target.closest("[data-search-close]")) {
    event.currentTarget.close();
  }
});

async function removeVillager(name) {
  const ok = await askConfirm({
    title: "Remove villager",
    message: `Remove ${name} from the village for good? The grave on the map stays; erase it in the map editor.`,
    confirmLabel: "Remove",
    danger: true,
  });
  // Already confirmed above: sendCommand must not ask a second time.
  if (ok) sendCommand(`remove_villager:${name}`, false);
}

function stepVillager(delta) {
  if (lastVillagers.length < 2) return;
  villagerIndex = (villagerIndex + delta + lastVillagers.length) % lastVillagers.length;
  lastVillager = lastVillagers[villagerIndex];
  if (lastVillager) saveSelectedVillager(lastVillager.name, villagerIndex);
  renderVillagerCard();
}

document.addEventListener("keydown", (event) => {
  const t = event.target;
  const typing = t && (t.isContentEditable || /^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName || ""));
  const modalOpen = ["inventory-modal", "search-modal", "confirm-modal"].some((id) => $(id)?.open);
  if (!typing && !modalOpen && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
    event.preventDefault();
    stepVillager(event.key === "ArrowRight" ? 1 : -1);
    return;
  }
  if (event.key !== "Escape") return;
  for (const id of ["inventory-modal", "search-modal", "confirm-modal"]) {
    const modal = $(id);
    if (modal && modal.open) {
      event.preventDefault();
      if (id === "confirm-modal") modal.returnValue = "cancel";
      modal.close();
    }
  }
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

let _scene, _renderer, _camera, _bg, _sun, _moon, _stars, _mountains, _rain, _fog, _halfWidth = 8, _scale = 1, _phase = null, _weather = null, _tween = null;
const _clouds = [];
const _cloudMats = [];
const _fogDrift = [];
const _weatherLevel = { rain: 0, fog: 0 };
const _weatherTarget = { rain: 0, fog: 0 };
const _bgTex = {};
const _blendTex = { canvas: null, tex: null };

// Four cycles from the reference: dawn, day, dusk (sunset), night.
const SKY = {
  dawn: { top: "#a9cfe3", bottom: "#f8efcc", sun: "#ffd23f", halo: "#ffe89a", cloud: "#ffffff", moon: false, stars: false, mountains: false },
  day: { top: "#4fb4ee", bottom: "#a6e0ff", sun: "#ffd23f", halo: "#fff0a8", cloud: "#ffffff", moon: false, stars: false, mountains: false },
  dusk: { top: "#d9762a", bottom: "#f2a33c", sun: "#e0522a", halo: "#ffb066", cloud: "#f6cb95", moon: false, stars: false, mountains: true },
  night: { top: "#0d1430", bottom: "#1b2650", sun: null, halo: null, cloud: "#121a3d", moon: true, stars: true, mountains: false },
};
const SUN_POS = { dawn: [-4.2, 0.8], day: [4, 2.1], dusk: [2.6, 0.1] };

// Night follows the engine day (day_start 06:00, day_end 18:00), matching
// the map page phase and the live is_night pill; the sky crossfade and the
// shared theme tokens both key off this.
function phaseFor(hour) {
  if (hour < 6 || hour >= 18) return "night";
  if (hour < 8) return "dawn";
  if (hour < 17) return "day";
  return "dusk";
}

// The dashboard theme follows the same delayed replay clock as the map page
// (replay-store.js), so moving between the two pages never flips the palette.
function delayedPhase(state) {
  const t = VVReplay.clockMinutes(state.day, state.clock) - VVReplay.delay();
  return phaseFor((((t % 1440) + 1440) % 1440) / 60);
}

function setPhase(phase) {
  if (document.documentElement.dataset.phase === phase) return;
  document.documentElement.dataset.phase = phase;
  try { localStorage.setItem("vv-phase", phase); } catch (e) { /* private mode */ }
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
  if (_tween) return; // the phase crossfade owns the sun position while it runs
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
    stepSkyTween(performance.now());
    const wrap = _halfWidth + 4;
    for (const cloud of _clouds) {
      cloud.position.x += cloud.userData.speed * 0.01;
      if (cloud.position.x > wrap) cloud.position.x = -wrap;
    }
    for (const puff of _fogDrift) {
      puff.position.x += 0.004;
      if (puff.position.x > wrap + 4) puff.position.x = -wrap - 4;
    }
    stepWeather();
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

function blendGradient(from, to, k) {
  if (!_blendTex.canvas) {
    _blendTex.canvas = document.createElement("canvas");
    _blendTex.canvas.width = 2;
    _blendTex.canvas.height = 256;
  }
  const ctx = _blendTex.canvas.getContext("2d");
  const top = new THREE.Color(from.top).lerp(new THREE.Color(to.top), k).getStyle();
  const bottom = new THREE.Color(from.bottom).lerp(new THREE.Color(to.bottom), k).getStyle();
  const g = ctx.createLinearGradient(0, 0, 0, 256);
  g.addColorStop(0, top);
  g.addColorStop(1, bottom);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 2, 256);
  if (!_blendTex.tex) _blendTex.tex = new THREE.CanvasTexture(_blendTex.canvas);
  else _blendTex.tex.needsUpdate = true;
  return _blendTex.tex;
}

function blendColor(target, a, b, k) {
  target.copy(new THREE.Color(a).lerp(new THREE.Color(b), k));
}

function blendAmount(a, b, k) {
  return (a ? 1 : 0) + ((b ? 1 : 0) - (a ? 1 : 0)) * k;
}

// Applies one frame of the phase crossfade: colors, sun/moon/stars and
// mountain opacity all interpolate, so dawn and sunset ease in instead of snapping.
function stepSkyTween(now) {
  if (!_tween || !_scene) return;
  const raw = Math.min(1, (now - _tween.start) / _tween.dur);
  const k = raw * raw * (3 - 2 * raw);
  const { from, to, fromPhase, toPhase } = _tween;
  _bg.material.map = blendGradient(from, to, k);
  _bg.material.needsUpdate = true;
  blendColor(_sun.children[0].material.color, from.halo || to.halo, to.halo || from.halo, k);
  blendColor(_sun.children[1].material.color, from.sun || to.sun, to.sun || from.sun, k);
  _cloudMats.forEach((m) => blendColor(m.color, from.cloud, to.cloud, k));
  const sun = blendAmount(from.sun, to.sun, k);
  _sun.visible = sun > 0.01;
  _sun.children[0].material.opacity = 0.25 * sun;
  _sun.children[1].material.transparent = true;
  _sun.children[1].material.opacity = sun;
  // The sun slides between phases; a sunless phase (night) fades it in place.
  const fromPos = SUN_POS[fromPhase];
  const toPos = SUN_POS[toPhase];
  if (fromPos && toPos) {
    _sun.position.set(
      (fromPos[0] + (toPos[0] - fromPos[0]) * k) * _scale,
      fromPos[1] + (toPos[1] - fromPos[1]) * k,
      0.1
    );
  }
  const moon = blendAmount(from.moon, to.moon, k);
  _moon.visible = moon > 0.01;
  _moon.material.opacity = moon;
  const stars = blendAmount(from.stars, to.stars, k);
  _stars.visible = stars > 0.01;
  _stars.material.transparent = true;
  _stars.material.opacity = stars;
  const peaks = blendAmount(from.mountains, to.mountains, k);
  _mountains.visible = peaks > 0.01;
  _mountains.children.forEach((m) => { m.material.transparent = true; m.material.opacity = peaks; });
  if (raw >= 1) _tween = null;
}

function applyPhase(phase, fromPhase) {
  const cycle = SKY[phase];
  if (fromPhase && fromPhase !== phase && _renderer) {
    // The crossfade slides the sun and fades the layers instead of snapping.
    _tween = { from: SKY[fromPhase], to: cycle, fromPhase, toPhase: phase, start: performance.now(), dur: 1800 };
    return;
  }
  _tween = null;
  _bg.material.map = gradientTexture(phase);
  _bg.material.needsUpdate = true;
  _sun.visible = Boolean(cycle.sun);
  if (cycle.sun) {
    _sun.children[0].material.color.set(cycle.halo);
    _sun.children[1].material.color.set(cycle.sun);
    _sun.children[0].material.opacity = 0.25;
    _sun.children[1].material.transparent = false;
    _sun.children[1].material.opacity = 1;
    _sun.position.set(SUN_POS[phase][0] * _scale, SUN_POS[phase][1], 0.1);
  }
  _moon.visible = cycle.moon;
  _moon.material.opacity = 1;
  _stars.visible = cycle.stars;
  _stars.material.opacity = 1;
  _mountains.visible = cycle.mountains;
  _mountains.children.forEach((m) => { m.material.opacity = 1; });
  _cloudMats.forEach((material) => material.color.set(cycle.cloud));
}

function applyWeather(weather) {
  _weatherTarget.rain = weather === "rain" ? 1 : 0;
  _weatherTarget.fog = weather === "fog" ? 1 : 0;
  const fogColor = _phase === "night" ? 0x39456b : 0xe3eaf1;
  _fog.children.forEach((puff) => puff.material.color.set(fogColor));
}

// Rain and fog ease in and out instead of popping when the weather changes.
function stepWeather() {
  for (const key of ["rain", "fog"]) {
    const diff = _weatherTarget[key] - _weatherLevel[key];
    _weatherLevel[key] = Math.abs(diff) < 0.005 ? _weatherTarget[key] : _weatherLevel[key] + diff * 0.05;
  }
  _rain.visible = _weatherLevel.rain > 0.005;
  _rain.material.opacity = 0.55 * _weatherLevel.rain;
  _fog.visible = _weatherLevel.fog > 0.005;
  _fog.children.forEach((puff) => { puff.material.opacity = 0.22 * _weatherLevel.fog; });
}

function renderDayNight(state) {
  const phase = delayedPhase(state);
  // The whole dashboard theme follows the same four cycles as the sky,
  // even when WebGL is unavailable and the scene is skipped.
  setPhase(phase);
  initSky();
  if (!_scene) return;
  const weather = weatherFor(state);
  if (phase === _phase && weather === _weather) return;
  const prev = _phase;
  _phase = phase;
  _weather = weather;
  applyPhase(phase, prev);
  applyWeather(weather);
}
initSky();
