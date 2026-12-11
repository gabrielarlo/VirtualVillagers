import json
import os
import sqlite3
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

RUNTIME = Path(os.environ.get("VV_RUNTIME_DIR", "/data"))
STATE = RUNTIME / "state.json"
DB = RUNTIME / "memory.db"
CONTROL = RUNTIME / "control"
COMMANDS = {"pause", "resume", "reset", "stop"}
FRESH_SECONDS = 600

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="VirtualVillagers")


def read_state() -> dict | None:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return None


def slim_state(state: dict | None) -> dict | None:
    if not state:
        return None
    clock = state.get("clock") or "00:00"
    try:
        hour = int(clock.split(":")[0])
    except (ValueError, IndexError):
        hour = 0
    cfg = state.get("config") or {}
    day_start = cfg.get("day_start_hour", 6)
    day_end = cfg.get("day_end_hour", 18)
    is_night = hour < day_start or hour >= day_end
    return {
        "day": state.get("day"),
        "clock": state.get("clock"),
        "is_night": is_night,
        "villager": state.get("villager"),
        "resources": state.get("resources"),
        "highlights": state.get("highlights", []),
        "memories": state.get("memories", []),
    }


def tail_events(limit: int = 50) -> list[dict]:
    events: list[dict] = []
    for name in ("events.jsonl.1", "events.jsonl"):
        path = RUNTIME / name
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    return events[-limit:][::-1]


def fts_query(query: str) -> str:
    terms = [term for term in query.split() if term]
    return " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)


@app.get("/api/world")
def world() -> dict:
    state = slim_state(read_state())
    events = tail_events()
    last_command = next((e.get("command") for e in events if e.get("event") == "command"), None)
    age = None
    if STATE.exists():
        age = round(time.time() - STATE.stat().st_mtime, 1)
    return {
        "state": state,
        "events": events,
        "state_age_seconds": age,
        "fresh": age is not None and age < FRESH_SECONDS,
        "last_command": last_command,
    }


@app.get("/api/search")
def search(q: str = "") -> dict:
    expression = fts_query(q)
    if not expression or not DB.exists():
        return {"results": []}
    connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        rows = connection.execute(
            "SELECT text, day FROM memory WHERE memory MATCH ? ORDER BY rank LIMIT 50",
            (expression,),
        ).fetchall()
    except sqlite3.OperationalError:
        raise HTTPException(status_code=400, detail="invalid search query")
    finally:
        connection.close()
    return {"results": [{"text": text, "day": day} for text, day in rows]}


@app.post("/api/control/{command}")
async def control(command: str, request: Request) -> dict:
    if command not in COMMANDS:
        raise HTTPException(status_code=400, detail="unknown command")
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(status_code=415, detail="expected application/json")
    CONTROL.write_text(command + "\n")
    return {"ok": True, "command": command}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
