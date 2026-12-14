import asyncio
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import map_config
from village_time import calendar, day_of_month, month_of

RUNTIME = Path(os.environ.get("VV_RUNTIME_DIR", "/data"))
STATE = RUNTIME / "state.json"
STATE_DB = RUNTIME / "state.db"
SETTINGS = RUNTIME / "settings.json"
DB = RUNTIME / "memory.db"
MAP_DB = RUNTIME / "map.db"
NOTES = RUNTIME / "notes.txt"
# Commands are queued as one file each so an append can never be overwritten by
# the daemon consuming another command (a lock is not shared across the mount).
CONTROL_DIR = RUNTIME / "control.d"
COMMANDS = {"pause", "resume", "reset", "stop", "spawn_monthly:on", "spawn_monthly:off",
            "auto_approve:on", "auto_approve:off", "speed:1", "speed:2", "speed:3"}
RECIPE_COMMANDS = ("approve:", "reject:")
MODEL_COMMANDS = ("model:decision:", "model:generative:")
MOVE_COMMANDS = ("move_cell:",)
GATHERING_COMMANDS = ("gathering:",)
REMOVE_COMMANDS = ("remove_villager:",)
FRESH_SECONDS = 600
# Same note line as the engine: [day 3 12:40 · boat] text, place optional.
NOTE_LINE = re.compile(r"^\[day (\d+) (\d{2}:\d{2})(?: · ([^\]]+))?\] (.*)$")

STATIC = Path(__file__).parent / "static"


def _static_version() -> str:
    h = hashlib.sha256()
    for path in sorted(STATIC.rglob("*")):
        if path.is_file():
            h.update(path.relative_to(STATIC).as_posix().encode())
            h.update(path.read_bytes())
    return h.hexdigest()[:12]


STATIC_VERSION = _static_version()
# The app version shown in the header. Single source of truth: bump it here.
APP_VERSION = "1.30.5"
app = FastAPI(title="VirtualVillagers")


def valid_command(command: str) -> bool:
    # The control queue is line-based: a command is always one line.
    if "\n" in command or "\r" in command:
        return False
    if command in COMMANDS:
        return True
    if command.startswith(REMOVE_COMMANDS):
        return len(command.split(":", 1)[1].strip()) > 0
    if command.startswith(MOVE_COMMANDS):
        parts = command.split(":")
        return len(parts) == 6 and parts[1] in ("shelter", "farm")
    if command.startswith(MODEL_COMMANDS):
        return len(command.split(":", 2)[2]) > 0
    if command.startswith(GATHERING_COMMANDS):
        return len(command.split(":", 1)[1]) > 0
    return command.startswith(RECIPE_COMMANDS) and len(command.split(":", 1)[1]) > 0


def _state_conn() -> sqlite3.Connection | None:
    if not STATE_DB.exists():
        return None
    try:
        return sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
    except sqlite3.OperationalError:
        return None


def read_state() -> dict | None:
    conn = _state_conn()
    if conn is not None:
        try:
            meta = {k: v for k, v in conn.execute("SELECT key, value FROM meta")}
            world = json.loads(meta.get("world_json") or "{}")
            villagers = [json.loads(r[0]) for r in
                         conn.execute("SELECT data FROM villagers ORDER BY id")]
        except (sqlite3.Error, ValueError):
            conn.close()
            return None
        conn.close()
        data = dict(world)
        time_min = int(meta.get("time_min") or 0)
        data.update({
            "day": time_min // 1440 + 1,
            "clock": f"{(time_min % 1440) // 60:02d}:{time_min % 60:02d}",
            "temperature": float(meta["temperature"]) if meta.get("temperature") else None,
            "weather": meta.get("weather"),
            "conditions": json.loads(meta.get("conditions") or "[]"),
            "villagers": villagers,
            "villager": villagers[int(meta.get("active") or 0)] if villagers else None,
            "active": int(meta.get("active") or 0),
            "leader": json.loads(meta.get("leader") or "null"),
        })
        try:
            settings = json.loads(SETTINGS.read_text())
        except (OSError, ValueError):
            settings = {}
        for key in ("speed", "spawn_monthly", "spawned_month", "auto_approve", "brain_models"):
            if key in settings:
                data[key] = settings[key]
        return data
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return None


def latest_event(events: list[dict]) -> dict | None:
    """Newest event of the current run; None right after a reset."""
    if not events:
        return None
    newest = events[0]
    if newest.get("event") == "command" and newest.get("command") == "reset":
        return None
    return newest


def slim_state(state: dict | None, events: list[dict] | None = None) -> dict | None:
    if not state:
        return None
    day = state.get("day")
    clock = state.get("clock") or "00:00"
    # state.json is snapshotted every few actions, the event log on every action:
    # the newest event is the village's real time.
    live = latest_event(events or [])
    if live and live.get("clock") and live.get("day") is not None:
        day, clock = live["day"], live["clock"]
    try:
        hour = int(clock.split(":")[0])
    except (ValueError, IndexError):
        hour = 0
    cfg = state.get("config") or {}
    day_start = cfg.get("day_start_hour", 6)
    day_end = cfg.get("day_end_hour", 18)
    is_night = hour < day_start or hour >= day_end
    # Not every event carries a temperature (arrival, command), so take the
    # newest one that does, and fall back to the batched snapshot.
    temperature = next(
        (event["temperature"] for event in (events or []) if event.get("temperature") is not None),
        state.get("temperature"),
    )
    weather = next(
        (event["weather"] for event in (events or []) if event.get("weather") is not None),
        state.get("weather"),
    )
    conditions = next(
        (event["conditions"] for event in (events or []) if event.get("conditions") is not None),
        state.get("conditions", []),
    )
    _, year = calendar(day)
    roster = state.get("villagers") or ([state["villager"]] if state.get("villager") else [])
    color_iter = iter(_villager_colors(roster))
    villagers = [{**v, "color": next(color_iter)} if isinstance(v, dict) else v for v in roster]
    active = int(state.get("active") or 0)
    single = villagers[active] if 0 <= active < len(villagers) else state.get("villager")
    return {
        "day": day,
        "clock": clock,
        # Label only: month number (1-12) and day within the month, the calendar keeps names.
        "month": month_of(day),
        "day_of_month": day_of_month(day),
        "year": year,
        "is_night": is_night,
        "temperature": temperature,
        "weather": weather,
        "conditions": conditions,
        "dna_directives": state.get("dna_directives", []),
        "shelter_project": state.get("shelter_project"),
        "known_shelters": state.get("known_shelters", []),
        "brain_models": state.get("brain_models", {}),
        "brain_status": state.get("brain_status", {}),
        "model_options": {
            "decision": ((state.get("config") or {}).get("brain") or {}).get("decision_models", []),
            "generative": ((state.get("config") or {}).get("brain") or {}).get("generative_models", []),
        },
        "villager": single,
        # The roster is optional: old snapshots only carry the single villager.
        "villagers": villagers,
        "spawn_monthly": bool(state.get("spawn_monthly", False)),
        "auto_approve": bool(state.get("auto_approve", False)),
        "speed": min(3, max(1, int(state.get("speed", 1)))),
        "tool_durability": state.get("tool_durability", {}),
        "durability_max": state.get("durability_max", {}),
        "position": state.get("position"),
        "places": state.get("places", {}),
        "visited_places": state.get("visited_places", []),
        "resources": state.get("resources"),
        "recipes": state.get("recipes", {}),
        "pending": state.get("pending", {}),
        "gatherings": state.get("gatherings", {}),
        "materials": state.get("materials", {}),
        "highlights": state.get("highlights", []),
        "achievements": state.get("achievements", state.get("villager", {}).get("achievements", [])),
        "memories": state.get("memories", []),
    }


def iter_lines_backwards(path: Path, chunk: int = 65536):
    """Non-empty lines newest first, read from the end without loading the file."""
    with path.open("rb") as handle:
        handle.seek(0, 2)
        position = handle.tell()
        buffer = b""
        while position > 0:
            step = min(chunk, position)
            position -= step
            handle.seek(position)
            buffer = handle.read(step) + buffer
            lines = buffer.split(b"\n")
            buffer = lines.pop(0) if position > 0 else b""
            for line in reversed(lines):
                if line.strip():
                    yield line.decode(errors="replace")
        if buffer.strip():
            yield buffer.decode(errors="replace")


