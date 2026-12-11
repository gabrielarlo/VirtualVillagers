import json
import os
import re
import sqlite3
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from village_time import calendar

RUNTIME = Path(os.environ.get("VV_RUNTIME_DIR", "/data"))
STATE = RUNTIME / "state.json"
DB = RUNTIME / "memory.db"
NOTES = RUNTIME / "notes.txt"
CONTROL = RUNTIME / "control"
COMMANDS = {"pause", "resume", "reset", "stop"}
RECIPE_COMMANDS = ("approve:", "reject:")
FRESH_SECONDS = 600
# Same note line as the engine: [day 3 12:40 · boat] text, place optional.
NOTE_LINE = re.compile(r"^\[day (\d+) (\d{2}:\d{2})(?: · ([^\]]+))?\] (.*)$")

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="VirtualVillagers")


def valid_command(command: str) -> bool:
    if command in COMMANDS:
        return True
    return command.startswith(RECIPE_COMMANDS) and len(command.split(":", 1)[1]) > 0


def read_state() -> dict | None:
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
    month, year = calendar(day)
    return {
        "day": day,
        "clock": clock,
        "month": month,
        "year": year,
        "is_night": is_night,
        "temperature": temperature,
        "weather": weather,
        "conditions": conditions,
        "villager": state.get("villager"),
        "resources": state.get("resources"),
        "recipes": state.get("recipes", {}),
        "pending": state.get("pending", {}),
        "materials": state.get("materials", {}),
        "highlights": state.get("highlights", []),
        "achievements": state.get("achievements", state.get("villager", {}).get("achievements", [])),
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
    try:
        return parse_notes(NOTES.read_text().splitlines())
    except OSError:
        return []


def fts_query(query: str) -> str:
    terms = [term for term in query.split() if term]
    return " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)


@app.get("/api/world")
def world() -> dict:
    events = tail_events()
    state = slim_state(read_state(), events)
    last_command = next((e.get("command") for e in events if e.get("event") == "command"), None)
    age = None
    if STATE.exists():
        age = round(time.time() - STATE.stat().st_mtime, 1)
    return {
        "state": state,
        "events": events,
        "notes": read_notes(),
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
    if not valid_command(command):
        raise HTTPException(status_code=400, detail="unknown command")
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(status_code=415, detail="expected application/json")
    CONTROL.write_text(command + "\n")
    return {"ok": True, "command": command}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
