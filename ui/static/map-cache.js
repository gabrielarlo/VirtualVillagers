// Persistent map cache: terrain, zones and assets live in IndexedDB so a reload
// paints immediately and the server only has to refresh what changed.
// Keys: terrain/zones by [x, y], assets by id, meta by key.
window.VVMapCache = (() => {
  const DB_NAME = "vv-map-cache";
  const STORES = ["terrain", "zones", "assets", "meta"];
  let dbPromise = null;

  function openDb() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve, reject) => {
      let req;
      try { req = indexedDB.open(DB_NAME, 1); } catch (err) { reject(err); return; }
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains("terrain")) db.createObjectStore("terrain", { keyPath: ["x", "y"] });
        if (!db.objectStoreNames.contains("zones")) db.createObjectStore("zones", { keyPath: ["x", "y"] });
        if (!db.objectStoreNames.contains("assets")) db.createObjectStore("assets", { keyPath: "id" });
        if (!db.objectStoreNames.contains("meta")) db.createObjectStore("meta", { keyPath: "key" });
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    return dbPromise;
  }

  async function tx(storeName, mode, fn) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const transaction = db.transaction(storeName, mode);
      const store = transaction.objectStore(storeName);
      let result;
      try { result = fn(store); } catch (err) { reject(err); return; }
      transaction.oncomplete = () => resolve(result);
      transaction.onerror = () => reject(transaction.error);
    });
  }

  function request(req) {
    return new Promise((resolve, reject) => {
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  // Cells inside [x0..x1, y0..y1] (array keys sort by x, then y).
  async function loadWindow(x0, y0, x1, y1) {
    try {
      const db = await openDb();
      const range = IDBKeyRange.bound([x0, y0], [x1, y1]);
      const t = db.transaction(["terrain", "zones", "assets"], "readonly");
      const [terrain, zones, assets] = await Promise.all([
        request(t.objectStore("terrain").getAll(range)),
        request(t.objectStore("zones").getAll(range)),
        request(t.objectStore("assets").getAll()),
      ]);
      return { terrain, zones, assets };
    } catch (err) {
      return { terrain: [], zones: [], assets: [] };
    }
  }

  function putRows(storeName, rows) {
    if (!rows.length) return Promise.resolve();
    return tx(storeName, "readwrite", (store) => { for (const row of rows) store.put(row); }).catch(() => {});
  }

  const putTerrain = (rows) => putRows("terrain", rows);
  const putZones = (rows) => putRows("zones", rows);

  function deleteRows(storeName, keys) {
    if (!keys.length) return Promise.resolve();
    return tx(storeName, "readwrite", (store) => { for (const k of keys) store.delete(k); }).catch(() => {});
  }

  const deleteTerrain = (keys) => deleteRows("terrain", keys);
  const deleteZones = (keys) => deleteRows("zones", keys);

  function putAssets(assets) {
    return putRows("assets", assets);
  }

  function deleteAssets(ids) {
    if (!ids.length) return Promise.resolve();
    return tx("assets", "readwrite", (store) => { for (const id of ids) store.delete(id); }).catch(() => {});
  }

  async function getMeta(key) {
    try {
      const db = await openDb();
      const row = await request(db.transaction("meta", "readonly").objectStore("meta").get(key));
      return row ? row.value : null;
    } catch (err) {
      return null;
    }
  }

  function setMeta(key, value) {
    return tx("meta", "readwrite", (store) => store.put({ key, value })).catch(() => {});
  }

  async function clear() {
    try {
      const db = await openDb();
      await Promise.all(STORES.map((name) => new Promise((resolve, reject) => {
        const t = db.transaction(name, "readwrite");
        t.objectStore(name).clear();
        t.oncomplete = resolve;
        t.onerror = () => reject(t.error);
      })));
    } catch (err) {
      // Nothing to clear without IndexedDB.
    }
  }

  return {
    loadWindow, putTerrain, putZones, deleteTerrain, deleteZones,
    putAssets, deleteAssets, getMeta, setMeta, clear,
  };
})();