def newest_event_day() -> int | None:
    conn = _state_conn()
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT day FROM events WHERE day IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return int(row[0]) if row else None
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    for name in ("events.jsonl", "events.jsonl.1"):
        path = RUNTIME / name
        if not path.exists():
            continue
        for line in iter_lines_backwards(path):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("day") is not None:
                return int(event["day"])
    return None


def _dedupe_runs(events: list[dict]) -> list[dict]:
    """Collapse consecutive repeats of the same event.

    A crash/resume replay can append the same action again; one villager
    cannot legitimately perform the identical action twice at the same
    clock back to back, so a run of equal rows is one event.
    """
    result: list[dict] = []
    prev = None
    for event in events:
        key = (event.get("day"), event.get("clock"), event.get("event"),
               event.get("command"), event.get("name") or event.get("villager"),
               event.get("action"), event.get("detail"))
        if key != prev:
            result.append(event)
        prev = key
    return result


def tail_events(limit: int = 50, day: int | None = None) -> list[dict]:
    """Newest events first; with day, stop at the first event of another day."""
    conn = _state_conn()
    if conn is not None:
        try:
            if day is not None:
                rows = conn.execute(
                    "SELECT payload FROM events WHERE day=? ORDER BY id DESC LIMIT ?",
                    (day, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT payload FROM events ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return _dedupe_runs([json.loads(r[0]) for r in rows])
        except (sqlite3.Error, ValueError):
            pass
        finally:
            conn.close()
    events: list[dict] = []
    for name in ("events.jsonl", "events.jsonl.1"):  # newest file first
        path = RUNTIME / name
        if not path.exists():
            continue
        for line in iter_lines_backwards(path):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if day is not None and event.get("day") is not None and event["day"] != day:
                return _dedupe_runs(events)
            events.append(event)
            if len(events) >= limit:
                return _dedupe_runs(events)
    return _dedupe_runs(events)


def _wal(path: Path) -> Path:
    return Path(str(path) + "-wal")


VILLAGER_PALETTE = ["#2563eb", "#c0392b", "#2f5d33", "#a4643a",
                    "#7d3c98", "#b9770e", "#1a5276", "#935116"]
ZONE_DEFAULT_PLACE = {"village": "square", "forest": "clearing",
                      "beach": "sand", "coast": "shore"}
VIEWPORT_MAX = 400


def _map_seed(conn) -> None:
    """Seed the 100x100 land grid once, excluding the totem cell (9999 cells).

    The totem cell (0, 0) has no terrain row: lookups there return None and
    the UI draws its totem marker over the empty cell. Later edits persist.
    """
    row = conn.execute("SELECT value FROM meta WHERE key='seed_done'").fetchone()
    if row:
        # Converge databases seeded before the totem exclusion.
        with conn:
            conn.execute("DELETE FROM map_cells WHERE x=? AND y=?", map_config.TOTEM_CELL)
        return
    rows = [(x, y, "land")
            for x in range(map_config.SEED_MIN, map_config.SEED_MAX + 1)
            for y in range(map_config.SEED_MIN, map_config.SEED_MAX + 1)
            if (x, y) != map_config.TOTEM_CELL]
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO map_cells(x, y, terrain) VALUES (?, ?, ?)", rows)
        conn.execute("INSERT INTO meta(key, value) VALUES ('seed_done', '1')")


def _table_exists(conn, name) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _map_conn():
    MAP_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(MAP_DB)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS map_cells (x INTEGER, y INTEGER, terrain TEXT, "
        "PRIMARY KEY(x, y)) WITHOUT ROWID")
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS drawn_zones (x INTEGER, y INTEGER, template TEXT, "
        "PRIMARY KEY(x, y)) WITHOUT ROWID")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS map_resources (x INTEGER, y INTEGER, kind TEXT, "
        "hidden INTEGER, PRIMARY KEY(x, y, kind)) WITHOUT ROWID")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS map_objects (id INTEGER PRIMARY KEY, kind TEXT, x INTEGER, y INTEGER)")
    _map_seed(conn)
    # One-time migration to drawn zones (idempotent via the meta flag): legacy
    # forest/beach memberships carry over unseeded, village/coast rows drop.
    if not conn.execute("SELECT 1 FROM meta WHERE key='map_v2_done'").fetchone():
        with conn:
            if _table_exists(conn, "zone_cells"):
                conn.execute(
                    "INSERT OR IGNORE INTO drawn_zones(x, y, template) "
                    "SELECT x, y, zone FROM zone_cells WHERE zone IN ('forest', 'beach')")
                conn.execute("DROP TABLE zone_cells")
            if _table_exists(conn, "zone_exclusions"):
                conn.execute("DROP TABLE zone_exclusions")
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('map_v2_done', '1')")
    # One-time thinning of previously fully-seeded forest zones (idempotent
    # via the meta flag, same transaction): drawn forest cells that the old
    # code converted to tree + wild_food revert to land (wild_food deleted)
    # when their deterministic roll is at/above the forest density. Tree
    # cells without a wild_food row (manually painted) are untouched.
    if not conn.execute("SELECT 1 FROM meta WHERE key='map_v3_thin'").fetchone():
        density = map_config.ZONE_TEMPLATES["forest"]["density"]
        with conn:
            rows = conn.execute(
                "SELECT dz.x, dz.y FROM drawn_zones dz "
                "JOIN map_cells mc ON mc.x = dz.x AND mc.y = dz.y "
                "WHERE dz.template = 'forest' AND mc.terrain = 'tree' AND EXISTS "
                "(SELECT 1 FROM map_resources mr WHERE mr.x = dz.x AND mr.y = dz.y "
                "AND mr.kind = 'wild_food')").fetchall()
            for x, y in rows:
                if map_config._zone_roll("forest", x, y) >= density:
                    conn.execute("UPDATE map_cells SET terrain='land' WHERE x=? AND y=?", (x, y))
                    conn.execute(
                        "DELETE FROM map_resources WHERE x=? AND y=? AND kind='wild_food'", (x, y))
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('map_v3_thin', '1')")
    # One-time farm-zone removal (idempotent, historical): rows drawn while
    # farm was not a template drop. Farm is paintable again, but the meta flag
    # keeps this migration from re-running. Seeded crops resources stay: they
    # mark farmable spots villagers can use.
    if not conn.execute("SELECT 1 FROM meta WHERE key='map_v4_farm'").fetchone():
        with conn:
            conn.execute("DELETE FROM drawn_zones WHERE template='farm'")
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('map_v4_farm', '1')")
    # One-time village zone seeding (idempotent): drawn village membership
    # over x/y -10..9 excluding the totem, so the square sits in a visible
    # village zone and the engine knows the village template. Generates
    # nothing (density 0); erasing every village cell later blocks main
    # shelters (see villager.py) and the flag prevents re-seeding.
    if not conn.execute("SELECT 1 FROM meta WHERE key='map_v5_village'").fetchone():
        with conn:
            conn.executemany(
                "INSERT OR IGNORE INTO drawn_zones(x, y, template) VALUES (?, ?, 'village')",
                [(x, y) for x in range(-10, 10) for y in range(-10, 10)
                 if (x, y) != map_config.TOTEM_CELL])
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('map_v5_village', '1')")
    # One-time rotation column for map objects (idempotent): '' is the default
    # orientation, 'h' the swapped (horizontal) footprint of a rotatable asset.
    if not conn.execute("SELECT 1 FROM meta WHERE key='map_v6_rot'").fetchone():
        with conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(map_objects)")}
            if "rot" not in columns:
                conn.execute("ALTER TABLE map_objects ADD COLUMN rot TEXT NOT NULL DEFAULT ''")
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('map_v6_rot', '1')")
    # One-time removal of the old 1x1 "shelter" asset (idempotent via the meta
    # flag, one transaction): the cottage and camping tent kinds replace it.
    # The live DB normally has no shelter rows; the delete is defensive.
    if not conn.execute("SELECT 1 FROM meta WHERE key='map_v7_shelter_kinds'").fetchone():
        with conn:
            conn.execute("DELETE FROM map_objects WHERE kind='shelter'")
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('map_v7_shelter_kinds', '1')")
    # One-time name column and unique grave index (idempotent): a grave is a
    # map object named after the villager, so it is erased in the map editor
    # like any asset and never duplicated.
    if not conn.execute("SELECT 1 FROM meta WHERE key='map_v8_grave'").fetchone():
        with conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(map_objects)")}
            if "name" not in columns:
                conn.execute("ALTER TABLE map_objects ADD COLUMN name TEXT")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS map_objects_grave_name "
                         "ON map_objects(name) WHERE kind='grave'")
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('map_v8_grave', '1')")
    return conn


def _clamp_viewport(x0, y0, x1, y1):
    if x0 > x1:
        x0, x1 = x1, x0
    if y0 > y1:
        y0, y1 = y1, y0
    if x1 - x0 + 1 > VIEWPORT_MAX:
        x1 = x0 + VIEWPORT_MAX - 1
    if y1 - y0 + 1 > VIEWPORT_MAX:
        y1 = y0 + VIEWPORT_MAX - 1
    return x0, y0, x1, y1


def _viewport_cells(conn, bounds):
    x0, y0, x1, y1 = _clamp_viewport(*bounds)
    rows = conn.execute(
        "SELECT x, y, terrain FROM map_cells WHERE x BETWEEN ? AND ? AND y BETWEEN ? AND ? "
        "ORDER BY x, y", (x0, x1, y0, y1)).fetchall()
    return [{"x": x, "y": y, "terrain": t} for x, y, t in rows]


def _asset_cells(rows) -> set:
    cells = set()
    for row in rows:
        w, h = map_config.footprint(row["kind"], row.get("rot") or "")
        for dx in range(w):
            for dy in range(h):
                cells.add((row["x"] + dx, row["y"] + dy))
    return cells


def _all_assets(conn) -> list:
    return [{"id": r[0], "kind": r[1], "x": r[2], "y": r[3], "rot": r[4], "name": r[5]}
            for r in conn.execute(
                "SELECT id, kind, x, y, rot, name FROM map_objects ORDER BY id")]


def _map_meta(conn, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _graves_erased(conn) -> list[str]:
    try:
        return list(json.loads(_map_meta(conn, "graves_erased") or "[]"))
    except ValueError:
        return []


def _sync_graves(conn, display) -> None:
    """Give each dead villager exactly one persistent grave object.

    The grave lives in map_objects, so the map editor erases it like any
    asset; an erased grave's name is remembered and never re-created.
    """
    dead = [v for v in display if v.get("alive") is False]
    with conn:
        erased = _graves_erased(conn)
        if not dead and not erased:
            return
        for name in erased:
            conn.execute("DELETE FROM map_objects WHERE kind='grave' AND name=?", (name,))
        for v in dead:
            if v["name"] in erased:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO map_objects(kind, x, y, name) VALUES ('grave', ?, ?, ?)",
                (v["cell"]["x"], v["cell"]["y"], v["name"]))


def _viewport_assets(conn, bounds) -> list:
    x0, y0, x1, y1 = _clamp_viewport(*bounds)
    out = []
    for row in _all_assets(conn):
        w, h = map_config.footprint(row["kind"], row["rot"])
        if (row["x"] <= x1 and row["x"] + w - 1 >= x0
                and row["y"] <= y1 and row["y"] + h - 1 >= y0):
            out.append({**row, "w": w, "h": h})
    return out


def _viewport_zone_cells(conn, bounds):
    x0, y0, x1, y1 = _clamp_viewport(*bounds)
    rows = conn.execute(
        "SELECT x, y, template FROM drawn_zones WHERE x BETWEEN ? AND ? AND y BETWEEN ? AND ? "
        "ORDER BY x, y", (x0, x1, y0, y1)).fetchall()
    return [{"x": x, "y": y, "template": t} for x, y, t in rows]


def _viewport_resources(conn, bounds):
    x0, y0, x1, y1 = _clamp_viewport(*bounds)
    rows = conn.execute(
        "SELECT x, y, kind FROM map_resources WHERE hidden=0 AND x BETWEEN ? AND ? "
        "AND y BETWEEN ? AND ? ORDER BY x, y, kind", (x0, x1, y0, y1)).fetchall()
    return [{"x": x, "y": y, "kind": k} for x, y, k in rows]


def _stored_terrain(conn, x, y):
    row = conn.execute(
        "SELECT terrain FROM map_cells WHERE x=? AND y=?", (x, y)).fetchone()
    return row[0] if row else None


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _save_map(conn, payload) -> dict:
    """Apply one atomic map save: asset erases, placements, terrain, then zones."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    terrain = payload.get("terrain") or []
    zones = payload.get("zones") or []
    assets = payload.get("assets") or []
    asset_erases = payload.get("asset_erases") or []
    for name, value in (("terrain", terrain), ("zones", zones),
                        ("assets", assets), ("asset_erases", asset_erases)):
        if not isinstance(value, list):
            raise ValueError(f"{name} must be a list")
    if len(terrain) + len(zones) + len(assets) + len(asset_erases) > 10000:
        raise ValueError("save exceeds 10000 entries")

    saved = {"terrain": 0, "zones": 0, "assets": 0}
    terrain_coords = []
    zone_coords = []
    template_terrain_coords = []
    with conn:
        # (1) asset erases; unknown ids silently ignored.
        for asset_id in asset_erases:
            if not _is_int(asset_id):
                continue
            row = conn.execute("SELECT kind, name FROM map_objects WHERE id=?",
                               (asset_id,)).fetchone()
            if row and row[0] == "grave" and row[1]:
                # An erased grave must stay erased: remember its villager.
                erased = _graves_erased(conn)
                if row[1] not in erased:
                    erased.append(row[1])
                    conn.execute(
                        "INSERT INTO meta(key, value) VALUES ('graves_erased', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (json.dumps(erased),))
            conn.execute("DELETE FROM map_objects WHERE id=?", (asset_id,))
        # (2) asset placements, validated against post-delete state and the batch.
        existing_assets = _all_assets(conn)
        occupied = _asset_cells(existing_assets)
        occupied.add(map_config.TOTEM_CELL)
        well_cells = _asset_cells([a for a in existing_assets if a["kind"] == "well"])
        # Drawn Beach zone membership: a boat may sit on a beach-zone cell even
        # when its terrain is land. Read once per save; zones in this same batch
        # are applied later, so save the beach zone first, then the boat.
        beach_zone_cells = set(conn.execute(
            "SELECT x, y FROM drawn_zones WHERE template='beach'").fetchall())
        batch_cells = set()
        for asset in assets:
            if not isinstance(asset, dict):
                raise ValueError("each asset must be an object with kind, x and y")
            kind, x, y = asset.get("kind"), asset.get("x"), asset.get("y")
            rot = asset.get("rot", "")
            if kind not in map_config.ASSETS:
                raise ValueError(f"unknown asset: {kind!r}")
            if not _is_int(x) or not _is_int(y):
                raise ValueError("asset x and y must be integers")
            if rot not in ("", "h") or (
                    rot and not map_config.ASSETS[kind].get("rotatable")):
                raise ValueError(f"invalid rotation for asset: {rot!r}")
            w, h = map_config.footprint(kind, rot)
            cells = {(x + dx, y + dy) for dx in range(w) for dy in range(h)}
            if kind == "boat" and cells & well_cells:
                raise ValueError("boats cannot be placed on a well")
            if cells & occupied or cells & batch_cells:
                raise ValueError("asset footprint overlaps the totem, an asset, or another placement")
            if kind in ("cottage", "camping_tent"):
                # Shelters stand on walkable ground: a sea or river cell is
                # walkable in a boat but is no place to pitch a shelter.
                for cx, cy in cells:
                    cell_terrain = map_config.effective_terrain(_stored_terrain(conn, cx, cy))
                    if not map_config.can_enter(cell_terrain, has_boat=False):
                        raise ValueError("shelters can only be placed on walkable cells")
            if kind == "boat":
                # Boats float or dock: every footprint cell must be a drawn
                # Beach zone cell or beach/water terrain (unplotted cells are
                # sea). Terrain in this same save is applied after assets, so
                # this reads the pre-save DB state.
                for cx, cy in cells:
                    if (cx, cy) in beach_zone_cells:
                        continue
                    cell_terrain = map_config.effective_terrain(_stored_terrain(conn, cx, cy))
                    if cell_terrain not in map_config.BOAT_TERRAINS:
                        raise ValueError("boats can only be placed on beach, beach zones or water")
            if kind == "well":
                well_cells |= cells
            batch_cells |= cells
        for asset in assets:
            conn.execute("INSERT INTO map_objects(kind, x, y, rot) VALUES (?, ?, ?, ?)",
                         (asset["kind"], asset["x"], asset["y"], asset.get("rot", "")))
            saved["assets"] += 1
        asset_cells = _asset_cells(_all_assets(conn))
        # (3) terrain upserts; totem and asset cells skipped silently.
        # Only `land` may overwrite anything: sand/beach/dirt/water/tree keep a
        # prior-terrain allow list (same sets as the client); sea stays the
        # reset-to-water brush. Ineligible cells are skipped (not counted).
        # Prior terrain is the working terrain (DB, then earlier batch
        # entries); unplotted defaults to sea and is ineligible.
        paint_allowed_prior = {
            "sand": {"land", "sand", "beach", "dirt"},
            "beach": {"land", "sand", "beach", "dirt"},
            "dirt": {"land", "sand", "beach", "dirt"},
            "fresh_water": {"land", "sand", "beach", "dirt", "fresh_water", "river"},
            "river": {"land", "sand", "beach", "dirt", "fresh_water", "river"},
            "tree": {"land", "sand", "beach", "dirt", "tree"},
        }
        working_terrain = {}
        for cell in terrain:
            if not isinstance(cell, dict):
                raise ValueError("each terrain cell must be an object with x, y and terrain")
            x, y, name = cell.get("x"), cell.get("y"), cell.get("terrain")
            if not _is_int(x) or not _is_int(y):
                raise ValueError("cell x and y must be integers")
            if name not in map_config.TERRAIN:
                raise ValueError(f"unknown terrain: {name!r}")
            terrain_coords.append((x, y))
            if (x, y) == map_config.TOTEM_CELL or (x, y) in asset_cells:
                continue
            if (x, y) not in working_terrain:
                working_terrain[(x, y)] = _stored_terrain(conn, x, y)
            if name in paint_allowed_prior and working_terrain[(x, y)] not in paint_allowed_prior[name]:
                continue
            conn.execute(
                "INSERT INTO map_cells(x, y, terrain) VALUES (?, ?, ?) "
                "ON CONFLICT(x, y) DO UPDATE SET terrain=excluded.terrain", (x, y, name))
            if name == "land":
                # Land is bare ground: painting it clears the cell's tree and
                # every resource marker (wild_food, mineral, crops, shellfish...).
                conn.execute("DELETE FROM map_resources WHERE x=? AND y=?", (x, y))
            working_terrain[(x, y)] = name
            saved["terrain"] += 1
        # (4) zones: erase removes membership only (terrain/resources persist
        # as world state); paint needs land-family effective terrain and
        # generates terrain/resources on a deterministic subset of cells.
        land_family = {"land", "sand", "beach", "dirt", "fresh_water"}
        for entry in zones:
            if not isinstance(entry, dict):
                raise ValueError("each zone entry must be an object with x, y, template and erase")
            x, y = entry.get("x"), entry.get("y")
            template = entry.get("template")
            erase = entry.get("erase", False)
            if not _is_int(x) or not _is_int(y):
                raise ValueError("zone x and y must be integers")
            if not isinstance(erase, bool):
                raise ValueError("erase must be true or false")
            if template is not None and template not in map_config.ZONE_TEMPLATES:
                raise ValueError(f"unknown zone template: {template!r}")
            water_type = entry.get("water_type")
            if water_type is not None and (not isinstance(water_type, str)
                                           or water_type not in map_config.WATER_TYPES):
                raise ValueError(f"unknown water type: {water_type!r}")
            zone_coords.append((x, y))
            if erase:
                # Erasing a zone removes only the drawn membership; seeded
                # terrain/resources remain (remove by painting terrain over).
                conn.execute("DELETE FROM drawn_zones WHERE x=? AND y=?", (x, y))
                saved["zones"] += 1
                continue
            if template is None:
                raise ValueError("template is required when erase is false")
            if (x, y) == map_config.TOTEM_CELL or (x, y) in asset_cells:
                continue
            effective = _stored_terrain(conn, x, y)
            if effective not in land_family:
                continue  # sea/unplotted/tree/river: skipped silently
            info = map_config.ZONE_TEMPLATES[template]
            # A water zone generates the terrain and resources of its water
            # type (fresh by default); other templates ignore water_type.
            terrain, resources, density = info.get("terrain"), info["resources"], info["density"]
            if template == "water":
                wt = map_config.WATER_TYPES[water_type or "fresh"]
                terrain, resources, density = wt["terrain"], wt["resources"], wt["density"]
            # Template switch keeps the previous template's seeded
            # terrain/resources as world state; no cleanup.
            conn.execute(
                "INSERT INTO drawn_zones(x, y, template) VALUES (?, ?, ?) "
                "ON CONFLICT(x, y) DO UPDATE SET template=excluded.template", (x, y, template))
            if map_config._zone_roll(template, x, y) < density:
                if terrain is not None:
                    conn.execute(
                        "INSERT INTO map_cells(x, y, terrain) VALUES (?, ?, ?) "
                        "ON CONFLICT(x, y) DO UPDATE SET terrain=excluded.terrain",
                        (x, y, terrain))
                    template_terrain_coords.append((x, y))
                    saved["terrain"] += 1
                if map_config._zone_roll(template, x, y, "resource") < info.get("resource_density", 1.0):
                    hidden = 1 if info.get("hidden") else 0
                    for kind in resources:
                        conn.execute(
                            "INSERT OR REPLACE INTO map_resources(x, y, kind, hidden) VALUES (?, ?, ?, ?)",
                            (x, y, kind, hidden))
            saved["zones"] += 1

    def authoritative(coords, table, column):
        out, seen = [], set()
        for pair in coords:
            if pair in seen:
                continue
            seen.add(pair)
            row = conn.execute(
                f"SELECT x, y, {column} FROM {table} WHERE x=? AND y=?", pair).fetchone()
            if row:
                key = "terrain" if table == "map_cells" else "template"
                out.append({"x": row[0], "y": row[1], key: row[2]})
        return out

    return {
        "ok": True,
        "saved": saved,
        "cells": authoritative(terrain_coords + template_terrain_coords, "map_cells", "terrain"),
        "zone_cells": authoritative(zone_coords, "drawn_zones", "template"),
        "assets": _all_assets(conn),
    }


def _hsl_hex(hue, saturation, lightness) -> str:
    import colorsys
    r, g, b = colorsys.hls_to_rgb((hue % 360) / 360, lightness, saturation)
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


def _stable_color(identity, index, used=()) -> str:
    """Colour from villager identity, stable across roster reorders.

    Collisions with already-assigned colours (``used``) probe onward:
    remaining palette slots first, then generated hues stepping by the
    golden angle, so no two villagers in one roster share a colour.
    """
    used = set(used)
    if identity is None or identity == "":
        base = index
    else:
        digest = hashlib.sha256(str(identity).encode()).hexdigest()
        base = int(digest[:8], 16)
    size = len(VILLAGER_PALETTE)
    for probe in range(size):
        candidate = VILLAGER_PALETTE[(base + probe) % size]
        if candidate not in used:
            return candidate
    for probe in range(720):
        candidate = _hsl_hex(base + probe * 137.508, 0.65, 0.45)
        if candidate not in used:
            return candidate
    return _hsl_hex(base, 0.65, 0.45)


def _villager_colors(roster) -> list:
    """One unique colour per dict villager, in roster order (map and dashboard share this)."""
    used = set()
    colors = []
    for index, villager in enumerate(roster or []):
        if not isinstance(villager, dict):
            continue
        identity = villager.get("id")
        if identity is None or identity == "":
            identity = villager.get("name")
        color = _stable_color(identity, index, used)
        used.add(color)
        colors.append(color)
    return colors


_BOAT_OFFSETS = [(1, 0), (0, 1), (-1, 0), (0, -1),
                 (1, 1), (1, -1), (-1, 1), (-1, -1),
                 (2, 0), (0, 2), (-2, 0), (0, -2),
                 (2, 1), (1, 2), (-2, 1), (-1, 2),
                 (2, -1), (1, -2), (-2, -1), (-1, -2)]


def _map_objects(roster, villagers=None, assets=None):
    """Villager-tied objects grouped by cell: shelters may share owners.

    Each object carries its map footprint; shelters take it from their variant
    (at least 1x2) and can be rotated by the map view. A villager with a built
    boat gets a 1x2 attached boat object beside its display cell when a free
    spot exists (display only: the boat is not stored as a map asset).
    """
    grouped = {}
    order = []
    for villager in roster or []:
        if not isinstance(villager, dict):
            continue
        name = villager.get("name")
        if not name:
            continue
        for kind, attr in (("shelter", "shelter_cell"), ("farm", "farm_cell")):
            cell = villager.get(attr)
            if cell is None:
                continue
            try:
                x, y = int(cell[0]), int(cell[1])
            except (TypeError, ValueError, IndexError, KeyError):
                continue
            key = (kind, x, y)
            if key not in grouped:
                variant = villager.get("shelter") if kind == "shelter" else None
                w, h = (map_config.shelter_footprint(variant) if kind == "shelter"
                        else (1, 1))
                grouped[key] = {"kind": kind, "x": x, "y": y, "w": w, "h": h,
                                "owners": []}
                if variant:
                    grouped[key]["variant"] = variant
                order.append(key)
            elif kind == "shelter" and villager.get("shelter") \
                    and not grouped[key].get("variant"):
                # A helper listed first has no shelter of its own; take the
                # variant (and footprint) from the occupant who built it.
                variant = villager["shelter"]
                grouped[key]["variant"] = variant
                grouped[key]["w"], grouped[key]["h"] = \
                    map_config.shelter_footprint(variant)
            if name not in grouped[key]["owners"]:
                grouped[key]["owners"].append(name)
    objects = [grouped[key] for key in order]

    # A plotted shelter asset (a cottage) is a real shelter object with no
    # owner, drawn once (the map UI skips it in the asset layer). It stays in
    # map_objects so it can be erased by id and blocks its footprint.
    for row in assets or []:
        kind = row.get("kind") if isinstance(row, dict) else None
        if not (map_config.ASSETS.get(kind) or {}).get("shelter"):
            continue
        x, y = row.get("x"), row.get("y")
        if not isinstance(x, int) or not isinstance(y, int):
            continue
        key = ("shelter", x, y)
        if key in grouped:
            continue
        w, h = map_config.footprint(kind, row.get("rot") or "")
        grouped[key] = {"kind": "shelter", "x": x, "y": y, "w": w, "h": h,
                        "owners": [], "variant": kind}
        order.append(key)
        objects.append(grouped[key])

    cells = {}
    for entry in villagers or []:
        cell = entry.get("cell") if isinstance(entry, dict) else None
        if not entry.get("name") or not isinstance(cell, dict):
            continue
        try:
            cells[entry["name"]] = (int(cell["x"]), int(cell["y"]))
        except (KeyError, TypeError, ValueError):
            continue
    if not cells:
        return objects

    occupied = {map_config.TOTEM_CELL, *cells.values()}
    for row in assets or []:
        if not isinstance(row, dict) or not isinstance(row.get("x"), int) or not isinstance(row.get("y"), int):
            continue
        w, h = map_config.footprint(row.get("kind"), row.get("rot") or "")
        occupied.update((row["x"] + dx, row["y"] + dy) for dx in range(w) for dy in range(h))
    for obj in objects:
        w, h = max(1, obj.get("w", 1)), max(1, obj.get("h", 1))
        occupied.update((obj["x"] + dx, obj["y"] + dy) for dx in range(w) for dy in range(h))

    for villager in roster or []:
        if not isinstance(villager, dict):
            continue
        name = villager.get("name")
        if not villager.get("boat") or name not in cells:
            continue
        vx, vy = cells[name]
        placed = None
        for dx, dy in _BOAT_OFFSETS:
            for rot in ("", "h"):
                w, h = map_config.footprint("boat", rot)
                ox, oy = vx + dx, vy + dy
                boat_cells = {(ox + i, oy + j) for i in range(w) for j in range(h)}
                if boat_cells & occupied:
                    continue
                if any(not (map_config.SEED_MIN <= x <= map_config.SEED_MAX
                            and map_config.SEED_MIN <= y <= map_config.SEED_MAX)
                       for x, y in boat_cells):
                    continue
                nx = min(max(vx, ox), ox + w - 1)
                ny = min(max(vy, oy), oy + h - 1)
                if max(abs(vx - nx), abs(vy - ny)) != 1:
                    continue
                placed = (ox, oy, w, h, rot, boat_cells)
                break
            if placed:
                break
        if not placed:
            continue
        ox, oy, w, h, rot, boat_cells = placed
        occupied |= boat_cells
        objects.append({"kind": "boat", "x": ox, "y": oy, "w": w, "h": h,
                        "rot": rot, "owners": [name], "attached": True})
    return objects


def _shelter_site_object(project, roster=()):
    """The in-progress shelter as a map object: a dashed footprint with its progress.

    The finished shelter is drawn from ``shelter_cell``; until then the project
    anchor is the only known site, so the map shows it as a site marker.
    """
    if not isinstance(project, dict):
        return None
    anchor = project.get("anchor")
    try:
        x, y = int(anchor[0]), int(anchor[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    w, h = map_config.shelter_footprint(project.get("variant"))
    if project.get("phase") == "gather":
        # Same measure as the villager card: the lead's carried materials.
        lead = next((v for v in roster or () if v.get("name") == project.get("lead")), {})
        inventory = (lead or {}).get("inventory") or {}
        need = project.get("need") or {}
        have = sum(min(inventory.get(item, 0), count) for item, count in need.items())
        percent = max(0, min(100, round(have * 100 / (sum(need.values()) or 1))))
    else:
        total = project.get("total_min") or 0
        progress = project.get("progress_min") or 0
        percent = max(0, min(100, round(progress * 100 / total))) if total else 0
    return {"kind": "shelter_site", "x": x, "y": y, "w": w, "h": h,
            "variant": project.get("variant"), "phase": project.get("phase"),
            "progress": percent,
            "owners": [project["lead"]] if project.get("lead") else []}


def _villager_identity(villager, index) -> str:
    identity = villager.get("id")
    if identity is None or identity == "":
        identity = villager.get("name")
    if identity is None or identity == "":
        identity = f"index-{index}"
    return str(identity)


def _selection_hash(identity, period) -> int:
    """Deterministic 32-bit pick from a villager identity and one period."""
    return int(hashlib.sha256(f"{identity}:{period}".encode()).hexdigest()[:8], 16)


def _zone_template_pool(conn, cache, template):
    """Ordered (x, y, terrain) cells of one drawn template, cached per request."""
    if template not in cache:
        try:
            rows = conn.execute(
                "SELECT dz.x, dz.y, mc.terrain FROM drawn_zones dz "
                "LEFT JOIN map_cells mc ON mc.x = dz.x AND mc.y = dz.y "
                "WHERE dz.template = ? ORDER BY dz.x, dz.y", (template,)).fetchall()
            cache[template] = [(x, y, terrain) for x, y, terrain in rows]
        except Exception:
            cache[template] = []
    return cache[template]


def _villager_display_cells(conn, terrain_cache):
    """Roster-order display cells: villagers pick a stable cell at their place.

    The cell is keyed to the villager's location (``period`` = ``zone:place``),
    so it only changes when the villager actually moves; a resting or working
    villager does not jump to another cell as the clock advances. The pick
    respects walkability (boat for sea/river), the totem, asset footprints and
    earlier villagers' cells. With no drawn zone or no walkable cell in it, a
    location-rotated spiral around the place cell is used instead. The pool is
    one query per template per request; add LIMIT/OFFSET if a huge zone is slow.
    """
    state = read_state() or {}
    roster = state.get("villagers") or (
        [state["villager"]] if state.get("villager") else [])
    occupied = set()
    asset_cells = _asset_cells(_all_assets(conn))
    colors = iter(_villager_colors(roster))
    template_pools = {}
    spiral_cache = {}
    out = []
    for index, villager in enumerate(roster):
        if not isinstance(villager, dict):
            continue
        place = villager.get("place")
        if place not in map_config.PLACE_CELLS:
            place = ZONE_DEFAULT_PLACE.get(villager.get("zone") or "", "square")
        cx, cy = map_config.PLACE_CELLS[place]
        # The abstract shelter place sits at the village square; draw the
        # villager at the shelter they actually live in instead.
        at_shelter = False
        shelter_cell = villager.get("shelter_cell")
        if place == "shelter" and isinstance(shelter_cell, (list, tuple)) \
                and len(shelter_cell) == 2:
            try:
                cx, cy = int(shelter_cell[0]), int(shelter_cell[1])
                at_shelter = True
            except (TypeError, ValueError):
                pass
        # The engine owns the effective-boat truth (built boat or a plotted one
        # nearby); older states only carry the built-boat attribute.
        boat_access = bool(villager.get("boat_access", villager.get("boat")))
        identity = _villager_identity(villager, index)
        # Key the cell to the location, not the clock: resting must not relocate.
        period = f"{villager.get('zone') or ''}:{place}"
        if at_shelter:
            period += f":{cx},{cy}"
        digest = _selection_hash(identity, period)
        zone_template = map_config.ZONE_TEMPLATE_FOR_ENGINE_ZONE.get(
            villager.get("zone") or "", "village")
        template = map_config.PLACE_TEMPLATE.get(place) or zone_template
        pool = _zone_template_pool(conn, template_pools, template)
        if not pool and template != zone_template:
            # A place with no drawn counterpart of its own keeps the zone pool.
            template = zone_template
            pool = _zone_template_pool(conn, template_pools, template)

        def terrain_of(cell):
            if cell not in terrain_cache:
                row = conn.execute(
                    "SELECT terrain FROM map_cells WHERE x=? AND y=?", cell).fetchone()
                terrain_cache[cell] = row[0] if row else None
            return map_config.effective_terrain(terrain_cache[cell])

        def walkable_at(cell, has_boat=boat_access):
            if cell in asset_cells:
                return False
            return map_config.can_enter(terrain_of(cell), has_boat=has_boat)

        def land_at(cell):
            return boat_access or terrain_of(cell) != "sea"

        cell = None
        candidates = [] if at_shelter else [
            (x, y) for x, y, terrain in pool
            if (x, y) != map_config.TOTEM_CELL
            and (x, y) not in asset_cells
            and (x, y) not in occupied
            and map_config.can_enter(terrain, has_boat=boat_access)
        ]
        if candidates:
            cell = candidates[digest % len(candidates)]
        if at_shelter and cell is None:
            cell = map_config.find_display_cell(cx, cy, occupied, walkable_at, land_at)
        if cell is None:
            # Rotate the spiral by the location hash so each place gets its own cell.
            spiral = spiral_cache.get(place)
            if spiral is None:
                spiral = list(map_config.spiral_cells(cx, cy, map_config.DISPLAY_RADIUS))
                spiral_cache[place] = spiral
            start = digest % len(spiral)
            for offset in range(len(spiral)):
                candidate = spiral[(start + offset) % len(spiral)]
                if candidate == map_config.TOTEM_CELL or candidate in occupied:
                    continue
                if walkable_at(candidate):
                    cell = candidate
                    break
            if cell is None:
                cell = map_config.find_display_cell(cx, cy, occupied, walkable_at, land_at)
        occupied.add(cell)
        terrain_of(cell)
        try:
            zone_row = conn.execute(
                "SELECT template FROM drawn_zones WHERE x=? AND y=?", cell).fetchone()
            cell_template = zone_row[0] if zone_row else None
        except Exception:
            cell_template = None
        name = villager.get("name") or f"villager {index + 1}"
        color = next(colors)
        entry = {
            "name": name,
            "cell": {"x": cell[0], "y": cell[1]},
            "color": color,
            "place": place,
            "boat": bool(villager.get("boat")),
            "boat_access": boat_access,
            "terrain": map_config.effective_terrain(terrain_cache.get(cell)),
            "template": cell_template,
            "period": period,
            "alive": bool(villager.get("alive", True)),
        }
        if villager.get("zone") is not None:
            entry["engine_zone"] = villager.get("zone")
        needs = villager.get("needs") if isinstance(villager.get("needs"), dict) else {}
        for field in ("health", "hunger", "thirst", "energy"):
            value = villager.get(field, needs.get(field))
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                entry[field] = round(value)
        out.append(entry)
    return out


def _lit_fires(state: dict | None) -> list[dict]:
    """Fires still burning, at the cell of the place where they were made.

    Each entry carries the minutes left and a 0..1 fraction so the map can dim
    a fire as it burns out; an expired fire is not returned at all.
    """
    if not state:
        return []
    day = int(state.get("day") or 1)
    try:
        hour, minute = (int(part) for part in (state.get("clock") or "00:00").split(":"))
    except (TypeError, ValueError):
        hour, minute = 0, 0
    time_min = (day - 1) * 1440 + hour * 60 + minute
    total = int(((state.get("config") or {}).get("fire") or {}).get("minutes", 240)) or 240
    roster = state.get("villagers") or (
        [state["villager"]] if state.get("villager") else [])
    fires = []
    for villager in roster:
        if not isinstance(villager, dict):
            continue
        until = int(villager.get("fire_until") or 0)
        if not villager.get("fire_zone") or until <= time_min:
            continue
        place = villager.get("fire_place") or villager.get("place")
        cell = map_config.PLACE_CELLS.get(place)
        if not cell:
            continue
        remaining = until - time_min
        fires.append({
            "x": cell[0], "y": cell[1], "place": place, "name": villager.get("name"),
            "remaining": remaining, "total": total,
            "fraction": max(0.0, min(1.0, remaining / total)),
        })
    return fires


def world_etag() -> str:
    """Fingerprint of the runtime stores the dashboard reads."""
    parts = []
    for path in (STATE_DB, _wal(STATE_DB), DB, _wal(DB), SETTINGS, MAP_DB, _wal(MAP_DB),
                 STATE, RUNTIME / "events.jsonl", RUNTIME / "events.jsonl.1", NOTES):
        try:
            stat = path.stat()
            parts.append(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}")
        except OSError:
            parts.append(f"{path.name}:-")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


def parse_notes(lines: list[str]) -> list[dict]:
    """Note lines with their place, oldest first; plain lines count as village notes."""
    notes = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        match = NOTE_LINE.match(line)
        if match:
            day, clock, place, text = match.groups()
            notes.append({"day": int(day), "clock": clock, "place": place or "village", "text": text})
        else:
            notes.append({"day": None, "clock": "", "place": "village", "text": line})
    return notes


def read_notes() -> list[dict]:
    conn = _state_conn()
    if conn is not None:
        try:
            return [{"day": day, "clock": clock or "", "place": place or "village", "text": text}
                    for day, clock, place, text in
                    conn.execute("SELECT day, clock, place, text FROM notes ORDER BY id")]
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    try:
        return parse_notes(NOTES.read_text().splitlines())
    except OSError:
        return []


def fts_query(query: str) -> str:
    terms = [term for term in query.split() if term]
    return " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)


def last_command() -> str | None:
    """The newest control command, even when it is older than today's events."""
    conn = _state_conn()
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT command FROM events WHERE event='command' AND command IS NOT NULL "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return row[0] if row else None
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    for name in ("events.jsonl", "events.jsonl.1"):
        path = RUNTIME / name
        if not path.exists():
            continue
        for line in iter_lines_backwards(path):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") == "command":
                return event.get("command")
    return None


def _add_villager_terrain(state: dict | None) -> dict | None:
    """Attach the terrain at each villager's place cell, for the location chip.

    Reads map.db read-only and only when it exists, so a missing map never
    creates a file or breaks the dashboard; terrain stays None then.
    """
    if not state or not MAP_DB.exists():
        return state
    try:
        conn = sqlite3.connect(f"file:{MAP_DB}?mode=ro", uri=True)
    except sqlite3.Error:
        return state
    try:
        cache = {}
        for villager in state.get("villagers") or []:
            if not isinstance(villager, dict):
                continue
            place = villager.get("place")
            if place not in cache:
                cell = map_config.PLACE_CELLS.get(place)
                # Unplotted cells stay None (unknown), not the sea default, so the
                # chip falls back to the place name instead of showing "village · sea".
                cache[place] = _stored_terrain(conn, *cell) if cell else None
            villager["terrain"] = cache[place]
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return state


def world_payload() -> dict:
    raw = read_state()
    event_day = newest_event_day()
    day = event_day if event_day is not None else (raw or {}).get("day")
    events = tail_events(day=day)
    state = _add_villager_terrain(slim_state(raw, events))
    age = mtime = None
    stamps = [p.stat().st_mtime for p in (STATE_DB, _wal(STATE_DB), SETTINGS, STATE) if p.exists()]
    if stamps:
        mtime = max(stamps)
        age = round(time.time() - mtime, 1)
    return {
        "state": state,
        "events": events,
        "event_day": day,
        "notes": read_notes(),
        "state_age_seconds": age,
        "state_mtime": mtime,
        "fresh": age is not None and age < FRESH_SECONDS,
        "last_command": last_command(),
    }


@app.get("/api/world")
def world(request: Request):
    etag = world_etag()
    if request.headers.get("if-none-match") == f'"{etag}"':
        return Response(status_code=304, headers={"ETag": f'"{etag}"'})
    response = JSONResponse(world_payload())
    response.headers["ETag"] = f'"{etag}"'
    return response


@app.get("/api/stream")
async def stream():
    """Push the world payload whenever the runtime files change."""
    async def events():
        # The server cancels this generator when the client disconnects, so no
        # is_disconnected() await here: that call blocks once the body is consumed.
        last = None  # None forces an immediate first push on connect
        idle = 0.0
        while True:
            etag = world_etag()
            if etag != last:
                last = etag
                idle = 0.0
                yield f"event: world\ndata: {json.dumps(world_payload())}\n\n"
            else:
                idle += 0.5
                if idle >= 15:
                    idle = 0.0
                    # A named event, not a comment: the client re-arms its
                    # watchdog on it and can tell a live stream from a dead one.
                    yield "event: ping\ndata: {}\n\n"
            await asyncio.sleep(0.5)
    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---- map event stream ------------------------------------------------------
# /api/map/stream pushes coordinate rows and villager cells instead of the
# client polling. Events live in a bounded in-memory log (3 days) so a dropped
# connection can resume from Last-Event-ID; the client persists that id.

MAP_EVENT_RETENTION = 3 * 24 * 3600
MAP_VILLAGER_EVENTS = 200  # villager events are periodic state, not deltas
_map_events: list[tuple[int, float, str, dict]] = []
_map_event_id = 0
_map_watch_task = None
_map_marks = {"map": None, "state": None}
_map_known = {"cells": {}, "zones": {}, "assets": {}}


def _publish_map_event(event: str, payload: dict) -> None:
    global _map_event_id
    _map_event_id += 1
    _map_events.append((_map_event_id, time.time(), event, payload))
    cutoff = time.time() - MAP_EVENT_RETENTION
    while _map_events and _map_events[0][1] < cutoff:
        _map_events.pop(0)
    # Keep the log small: one villager sample per second for 3 days would be
    # huge, and a resuming client only needs the next fresh sample.
    villagers = [i for i, entry in enumerate(_map_events) if entry[2] == "villagers"]
    while len(villagers) > MAP_VILLAGER_EVENTS:
        del _map_events[villagers.pop(0)]


def _map_event_range() -> tuple[int, int]:
    return (_map_events[0][0] if _map_events else _map_event_id, _map_event_id)


def _map_snapshot(bounds) -> dict:
    payload = map_cells(*bounds)
    state = read_state() or {}
    payload["day"] = state.get("day")
    payload["clock"] = state.get("clock")
    return payload


def _prime_map_known(conn) -> None:
    _map_known["cells"] = {(x, y): t for x, y, t in conn.execute("SELECT x, y, terrain FROM map_cells")}
    _map_known["zones"] = {(x, y): t for x, y, t in conn.execute("SELECT x, y, template FROM drawn_zones")}
    _map_known["assets"] = {a["id"]: a for a in _all_assets(conn)}


def _map_changes() -> None:
    """Diff map.db and the state file, publishing only what changed."""
    map_mark = tuple(p.stat().st_mtime_ns for p in (MAP_DB, Path(str(MAP_DB) + "-wal")) if p.exists())
    if _map_marks["map"] is None:
        _map_marks["map"] = map_mark
        conn = _map_conn()
        try:
            _prime_map_known(conn)
        finally:
            conn.close()
    elif _map_marks["map"] != map_mark:
        _map_marks["map"] = map_mark
        conn = _map_conn()
        try:
            cells = {(x, y): t for x, y, t in conn.execute("SELECT x, y, terrain FROM map_cells")}
            zones = {(x, y): t for x, y, t in conn.execute("SELECT x, y, template FROM drawn_zones")}
            assets = {a["id"]: a for a in _all_assets(conn)}
            changed_cells = [{"x": x, "y": y, "terrain": t} for (x, y), t in cells.items() if _map_known["cells"].get((x, y)) != t]
            removed_cells = [[x, y] for (x, y) in _map_known["cells"] if (x, y) not in cells]
            changed_zones = [{"x": x, "y": y, "template": t} for (x, y), t in zones.items() if _map_known["zones"].get((x, y)) != t]
            removed_zones = [[x, y] for (x, y) in _map_known["zones"] if (x, y) not in zones]
            changed_assets = [a for i, a in assets.items() if _map_known["assets"].get(i) != a]
            removed_assets = [i for i in _map_known["assets"] if i not in assets]
            _map_known["cells"], _map_known["zones"], _map_known["assets"] = cells, zones, assets
        finally:
            conn.close()
        if changed_cells or removed_cells or changed_zones or removed_zones or changed_assets or removed_assets:
            _publish_map_event("cells", {
                "terrain": changed_cells, "terrain_removed": removed_cells,
                "zones": changed_zones, "zones_removed": removed_zones,
                "assets": changed_assets, "assets_removed": removed_assets,
            })
    state_mark = tuple(p.stat().st_mtime_ns for p in (STATE_DB, _wal(STATE_DB)) if p.exists())
    if _map_marks["state"] is None:
        _map_marks["state"] = state_mark
    elif _map_marks["state"] != state_mark:
        _map_marks["state"] = state_mark
        state = read_state() or {}
        conn = _map_conn()
        try:
            display = _villager_display_cells(conn, {})
            # The map diff above already ran, so a new grave asset is published
            # by the next tick's "cells" event.
            _sync_graves(conn, display)
        finally:
            conn.close()
        villagers = [v for v in display if v.get("alive") is not False]
        _publish_map_event("villagers", {
            "day": state.get("day"), "clock": state.get("clock"), "villagers": villagers,
        })


async def _map_watch() -> None:
    while True:
        try:
            # Off the event loop: diffing a large map blocks every stream.
            await asyncio.to_thread(_map_changes)
        except Exception:
            pass
        await asyncio.sleep(1.0)


@app.get("/api/map/stream")
async def map_stream(request: Request, x0: int = -50, y0: int = -50, x1: int = 49, y1: int = 49,
                     lastEventId: int | None = None):
    """Coordinate rows and villager cells pushed as they change.

    Resumes from Last-Event-ID (or ?lastEventId=, which the client sends after a
    reload because EventSource cannot set headers) and falls back to a snapshot
    when the id is unknown or pruned.
    """
    global _map_watch_task
    if _map_watch_task is None or _map_watch_task.done():
        _map_watch_task = asyncio.create_task(_map_watch())
    header = request.headers.get("last-event-id")
    if header:
        try:
            lastEventId = int(header)
        except ValueError:
            lastEventId = None
    bounds = _clamp_viewport(x0, y0, x1, y1)

    async def events():
        low, high = _map_event_range()
        resume = lastEventId is not None and low <= lastEventId <= high
        seen = lastEventId if resume else 0
        if not resume:
            seen = high
            snapshot = await asyncio.to_thread(_map_snapshot, bounds)
            yield f"id: {seen}\nevent: snapshot\ndata: {json.dumps(snapshot)}\n\n"
        else:
            for eid, _, event, payload in list(_map_events):
                if eid > seen:
                    yield f"id: {eid}\nevent: {event}\ndata: {json.dumps(payload)}\n\n"
                    seen = eid
        idle = 0.0
        while True:
            fresh = [e for e in list(_map_events) if e[0] > seen]
            if fresh:
                idle = 0.0
                for eid, _, event, payload in fresh:
                    yield f"id: {eid}\nevent: {event}\ndata: {json.dumps(payload)}\n\n"
                    seen = eid
            else:
                idle += 0.5
                if idle >= 15:
                    idle = 0.0
                    yield "event: ping\ndata: {}\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.get("/api/search")
def search(q: str = "") -> dict:
    expression = fts_query(q)
    if not expression or not DB.exists():
        return {"results": []}
    connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        rows = connection.execute(
            "SELECT text, day FROM memory WHERE memory MATCH ? ORDER BY day DESC, rowid DESC LIMIT 50",
            (expression,),
        ).fetchall()
    except sqlite3.OperationalError:
        raise HTTPException(status_code=400, detail="invalid search query")
    finally:
        connection.close()
    return {"results": [{"text": text, "day": day} for text, day in rows]}


@app.post("/api/control/{command}")
async def control(command: str, request: Request) -> dict:
    if not valid_command(command):
        raise HTTPException(status_code=400, detail="unknown command")
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(status_code=415, detail="expected application/json")
    # One file per command, published by rename: the daemon consumes a whole
    # file, so two quick approvals can never replace each other.
    CONTROL_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns():020d}-{uuid.uuid4().hex}"
    temp = CONTROL_DIR / f".{name}.tmp"
    temp.write_text(command + "\n")
    os.replace(temp, CONTROL_DIR / f"{name}.cmd")
    return {"ok": True, "command": command}


