"use strict";

// Shared toast notifications for every page: plain notices, sick events and
// pending recipe proposals. A page feeds it the world payload and registers its
// own decision handler, so the dashboard and the map show the same toasts.
const VVToast = (() => {
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
  const ICONS = {
    approve: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.5l3.5 3.5L13 5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    reject: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`,
    close: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>`,
  };
  const toasted = new Set();
  const sent = new Set();
  const sickToasted = new Set();
  let decideHandler = null;

  const container = () => document.getElementById("toasts");

  function isMuted() {
    try {
      if (localStorage.getItem("vv-muted") === "1") return true;
      const v = Number(localStorage.getItem("vv-volume"));
      if (!Number.isNaN(v) && v <= 0) return true;
    } catch (e) { /* storage unavailable */ }
    return false;
  }

  function playSound() {
    if (isMuted()) return;
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.frequency.value = 880;
      gain.gain.value = 0.15;
      osc.start();
      osc.stop(ctx.currentTime + 0.12);
      osc.onended = () => ctx.close();
    } catch (e) {
      // autoplay or unsupported: swallow
    }
  }

  function recipeDetail(recipe) {
    if (recipe.kind === "material") return `found in the ${esc(recipe.zone)}`;
    if (recipe.kind === "shelter") return esc(recipe.detail || "a new shelter blueprint");
    if (recipe.kind === "action" || recipe.kind === "skill") return esc(recipe.detail || recipe.kind);
    const ingredients = Object.entries(recipe.ingredients || {})
      .map(([name, count]) => `${esc(name)} ${esc(count)}`).join(" + ");
    const result = recipe.equipment
      ? esc(recipe.equipment)
      : Object.entries(recipe.output || {}).map(([name, count]) => `${esc(name)} ${esc(count)}`).join(", ");
    return `${ingredients} &rarr; ${result}`;
  }

  const ITEM_USE = {
    meal: "food: restores hunger", wild_food: "food: restores hunger", crop: "food: restores hunger",
    meat: "food: restores hunger", fish: "food: restores hunger",
    salted_meat: "food: preserved with salt, restores hunger", salted_fish: "food: preserved with salt, restores hunger",
    smoked_meat: "food: preserved by smoking, restores hunger", smoked_fish: "food: preserved by smoking, restores hunger",
  };
  function usageHint(recipe) {
    if (recipe.kind === "material") return "material: used when crafting";
    if (recipe.kind === "shelter") return "shelter blueprint: approve to unlock the efficient build";
    if (recipe.kind === "action") return `new action: ${recipe.detail || recipe.action || recipe.name}`;
    if (recipe.kind === "skill") return `unlocks the ${recipe.skill || recipe.name} skill`;
    if (recipe.equipment) return `equips the ${recipe.equipment} tool`;
    return Object.keys(recipe.output || {}).map((name) => ITEM_USE[name] || name).join(", ");
  }

  // A plain, dismissable notice not tied to the pending proposals, so the
  // pending-set cleanup in syncPending leaves it alone.
  function show(title, detail = "") {
    const box = container();
    if (!box) return;
    playSound();
    const toast = document.createElement("div");
    toast.className = "toast";
    toast.innerHTML = `
      <div class="toast-text">
        <div class="toast-title">${esc(title)}</div>
        ${detail ? `<div class="toast-detail">${esc(detail)}</div>` : ""}
      </div>
      <div class="toast-actions">
        <button class="icon-button toast-close" data-toast-close aria-label="Dismiss notification" title="Dismiss notification">${ICONS.close}</button>
      </div>`;
    box.appendChild(toast);
    setTimeout(() => toast.remove(), 20000);
  }

  // Marks every approve/reject button for one proposal (toast and list) as sent.
  function markSent(id, on) {
    if (on) sent.add(id); else sent.delete(id);
    document.querySelectorAll(`[data-recipe="${CSS.escape(id)}"]`).forEach((item) => {
      item.disabled = on;
      const label = on ? "Sent" : (item.dataset.decision === "reject" ? "Reject" : "Approve");
      item.setAttribute("aria-label", label);
      item.title = label;
    });
  }

  function isSent(id) { return sent.has(id); }

  // pending: id -> recipe. opts.onDecide(button) runs the page's confirm+send.
  function syncPending(pending, opts = {}) {
    const box = container();
    if (!box) return;
    if (opts.onDecide) decideHandler = opts.onDecide;
    const live = new Set(Object.keys(pending || {}));
    // A decision lands in state on the next poll: drop the toast and its marks so
    // the same proposal can be toasted again and the UI never shows a decided one.
    box.querySelectorAll(".toast[data-toast]").forEach((toast) => {
      if (!live.has(toast.dataset.toast)) toast.remove();
    });
    for (const id of toasted) if (!live.has(id)) toasted.delete(id);
    for (const id of sent) if (!live.has(id)) sent.delete(id);
    for (const [id, recipe] of Object.entries(pending || {})) {
      if (toasted.has(id)) continue;
      toasted.add(id);
      playSound();
      const toast = document.createElement("div");
      toast.className = "toast";
      toast.dataset.toast = id;
      const hint = usageHint(recipe);
      toast.innerHTML = `
        <div class="toast-text">
          <div class="toast-title">${esc(recipe.name)} <span class="chip">${esc(recipe.kind)}</span></div>
          <div class="toast-detail">${recipeDetail(recipe)}</div>
          ${hint ? `<div class="toast-detail">${esc(hint)}</div>` : ""}
        </div>
        <div class="toast-actions">
          <button class="icon-button" data-recipe="${esc(id)}" data-decision="approve" aria-label="Approve" title="Approve">${ICONS.approve}</button>
          <button class="icon-button" data-recipe="${esc(id)}" data-decision="reject" aria-label="Reject" title="Reject">${ICONS.reject}</button>
          <button class="icon-button toast-close" data-toast-close="${esc(id)}" aria-label="Dismiss notification" title="Dismiss notification">${ICONS.close}</button>
        </div>`;
      box.appendChild(toast);
    }
  }

  let clockSource = null;

  // The page supplies the "now" of its view (the delayed replay on the map and
  // dashboard), so toast times match what is on screen.
  function setClockSource(fn) {
    clockSource = fn;
  }

  function syncSick(events, today) {
    const current = (events || []).filter((e) => e.event === "sick" && (today == null || String(e.day) === String(today)));
    const live = new Set(current.map((e) => [e.name, e.day, e.clock, e.cause, e.sickness].join("|")));
    for (const key of sickToasted) if (!live.has(key)) sickToasted.delete(key);
    const nowT = clockSource ? clockSource() : null;
    for (const e of current) {
      const key = [e.name, e.day, e.clock, e.cause, e.sickness].join("|");
      if (sickToasted.has(key)) continue;
      sickToasted.add(key);
      const readings = [];
      if (e.sickness != null) readings.push(`sickness ${Math.round(Number(e.sickness) || 0)}`);
      if (e.health != null) readings.push(`health ${Math.round(Number(e.health) || 0)}`);
      const [h, m] = String(e.clock || "0:0").split(":").map(Number);
      const eventT = (Number(e.day) || 1) * 1440 + (h || 0) * 60 + (m || 0);
      readings.push(nowT != null && window.VVTime ? VVTime.relative(nowT - eventT) : `day ${e.day} ${e.clock || ""}`.trim());
      show(`${e.name || "A villager"} got sick`, `${e.cause ? `after ${e.cause} - ` : ""}${readings.join(", ")}`);
    }
  }

  document.addEventListener("click", (event) => {
    const close = event.target.closest("[data-toast-close]");
    if (close) {
      close.closest(".toast")?.remove();
      return;
    }
    const button = event.target.closest(".toast [data-recipe]");
    if (button && decideHandler) decideHandler(button);
  });

  return { show, syncPending, syncSick, markSent, isSent, recipeDetail, usageHint, playSound, setClockSource };
})();
