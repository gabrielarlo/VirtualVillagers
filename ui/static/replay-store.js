// Delayed map timeline: records map samples from the polls and replays them
// behind the live clock, backed by IndexedDB with an in-memory fallback.
// One sample per poll: { t, day, clock, villagers: [{name, x, y}], ... } where
// t is sim minutes (day * 1440 + hour * 60 + minute).
window.VVReplay = (() => {
  const DB_NAME = "vv-map-timeline";
  const STORE = "samples";
  const KEEP_MINUTES = 180; // purge records older than 3 hours
  const DELAY_MINUTES = 180; // replay runs 2h behind the sim clock
  let dbPromise = null;
  const memory = []; // recent window, sorted by t

  // Replay delay in sim minutes: 2h by default, configurable up to 3h.
  // Shared by the map replay and the dashboard theme so both pages agree.
  function delay() {
    try {
      const v = Number(localStorage.getItem("vv-map-replay-delay"));
      if (Number.isFinite(v) && v > 0) return Math.min(180, Math.max(1, v));
    } catch (err) { /* storage unavailable */ }
    return DELAY_MINUTES;
  }

  function openDb() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve, reject) => {
      let req;
      try { req = indexedDB.open(DB_NAME, 1); } catch (err) { reject(err); return; }
      req.onupgradeneeded = () => { req.result.createObjectStore(STORE, { keyPath: "t" }); };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    return dbPromise;
  }

  async function load(afterT) {
    try {
      const db = await openDb();
      const rows = await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE, "readonly");
        const req = tx.objectStore(STORE).getAll(IDBKeyRange.lowerBound(afterT, true));
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
      memory.length = 0;
      memory.push(...rows.sort((a, b) => a.t - b.t));
    } catch (err) {
      // No IndexedDB (private mode, blocked): keep whatever memory holds.
    }
    return memory;
  }

  async function append(sample) {
    const i = memory.findIndex((s) => s.t >= sample.t);
    if (i >= 0 && memory[i].t === sample.t) memory[i] = sample;
    else memory.splice(i < 0 ? memory.length : i, 0, sample);
    try {
      const db = await openDb();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE, "readwrite");
        tx.objectStore(STORE).put(sample);
        tx.oncomplete = resolve;
        tx.onerror = () => reject(tx.error);
      });
    } catch (err) {
      // Memory fallback is already updated.
    }
    return sample;
  }

  async function prune(beforeT) {
    while (memory.length && memory[0].t < beforeT) memory.shift();
    try {
      const db = await openDb();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE, "readwrite");
        tx.objectStore(STORE).delete(IDBKeyRange.upperBound(beforeT, true));
        tx.oncomplete = resolve;
        tx.onerror = () => reject(tx.error);
      });
    } catch (err) {
      // Nothing to prune outside memory.
    }
  }

  async function clear() {
    memory.length = 0;
    try {
      const db = await openDb();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE, "readwrite");
        tx.objectStore(STORE).clear();
        tx.oncomplete = resolve;
        tx.onerror = () => reject(tx.error);
      });
    } catch (err) {
      // Memory is already cleared.
    }
  }

  function clockMinutes(day, clock) {
    const [h, m] = String(clock || "00:00").split(":").map(Number);
    return (Number(day) || 1) * 1440 + (Number(h) || 0) * 60 + (Number(m) || 0);
  }

  function minutesClock(t) {
    const day = Math.floor(t / 1440);
    const rest = t - day * 1440;
    const h = Math.floor(rest / 60);
    const m = Math.floor(rest % 60);
    return { day, clock: `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}` };
  }

  // The sample at t: villager cells interpolated between the surrounding
  // samples, everything else from the nearest one. Clamped to the stored range.
  const withXY = (list) => (list || []).map((v) => (v.cell ? { ...v, x: v.cell.x, y: v.cell.y } : v));
  function at(t) {
    if (!memory.length) return null;
    // Outside the stored range the requested time is kept (the clock must not
    // jump back), while positions come from the nearest sample.
    if (t <= memory[0].t) return { ...memory[0], t, sampleT: memory[0].t, villagers: withXY(memory[0].villagers) };
    const last = memory[memory.length - 1];
    if (t >= last.t) return { ...last, t, sampleT: last.t, villagers: withXY(last.villagers) };
    let lo = 0, hi = memory.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (memory[mid].t <= t) lo = mid; else hi = mid;
    }
    const a = memory[lo], b = memory[hi];
    const k = (t - a.t) / (b.t - a.t || 1);
    const byName = new Map((b.villagers || []).map((v) => [v.name, v]));
    const villagers = withXY(a.villagers).map((v) => {
      const n = byName.get(v.name);
      if (!n) return v;
      const q = n.cell ? n.cell : n;
      // Take the descriptive fields (terrain, zone, stats) from the nearest
      // sample so the follow panel matches the dot, but interpolate the cell.
      const src = k < 0.5 ? v : { ...v, ...n };
      return { ...src, x: v.x + (q.x - v.x) * k, y: v.y + (q.y - v.y) * k };
    });
    const nearest = k < 0.5 ? a : b;
    return { ...nearest, t, sampleT: nearest.t, villagers };
  }

  return { load, append, prune, clear, at, clockMinutes, minutesClock, delay, samples: () => memory, keep: KEEP_MINUTES };
})();