@app.get("/api/map/config")
def map_config_endpoint() -> dict:
    return {
        "terrain": map_config.TERRAIN,
        "zone_templates": map_config.ZONE_TEMPLATES,
        "water_types": map_config.WATER_TYPES,
        "assets": map_config.ASSETS,
        "seed": {"x_min": map_config.SEED_MIN, "x_max": map_config.SEED_MAX,
                 "y_min": map_config.SEED_MIN, "y_max": map_config.SEED_MAX},
        "bounds": {"x_min": map_config.SEED_MIN, "x_max": map_config.SEED_MAX,
                   "y_min": map_config.SEED_MIN, "y_max": map_config.SEED_MAX},
        "totem": {"x": map_config.TOTEM_CELL[0], "y": map_config.TOTEM_CELL[1]},
        "default_terrain": map_config.DEFAULT_TERRAIN,
    }


def latest_villager_events(names: list[str], scan: int = 500) -> dict[str, dict]:
    """Newest event per villager, keyed by name, from the state event log."""
    conn = _state_conn()
    if conn is None or not names:
        return {}
    wanted = set(names)
    found: dict[str, dict] = {}
    readings: dict[str, dict] = {}
    try:
        for (payload,) in conn.execute(
                "SELECT payload FROM events ORDER BY id DESC LIMIT ?", (scan,)).fetchall():
            try:
                event = json.loads(payload or "")
            except ValueError:
                continue
            # Arrival only confirms the walked-to action above it; never let it
            # replace that action as the villager's latest event.
            if event.get("event") == "arrival":
                continue
            name = event.get("name")
            if name not in wanted:
                continue
            if name not in found:
                found[name] = event
            if name not in readings and event.get("wetness") is not None:
                readings[name] = event
        # The newest event may not carry a wetness reading (sick, command), so
        # fill it from the newest one that does.
        for name, event in found.items():
            reading = readings.get(name)
            if reading and event.get("wetness") is None:
                found[name] = {**event, "wetness": reading["wetness"],
                               "conditions": reading.get("conditions")}
        # A villager idle for longer than the scanned tail still gets its event.
        for name in wanted - found.keys():
            row = conn.execute(
                "SELECT payload FROM events WHERE payload LIKE ? ORDER BY id DESC LIMIT 1",
                (f'%"name": "{name}"%',)).fetchone()
            if row is None:
                continue
            try:
                found[name] = json.loads(row[0] or "")
            except ValueError:
                pass
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return found


