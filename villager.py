#!/usr/bin/env python3
"""VirtualVillagers MVP.

One Villager in a seeded world. The engine owns every world rule; the brain
only picks an action from a fixed menu. HeuristicBrain stands in for the small
LLM, so the MVP runs with no model server.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sqlite3
import time
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path

MINUTES_PER_HOUR = 60
MINUTES_PER_DAY = 1440
MAX_LEVEL = 100
# Skill tree: skill -> (parent, parent level needed before it can be gained).
SKILL_TREE = {
    "foraging": (None, 0),
    "fishing": (None, 0),
    "hunting": (None, 0),
    "farming": (None, 0),
    "building": (None, 0),
    "engineering": ("building", 2),
}
SKILLS = tuple(SKILL_TREE)
assert all(parent is None or parent in SKILL_TREE for parent, _ in SKILL_TREE.values()), "SKILL_TREE has an unknown parent"
UNIT_WEIGHT = {"wood": 2.0, "food": 0.5, "meat": 1.0, "fish": 0.5}

DEFAULTS = {
    "seed": 42,
    "day_start_hour": 6,
    "day_end_hour": 18,
    "weight_kg": [60, 80],
    "needs": {
        "hunger_per_hour": 2.0,
        "thirst_per_hour": 4.0,
        "starve_health_per_hour": 0.1,
        "thirst_health_per_hour": 0.25,
        "exhausted_health_per_hour": 0.2,
    },
    "energy": {
        "walk": 4,
        "hunt": 12,
        "fish": 6,
        "farm": 8,
        "chop": 10,
        "sleep_hour": 25,
        "nap_hour": 10,
        "rest_hour": 5,
        "meal": 15,
    },
    "walk_minutes": {"village-forest": 20, "village-beach": 10, "beach-coast": 10,
                     "beach-forest": 15, "village-coast": 30, "forest-coast": 40},
    "memory": {"month_days": 30, "retention_days": 90},
    "log_max_bytes": 10_000_000,
    "snapshot_every": 3,
    "resources": {
        "forest.wood": {"amount": 80.0, "cap": 80.0, "regrow_per_day": 8.0},
        "forest.wild_food": {"amount": 30.0, "cap": 30.0, "regrow_per_day": 6.0},
        "coast.fish": {"amount": 40.0, "cap": 40.0, "regrow_per_day": 5.0},
        "village.crops": {"amount": 0.0, "cap": 20.0, "regrow_per_day": 0.0},
    },
}


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def level_for(xp: float) -> int:
    """XP to level: level N needs 10 * N^2 XP, so gains diminish per level."""
    return min(MAX_LEVEL, int(math.sqrt(max(xp, 0.0) / 10)))


def skill_unlocked(skills: dict, skill: str) -> bool:
    parent, unlock = SKILL_TREE.get(skill, (None, 0))
    return parent is None or level_for(skills.get(parent, 0.0)) >= unlock


def deep_merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: str | Path | None = None) -> dict:
    config = deepcopy(DEFAULTS)
    if path:
        config = deep_merge(config, json.loads(Path(path).read_text()))
    return config


@dataclass
class Villager:
    name: str
    gender: str
    weight_kg: float
    age_days: float = 18 * 365
    zone: str = "village"
    health: float = 100.0
    energy: float = 100.0
    hunger: float = 100.0
    thirst: float = 100.0
    alive: bool = True
    boat: bool = False
    axe: bool = False
    partner: str | None = None
    inventory: dict = field(default_factory=lambda: {"wood": 0, "food": 0, "meat": 0, "fish": 0})
    skills: dict = field(default_factory=lambda: {skill: 0.0 for skill in SKILLS})
    strength: float = 0.0

    def skill_level(self, skill: str) -> int:
        return level_for(self.skills.get(skill, 0.0))

    def strength_level(self) -> int:
        return level_for(self.strength)

    def carry_capacity(self) -> float:
        return self.weight_kg * (1 + self.strength_level() / 100)

    def carried_weight(self) -> float:
        return sum(UNIT_WEIGHT[k] * n for k, n in self.inventory.items())


class Simulation:
    def __init__(self, config: dict, out: Path, seed: int | None = None, resume: bool = True,
                 config_path: str | Path | None = None):
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.log_path = self.out / "events.jsonl"
        self.state_path = self.out / "state.json"
        self.notes_path = self.out / "notes.txt"
        self.memory_path = self.out / "memory.db"
        self.config_path = Path(config_path) if config_path else None
        self.log_bytes = self.log_path.stat().st_size if self.log_path.exists() else 0
        self.actions_since_snapshot = 0
        self.paused = False
        self.last_recalls: list[str] = []
        if resume and self.state_path.exists():
            self._load()
        else:
            self.cfg = config
            self.rng = random.Random(seed if seed is not None else config["seed"])
            self.time_min = config["day_start_hour"] * MINUTES_PER_HOUR
            self.resources = {key: dict(value) for key, value in config["resources"].items()}
            self.highlights: list[str] = []
            self.villager = self._spawn()
            self._read_notes()
        self.config_mtime = self._config_mtime()
        self._open_memory()
        self._compact_memory()
        self._snapshot()

    def _config_mtime(self) -> int | None:
        if not self.config_path or not self.config_path.exists():
            return None
        return self.config_path.stat().st_mtime_ns

    # ---- memory -----------------------------------------------------
    def _open_memory(self) -> None:
        self.db = sqlite3.connect(self.memory_path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS memory USING fts5(text, day UNINDEXED, kind UNINDEXED)"
        )
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        self.db.commit()

    @staticmethod
    def _fts_query(query: str) -> str:
        terms = [term for term in query.split() if term]
        return " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)

    def recall(self, query: str, limit: int = 5) -> list[str]:
        expression = self._fts_query(query)
        if not expression:
            return []
        try:
            rows = self.db.execute(
                "SELECT text FROM memory WHERE memory MATCH ? ORDER BY rank LIMIT ?",
                (expression, limit),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        hits = [row[0] for row in rows]
        self.last_recalls = hits
        return hits

    def _compact_memory(self) -> None:
        """Collapse events older than the retention window into one summary per month."""
        month_days = int(self.cfg["memory"]["month_days"])
        retention = int(self.cfg["memory"]["retention_days"])
        cutoff_day = self.day - retention
        if cutoff_day <= 1:
            return
        oldest_month = 0
        current_month = (self.day - 1) // month_days
        cutoff_month = (cutoff_day - 1) // month_days
        for month in range(oldest_month, cutoff_month + 1):
            start = month * month_days + 1
            end = start + month_days
            exists = self.db.execute(
                "SELECT 1 FROM memory WHERE kind='summary' AND day=? LIMIT 1", (start,)
            ).fetchone()
            if exists:
                continue
            count = self.db.execute(
                "SELECT count(*) FROM memory WHERE kind='event' AND day>=? AND day<?", (start, end)
            ).fetchone()[0]
            if not count:
                continue
            try:
                self.db.execute(
                    "INSERT INTO memory(text, day, kind) VALUES (?, ?, 'summary')",
                    (f"month {month + 1} summary: {count} events compacted", start),
                )
                self.db.execute(
                    "DELETE FROM memory WHERE kind='event' AND day>=? AND day<?", (start, end)
                )
                self.db.commit()
            except sqlite3.OperationalError:
                self.db.rollback()
        self.db.execute(
            "INSERT INTO meta(key, value) VALUES ('last_compacted_month', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(current_month),),
        )
        self.db.commit()

    def _read_control(self) -> str | None:
        """Read and consume one command from <out>/control."""
        path = self.out / "control"
        if not path.exists():
            return None
        try:
            lines = path.read_text().split()
        except OSError:
            return None
        path.unlink(missing_ok=True)
        return lines[0].lower() if lines else None

    def _handle_control(self) -> str | None:
        command = self._read_control()
        if not command:
            return None
        self._append_log({"day": self.day, "clock": self.clock, "event": "command", "command": command})
        if command == "pause":
            self.paused = True
        elif command == "resume":
            self.paused = False
        elif command == "reset":
            self._reset_world()
        elif command == "stop":
            return "stop"
        return command

    def _reset_world(self) -> None:
        self.time_min = self.cfg["day_start_hour"] * MINUTES_PER_HOUR
        self.resources = {key: dict(value) for key, value in self.cfg["resources"].items()}
        self.highlights = []
        self.rng = random.Random(self.cfg["seed"])
        self.villager = self._spawn()
        self._read_notes()
        self._remember("world reset by command")
        self._snapshot()

    def _maybe_reload_config(self) -> None:
        """Apply a tuned world.json while the village keeps running."""
        mtime = self._config_mtime()
        if mtime is None or mtime == self.config_mtime:
            return
        self.config_mtime = mtime
        self.cfg = load_config(self.config_path)
        for key, resource in self.cfg["resources"].items():
            if key in self.resources:
                self.resources[key]["cap"] = resource["cap"]
                self.resources[key]["regrow_per_day"] = resource["regrow_per_day"]
            else:
                self.resources[key] = dict(resource)
        self._remember("world settings reloaded from file")
        self._append_log({"day": self.day, "clock": self.clock, "event": "config_reload"})
        self._snapshot()
        print(f"world settings reloaded from {self.config_path}")

    def _load(self) -> None:
        data = json.loads(self.state_path.read_text())
        self.cfg = data["config"]
        self.time_min = data["time_min"]
        self.resources = data["resources"]
        self.highlights = data.get("highlights", [])
        self.villager = Villager(**data["villager"])
        self.rng = random.Random()
        state = data.get("rng_state")
        if state:
            self.rng.setstate((state[0], tuple(state[1]), state[2]))

    # ---- time -------------------------------------------------------
    @property
    def day(self) -> int:
        return self.time_min // MINUTES_PER_DAY + 1

    @property
    def minute_of_day(self) -> int:
        return self.time_min % MINUTES_PER_DAY

    @property
    def hour(self) -> int:
        return self.minute_of_day // MINUTES_PER_HOUR

    @property
    def clock(self) -> str:
        return f"{self.hour:02d}:{self.minute_of_day % MINUTES_PER_HOUR:02d}"

    @property
    def is_night(self) -> bool:
        return self.hour < self.cfg["day_start_hour"] or self.hour >= self.cfg["day_end_hour"]

    def _minutes_to_morning(self) -> int:
        start = self.cfg["day_start_hour"] * MINUTES_PER_HOUR
        if self.minute_of_day >= self.cfg["day_end_hour"] * MINUTES_PER_HOUR:
            return MINUTES_PER_DAY - self.minute_of_day + start
        return start - self.minute_of_day

    # ---- setup ------------------------------------------------------
    def _spawn(self) -> Villager:
        names = ["Ada", "Bram", "Cora", "Dane", "Eira", "Finn", "Gale", "Hana"]
        low, high = self.cfg["weight_kg"]
        return Villager(
            name=self.rng.choice(names),
            gender=self.rng.choice(["female", "male"]),
            weight_kg=round(self.rng.uniform(low, high), 1),
        )

    def _read_notes(self) -> None:
        if not self.notes_path.exists():
            return
        text = self.notes_path.read_text().lower()
        for skill in SKILLS:
            if skill in text and skill_unlocked(self.villager.skills, skill):
                self.villager.skills[skill] = self.villager.skills.get(skill, 0.0) + 5
        self._remember("read notes left in the world")

    def _write_note(self, text: str) -> None:
        with self.notes_path.open("a") as handle:
            handle.write(f"[day {self.day} {self.clock}] {text}\n")

    def _append_log(self, record: dict) -> None:
        """Append one event, rotating to events.jsonl.1 when the file reaches its cap."""
        line = json.dumps(record) + "\n"
        if self.log_bytes + len(line) > self.cfg.get("log_max_bytes", 10_000_000):
            if self.log_path.exists():
                self.log_path.replace(self.out / "events.jsonl.1")
            self.log_bytes = 0
        with self.log_path.open("a") as handle:
            handle.write(line)
        self.log_bytes += len(line)
        if "action" in record:
            text = (
                f"{record.get('name', '')} {record['action']} {record.get('zone', '')} "
                f"{record.get('detail', '')} day {record['day']}"
            )
        else:
            text = f"{record.get('event', 'event')} day {record['day']}"
        if record.get("command"):
            text += f" {record['command']}"
        try:
            self.db.execute(
                "INSERT INTO memory(text, day, kind) VALUES (?, ?, 'event')",
                (text.strip(), record["day"]),
            )
            self.db.commit()
        except sqlite3.OperationalError:
            pass

    def _remember(self, text: str) -> None:
        self.highlights.append(text)
        self.highlights = self.highlights[-20:]

    # ---- world resources -------------------------------------------
    def stock(self, key: str) -> float:
        return self.resources[key]["amount"]

    def take(self, key: str, amount: float) -> float:
        resource = self.resources[key]
        got = min(amount, resource["amount"])
        resource["amount"] -= got
        return got

    # ---- skills -----------------------------------------------------
    def _gain_skill(self, skill: str, base: float) -> None:
        villager = self.villager
        if not skill_unlocked(villager.skills, skill):
            return
        villager.skills.setdefault(skill, 0.0)
        before = villager.skill_level(skill)
        villager.skills[skill] += base / (1 + before)
        after = villager.skill_level(skill)
        if after > before:
            self._level_up(skill, after)

    def _gain_strength(self, base: float) -> None:
        villager = self.villager
        before = villager.strength_level()
        villager.strength += base / (1 + before)
        after = villager.strength_level()
        if after > before:
            self._level_up("strength", after)

    def _level_up(self, skill: str, level: int) -> None:
        villager = self.villager
        message = f"{villager.name} reached {skill} level {level}"
        self._remember(message)
        self._write_note(f"{message}.")

    # ---- advance ----------------------------------------------------
    def _advance(self, minutes: int) -> None:
        minutes = max(1, minutes)
        hours = minutes / MINUTES_PER_HOUR
        villager = self.villager
        villager.age_days += minutes / MINUTES_PER_DAY
        for resource in self.resources.values():
            if resource["regrow_per_day"]:
                grown = resource["regrow_per_day"] * minutes / MINUTES_PER_DAY
                resource["amount"] = min(resource["cap"], resource["amount"] + grown)
        needs = self.cfg["needs"]
        villager.hunger = max(0.0, villager.hunger - needs["hunger_per_hour"] * hours)
        villager.thirst = max(0.0, villager.thirst - needs["thirst_per_hour"] * hours)
        if villager.hunger <= 0:
            villager.health -= needs["starve_health_per_hour"] * hours
        if villager.thirst <= 0:
            villager.health -= needs["thirst_health_per_hour"] * hours
        if villager.energy <= 0:
            villager.health -= needs["exhausted_health_per_hour"] * hours
        self.time_min += minutes
        if villager.health <= 0:
            villager.health = 0.0
            villager.alive = False

    # ---- actions ----------------------------------------------------
    def _walk_minutes(self, start: str, end: str) -> int:
        table = self.cfg["walk_minutes"]
        return table.get(f"{start}-{end}") or table[f"{end}-{start}"]

    def _resolve(self, action: str) -> tuple[int, str, float]:
        """Run the action, mutate state, return (minutes, performed, energy delta)."""
        villager = self.villager
        energy_cfg = self.cfg["energy"]

        if action.startswith("go:"):
            zone = action.split(":", 1)[1]
            if zone == villager.zone or zone not in ("village", "forest", "beach", "coast"):
                return self._resolve("rest")
            minutes = self._walk_minutes(villager.zone, zone)
            villager.zone = zone
            load = villager.carried_weight() / villager.carry_capacity()
            cost = energy_cfg["walk"] * minutes / 60 * (1 + load)
            return minutes, action, -cost

        if action == "drink":
            if villager.zone != "village":
                return self._resolve("go:village")
            villager.thirst = 100.0
            return 5, "drink", 0.0

        if action == "eat":
            for item in ("food", "meat", "fish"):
                if villager.inventory[item] > 0:
                    villager.inventory[item] -= 1
                    villager.hunger = clamp(villager.hunger + 40)
                    return 10, "eat", energy_cfg["meal"] / 60 * 10
            return self._resolve("rest")

        if action == "sleep":
            if not self.is_night:
                return self._resolve("nap")
            minutes = min(self._minutes_to_morning(), 60)
            return minutes, "sleep", energy_cfg["sleep_hour"] * minutes / 60

        if action == "nap":
            return 60, "nap", energy_cfg["nap_hour"]

        if action == "rest":
            return 60, "rest", energy_cfg["rest_hour"]

        if action == "chop":
            if villager.zone != "forest":
                return self._resolve("go:forest")
            wood = self.take("forest.wood", 7.0 if villager.axe else 5.0)
            if wood <= 0:
                return self._resolve("rest")
            villager.inventory["wood"] += int(wood)
            self._gain_strength(4)
            self._gain_skill("building", 1)
            self._gain_skill("engineering", 1)
            return 60, "chop", -energy_cfg["chop"]

        if action == "gather":
            if villager.zone != "forest":
                return self._resolve("go:forest")
            food = self.take("forest.wild_food", 3.0)
            if food <= 0:
                return self._resolve("rest")
            villager.inventory["food"] += int(food)
            self._gain_skill("foraging", 3)
            return 30, "gather", -2

        if action == "hunt":
            if villager.zone != "forest":
                return self._resolve("go:forest")
            villager.inventory["meat"] += 2
            self._gain_skill("hunting", 5)
            self._gain_strength(2)
            return 120, "hunt", -energy_cfg["hunt"]

        if action == "fish":
            if not villager.boat:
                return self._resolve("rest")
            if villager.zone != "coast":
                return self._resolve("go:coast")
            caught = self.take("coast.fish", 3.0)
            if caught <= 0:
                return self._resolve("rest")
            villager.inventory["fish"] += int(caught)
            self._gain_skill("fishing", 3)
            return 60, "fish", -energy_cfg["fish"]

        if action == "farm":
            if villager.zone != "village":
                return self._resolve("go:village")
            crops = self.resources["village.crops"]
            if crops["amount"] >= 5:
                crops["amount"] -= 5
                villager.inventory["food"] += 5
            else:
                crops["amount"] = min(crops["cap"], crops["amount"] + 2)
            self._gain_skill("farming", 3)
            return 60, "farm", -energy_cfg["farm"]

        if action == "craft_axe":
            if villager.zone != "village":
                return self._resolve("go:village")
            if villager.axe or villager.inventory["wood"] < 1:
                return self._resolve("rest")
            villager.inventory["wood"] -= 1
            villager.axe = True
            self._gain_skill("building", 3)
            self._gain_skill("engineering", 2)
            return 30, "craft_axe", -3

        if action == "build_boat":
            if villager.zone not in ("beach", "village"):
                return self._resolve("go:beach")
            if villager.boat or villager.inventory["wood"] < 10:
                return self._resolve("rest")
            villager.inventory["wood"] -= 10
            villager.boat = True
            self._gain_skill("building", 5)
            self._gain_skill("engineering", 4)
            self._remember("built a boat")
            return 180, "build_boat", -10

        return self._resolve("rest")

    def act(self, action: str) -> dict | None:
        villager = self.villager
        if not villager.alive:
            return None
        inventory_before = dict(villager.inventory)
        minutes, performed, energy_delta = self._resolve(action)
        gained = {
            key: villager.inventory[key] - inventory_before.get(key, 0)
            for key in villager.inventory
            if villager.inventory[key] != inventory_before.get(key, 0)
        }
        self._advance(minutes)
        villager.energy = clamp(villager.energy + energy_delta)
        villager.health = clamp(villager.health)
        villager.hunger = clamp(villager.hunger)
        villager.thirst = clamp(villager.thirst)
        record = {
            "day": self.day,
            "clock": self.clock,
            "name": villager.name,
            "zone": villager.zone,
            "action": performed,
            "detail": self._describe(performed, minutes, gained, villager.zone),
            "minutes": minutes,
            "health": round(villager.health, 1),
            "energy": round(villager.energy, 1),
            "hunger": round(villager.hunger, 1),
            "thirst": round(villager.thirst, 1),
            "wood": villager.inventory["wood"],
            "food": sum(villager.inventory[k] for k in ("food", "meat", "fish")),
        }
        self._append_log(record)
        print(self._format(record))
        if not villager.alive:
            self._remember(f"{villager.name} died on day {self.day}")
            self._append_log({"day": self.day, "clock": self.clock, "event": "death"})
            self._snapshot()
        else:
            self._maybe_snapshot()
        return record

    @staticmethod
    def _describe(action: str, minutes: int, gained: dict, zone: str) -> str:
        if action.startswith("go:"):
            return f"walked to {zone} ({minutes}m)"
        labels = {
            "drink": "drank water", "eat": "ate food", "sleep": "slept",
            "nap": "napped", "rest": "rested", "chop": "chopped wood",
            "gather": "gathered plants", "hunt": "hunted", "fish": "fished",
            "farm": "farmed crops", "craft_axe": "crafted an axe",
            "build_boat": "built a boat",
        }
        text = f"{labels.get(action, action)} {minutes}m"
        if gained:
            text += " " + ", ".join(f"{key} {value:+d}" for key, value in gained.items())
        return text

    @staticmethod
    def _format(record: dict) -> str:
        return (
            f"day {record['day']:>2} {record['clock']} {record['zone']:<7} "
            f"{record['detail']:<32}  "
            f"hp {record['health']:>5} en {record['energy']:>5} "
            f"hu {record['hunger']:>5} th {record['thirst']:>5}  "
            f"wood {record['wood']:>2} food {record['food']:>2}"
        )

    def _maybe_snapshot(self) -> None:
        """Batch state writes: resume may replay at most snapshot_every actions."""
        self._compact_memory()
        self.actions_since_snapshot += 1
        if self.actions_since_snapshot >= self.cfg.get("snapshot_every", 3):
            self._snapshot()

    def _snapshot(self) -> None:
        self.actions_since_snapshot = 0
        data = {
            "day": self.day,
            "clock": self.clock,
            "time_min": self.time_min,
            "config": self.cfg,
            "villager": asdict(self.villager),
            "resources": {key: dict(res) for key, res in self.resources.items()},
            "highlights": self.highlights,
            "memories": self.last_recalls,
            "rng_state": self.rng.getstate(),
        }
        self.state_path.write_text(json.dumps(data, indent=2))

    def run(self, days: int | None = None, brain: "HeuristicBrain | None" = None, pace: float = 0.0) -> Villager:
        """Run until stopped. days=None means no limit; pace is real seconds per virtual minute."""
        brain = brain or HeuristicBrain()
        end = None if days is None else self.time_min + days * MINUTES_PER_DAY
        try:
            while self.villager.alive and (end is None or self.time_min < end):
                if self._handle_control() == "stop":
                    break
                if self.paused:
                    time.sleep(1)
                    continue
                self._maybe_reload_config()
                started = time.monotonic()
                record = self.act(brain.decide(self))
                if pace > 0 and record:
                    delay = record["minutes"] * pace - (time.monotonic() - started)
                    if delay > 0:
                        time.sleep(delay)
        finally:
            self._snapshot()
        return self.villager


class HeuristicBrain:
    """Stand-in for the LLM: chooses only among engine actions."""

    def decide(self, sim: Simulation) -> str:
        villager = sim.villager
        inventory = villager.inventory
        if villager.thirst < 35:
            return "drink" if villager.zone == "village" else "go:village"
        if villager.hunger < 35:
            if inventory["food"] + inventory["meat"] + inventory["fish"] > 0:
                return "eat"
            fish_hits = len(sim.recall("fish"))
            gather_hits = len(sim.recall("gather"))
            if villager.boat and fish_hits > gather_hits:
                return "fish" if villager.zone == "coast" else "go:coast"
            if villager.zone == "forest":
                return "hunt" if villager.energy > 25 else "gather"
            return "go:forest"
        if sim.is_night:
            return "sleep"
        if villager.energy < 15:
            return "nap" if sim.is_night else "rest"
        if not villager.axe and inventory["wood"] >= 1:
            return "craft_axe" if villager.zone == "village" else "go:village"
        if not villager.boat and inventory["wood"] >= 10:
            return "build_boat" if villager.zone in ("beach", "village") else "go:beach"
        if villager.boat:
            return "fish" if villager.zone == "coast" else "go:coast"
        if villager.zone != "forest":
            return "go:forest"
        return "chop" if inventory["wood"] < 10 else "gather"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run VirtualVillagers until stopped.")
    parser.add_argument("--days", type=int, default=None, help="optional limit, default runs until stopped")
    parser.add_argument("--pace", type=float, default=1.0, help="real seconds per virtual minute, 0 runs flat out")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--config")
    parser.add_argument("--out", default="run")
    parser.add_argument("--reset", action="store_true", help="ignore saved state and start a new world")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    if args.seed is not None:
        config["seed"] = args.seed
    sim = Simulation(config, Path(args.out), resume=not args.reset, config_path=args.config)
    try:
        villager = sim.run(args.days, pace=args.pace)
    except KeyboardInterrupt:
        print("\nstopped, state saved")
        return 0
    status = "alive" if villager.alive else "dead"
    print(f"\n{villager.name} is {status} on day {sim.day} {sim.clock}, age {villager.age_days / 365:.2f} years")
    print(f"log: {sim.log_path}\nstate: {sim.state_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