@app.get("/api/map/cells")
def map_cells(x0: int = -50, y0: int = -50, x1: int = 49, y1: int = 49) -> dict:
    bounds = _clamp_viewport(x0, y0, x1, y1)
    conn = _map_conn()
    try:
        cells = _viewport_cells(conn, bounds)
        zone_cells = _viewport_zone_cells(conn, bounds)
        resources = _viewport_resources(conn, bounds)
        cache = {(c["x"], c["y"]): c["terrain"] for c in cells}
        display = _villager_display_cells(conn, cache)
        # Sync before reading assets so a new grave is in this same response.
        _sync_graves(conn, display)
        assets = _viewport_assets(conn, bounds)
    finally:
        conn.close()
    # The dead leave the villager layer; their grave is a map object instead.
    villagers = [v for v in display if v.get("alive") is not False]
    state = read_state()
    roster = (state.get("villagers") if state else None) or (
        [state["villager"]] if state and state.get("villager") else [])
    latest = latest_villager_events([v["name"] for v in villagers])
    for entry in villagers:
        event = latest.get(entry["name"])
        if event:
            entry["latest_event"] = {
                key: event[key]
                for key in ("day", "clock", "action", "detail", "event", "cause")
                if event.get(key) is not None
            }
            if event.get("wetness") is not None:
                entry["wetness"] = event["wetness"]
            if event.get("conditions"):
                entry["conditions"] = event["conditions"]
    # Carried stacks for the follow panel; the roster entry is the sim truth.
    by_name = {v.get("name"): v for v in roster if isinstance(v, dict)}
    for entry in villagers:
        source = by_name.get(entry["name"]) or {}
        carried = {k: n for k, n in (source.get("inventory") or {}).items() if n}
        if carried:
            entry["inventory"] = carried
        if source.get("carried_weight") is not None:
            entry["carried_weight"] = source["carried_weight"]
            entry["carry_capacity"] = source.get("carry_capacity")
        if source.get("cart"):
            entry["cart"] = {
                "type": source.get("cart_type") or "sled",
                "owner": entry["name"],
                "durability": (source.get("durability") or {}).get("cart"),
            }
    objects = _map_objects(roster, villagers, assets)
    # A place is drawn on the map only after a villager has been there; the
    # cave is the only place with a marker so far.
    if "cave" in set((state or {}).get("visited_places") or []):
        cave = map_config.PLACE_CELLS["cave"]
        objects.append({"kind": "cave", "x": cave[0], "y": cave[1], "w": 1, "h": 1})
    site = _shelter_site_object((state or {}).get("shelter_project"), roster)
    if site:
        objects.append(site)
    return {
        "cells": cells,
        "zone_cells": zone_cells,
        "resources": resources,
        "assets": assets,
        "villagers": villagers,
        "fires": _lit_fires(state),
        "objects": objects,
        "totem": {"x": map_config.TOTEM_CELL[0], "y": map_config.TOTEM_CELL[1]},
        "bounds": {"x0": bounds[0], "y0": bounds[1], "x1": bounds[2], "y1": bounds[3]},
    }


@app.post("/api/map/save")
async def save_map(request: Request) -> dict:
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(status_code=415, detail="expected application/json")
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON")
    conn = _map_conn()
    try:
        try:
            return _save_map(conn, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


def _versioned(html: str) -> str:
    return re.sub(r'(/static/[^"\']+)', lambda m: m.group(1) + ("&" if "?" in m.group(1) else "?") + "v=" + STATIC_VERSION, html)


def _page(name: str) -> str:
    """Static page with its version placeholder filled and asset URLs busted."""
    return _versioned((STATIC / name).read_text().replace("{{VERSION}}", APP_VERSION))


@app.get("/")
def index() -> HTMLResponse:
    html = _page("index.html")
    return HTMLResponse(html, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


@app.get("/map")
def map_page() -> HTMLResponse:
    html = _page("map.html")
    return HTMLResponse(html, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


@app.middleware("http")
async def cache_headers(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith(".html"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    elif path.startswith("/static"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response

app.mount("/static", StaticFiles(directory=STATIC), name="static")
