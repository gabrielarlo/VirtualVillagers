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
import re
import sqlite3
import time
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path

from village_time import MONTHS_PER_YEAR, month_of

MINUTES_PER_HOUR = 60
MINUTES_PER_DAY = 1440
WALK_SPEED = 80.0  # meters per minute
RUN_SPEED = 160.0
MAX_LEVEL = 100
# Skill tree: skill -> (parent, parent level needed before it can be gained).
SKILL_TREE = {
    "foraging": (None, 0),
    "fishing": (None, 0),
    "hunting": (None, 0),
    "farming": (None, 0),
    "building": (None, 0),
    "crafting": (None, 0),
    "firemaking": (None, 0),
    "engineering": ("building", 2),
    "cooking": ("firemaking", 1),
}
SKILLS = tuple(SKILL_TREE)
assert all(parent is None or parent in SKILL_TREE for parent, _ in SKILL_TREE.values()), "SKILL_TREE has an unknown parent"
UNIT_WEIGHT = {"wood": 2.0, "food": 0.5, "meat": 1.0, "fish": 0.5,
               "sticks": 0.5, "stones": 1.5, "shells": 0.2, "meal": 1.0, "bundle": 1.0,
               "fiber": 0.2, "clay": 1.0, "driftwood": 1.5, "reeds": 0.3,
               "water": 1.0, "clean_water": 1.0, "salt_water": 1.0}
ITEMS = tuple(UNIT_WEIGHT)
FOOD_ITEMS = ("food", "meat", "fish", "meal")
RAW_HUNGER = 40
MEAL_HUNGER = 70
# Recipes: id -> name, kind, ingredients, and either an item output or equipment.
RECIPES = {
    "axe": {"name": "axe", "kind": "craft",
            "ingredients": {"wood": 2, "sticks": 2, "stones": 1}, "equipment": "axe"},
    "boat": {"name": "boat", "kind": "craft", "ingredients": {"wood": 10}, "equipment": "boat"},
    "cooked_fish": {"name": "cooked fish", "kind": "cook",
                    "ingredients": {"fish": 1, "sticks": 1}, "output": {"meal": 1}},
    "cooked_meat": {"name": "cooked meat", "kind": "cook",
                    "ingredients": {"meat": 1, "sticks": 1}, "output": {"meal": 1}},
    "shellfish_stew": {"name": "shellfish stew", "kind": "cook",
                       "ingredients": {"shells": 2, "fish": 1}, "output": {"meal": 2}},
}
# Shelters in upgrade order: (id, name, ingredients, required (skill, level) or None).
SHELTERS = (
    ("tent", {"name": "tent", "ingredients": {"sticks": 8, "stones": 2}, "requires": None}),
    ("cabin", {"name": "cabin", "ingredients": {"wood": 10, "sticks": 4},
               "requires": ("building", 1)}),
    ("cottage", {"name": "cottage", "ingredients": {"wood": 16, "clay": 4},
                 "requires": ("building", 2)}),
)
SHELTER_ORDER = tuple(shelter_id for shelter_id, _ in SHELTERS)


def next_shelter(current: str | None) -> tuple[str, dict] | None:
    """The tier right after current, so tiers are built in order and never skipped."""
    index = SHELTER_ORDER.index(current) + 1 if current in SHELTER_ORDER else 0
    return SHELTERS[index] if index < len(SHELTERS) else None


# Zone materials: zone -> ((world resource key, inventory item), ...).
ZONE_MATERIALS = {
    "forest": (("forest.sticks", "sticks"),),
    "beach": (("beach.stones", "stones"), ("beach.shells", "shells")),
}
# Resources consumed by a harvest action: never material candidates, so collect
# does not compete with chop, gather, fish or farm.
HARVEST_RESOURCES = {"forest.wood", "forest.wild_food", "coast.fish", "village.crops"}
# Resource suffix -> inventory item when a material is discovered by exploring.
MATERIAL_ITEMS = {"wild_food": "food", "crops": "food"}
# Water sources: resource key -> (kind, zone). Clean water is safe, raw stream
# water can make the villager sick, sea water is salty until distilled.
WATER_SOURCES = {
    "village.well": ("clean", "village"),
    "village.rainwater": ("clean", "village"),
    "forest.stream": ("raw", "forest"),
    "coast.sea": ("salt", "coast"),
}
WATER_RESOURCES = set(WATER_SOURCES)
WATER_ITEM = {"clean": "clean_water", "raw": "water", "salt": "salt_water"}


def material_item(resource_key: str) -> str:
    suffix = resource_key.split(".", 1)[1]
    return MATERIAL_ITEMS.get(suffix, suffix)


def baseline_materials(resources: dict) -> dict:
    """The starting approved materials, limited to resources this world has."""
    return {
        zone: [[key, item] for key, item in entries if key in resources]
        for zone, entries in ZONE_MATERIALS.items()
    }


# Achievements: name -> (description, predicate on the running simulation).
# Checked after every action and after an approval; the first match unlocks once.
ACHIEVEMENTS = {
    "Axe in hand": ("crafted an axe", lambda sim: sim.villager.axe),
    "Seafarer": ("built a boat", lambda sim: sim.villager.boat),
    "Cook": ("cooked a meal", lambda sim: sim.villager.meals_cooked > 0),
    "Angler": ("caught a fish", lambda sim: sim.villager.inventory.get("fish", 0) > 0),
    "Hunter": ("hunted game", lambda sim: sim.villager.inventory.get("meat", 0) > 0),
    "Strong": ("reached strength level 5", lambda sim: sim.villager.strength_level() >= 5),
    "Skilled": ("reached level 5 in a skill",
                lambda sim: max(sim.villager.skill_level(s) for s in SKILLS) >= 5),
    "Survivor": ("survived a week", lambda sim: sim.day > 7),
    "Inventor": ("approved an invented recipe", lambda sim: len(sim.recipes) > len(RECIPES)),
    "Explorer": ("approved a discovered material",
                 lambda sim: sum(len(v) for v in sim.materials.values())
                 > sum(len(v) for v in baseline_materials(sim.resources).values())),
}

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
        "raw_sick_after": 3,
        "raw_sickness_gain": 10.0,
        "sickness_recovery_per_hour": 1.0,
        "sickness_health_per_hour": 0.01,
    },
    "energy": {
        "walk": 4,
        "hunt": 12,
        "fish": 6,
        "farm": 8,
        "chop": 10,
        "sleep_hour": 25,
        "sleep_shelter_hour": {"tent": 35, "cabin": 45, "cottage": 55},
        "nap_hour": 10,
        "rest_hour": 5,
        "meal": 15,
        "make_fire": 6,
        "fill": 2,
        "boil": 2,
    },
    "fire": {"sticks": 2, "minutes": 240, "skill_xp": 5, "dry_per_hour": 60.0},
    "water": {
        "drink_minutes": 5,
        "fill_minutes": 10,
        "carry_amount": 10,
        "boil_minutes": 10,
        "boil_sticks": 1,
        "dirty_sickness_gain": 8.0,
        "sea_thirst": 15.0,
        "sea_health": 5.0,
        "rain_capture_per_hour": 10.0,
    },
    "walk_minutes": {"village-forest": 20, "village-beach": 10, "beach-coast": 10,
                     "beach-forest": 15, "village-coast": 30, "forest-coast": 40},
    "climate": {
        "heat_c": 29.0,
        "cold_c": 24.0,
        "heat_thirst_multiplier": 1.5,
        "cold_energy_per_hour": 1.0,
        "rain_walk_multiplier": 1.5,
        "fog_walk_multiplier": 1.25,
        "rain_wet_per_hour": 40.0,
        "dry_per_hour": 30.0,
        "shelter_wet_multiplier": {"tent": 0.8, "cabin": 0.6, "cottage": 0.4},
        "wet_energy_per_hour": 2.0,
        "wet_walk_multiplier": 1.25,
    },
    "memory": {"month_days": 30, "retention_days": 90},
    "log_max_bytes": 10_000_000,
    "snapshot_every": 3,
    "resources": {
        "forest.wood": {"amount": 80.0, "cap": 80.0, "regrow_per_day": 8.0, "place": "clearing"},
        "forest.wild_food": {"amount": 30.0, "cap": 30.0, "regrow_per_day": 6.0, "place": "clearing"},
        "coast.fish": {"amount": 40.0, "cap": 40.0, "regrow_per_day": 5.0, "place": "sea"},
        "village.crops": {"amount": 0.0, "cap": 20.0, "regrow_per_day": 0.0, "place": "square"},
        "forest.sticks": {"amount": 50.0, "cap": 50.0, "regrow_per_day": 5.0, "place": "clearing"},
        "beach.stones": {"amount": 40.0, "cap": 40.0, "regrow_per_day": 3.0, "place": "sand"},
        "beach.shells": {"amount": 30.0, "cap": 30.0, "regrow_per_day": 2.0, "place": "waterline"},
        "forest.fiber": {"amount": 30.0, "cap": 30.0, "regrow_per_day": 3.0, "place": "clearing"},
        "beach.clay": {"amount": 25.0, "cap": 25.0, "regrow_per_day": 2.0, "place": "waterline"},
        "coast.driftwood": {"amount": 20.0, "cap": 20.0, "regrow_per_day": 2.0, "place": "shore"},
        "village.reeds": {"amount": 20.0, "cap": 20.0, "regrow_per_day": 2.0, "place": "square"},
        "village.well": {"amount": 120.0, "cap": 120.0, "regrow_per_day": 20.0, "place": "square"},
        "village.rainwater": {"amount": 0.0, "cap": 50.0, "regrow_per_day": 0.0, "place": "shelter"},
        "forest.stream": {"amount": 120.0, "cap": 120.0, "regrow_per_day": 30.0, "place": "trail"},
        "coast.sea": {"amount": 1000.0, "cap": 1000.0, "regrow_per_day": 100.0, "place": "shore"},
    },
}


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


WET_MONTHS = range(5, 11)  # May-October: the island's rainy season
WET_THRESHOLD = 50.0  # soaked: at or above this the villager chills and drains energy
WEATHER_BLOCK_HOURS = 3  # weather is constant per block

# Sub-places inside each zone, in order; the first is the default.
PLACES = {
    "village": ("square", "shelter"),
    "forest": ("clearing", "trail"),
    "beach": ("sand", "waterline"),
    "coast": ("shore", "sea"),
}
DEFAULT_PLACE = {zone: places[0] for zone, places in PLACES.items()}
PLACE_ZONE = {place: zone for zone, places in PLACES.items() for place in places}
PLACE_REQUIRES = {"shelter": "shelter", "sea": "boat"}  # villager attribute to enter
PLACE_WALK_MINUTES = 5

# A note line: [day 3 12:40 · boat] text. The place is optional so notes
# written before places existed still read (they count as village notes).
NOTE_LINE = re.compile(r"^\[day (\d+) (\d{2}:\d{2})(?: · ([^\]]+))?\] (.*)$")
PLACE_LABELS = {
    "village": "in the village",
    "forest": "in the forest",
    "beach": "on the beach",
    "coast": "at the coast",
    "boat": "on the boat",
    "shelter": "inside the shelter",
    "square": "at the village square",
    "clearing": "in the forest clearing",
    "trail": "on the forest trail",
    "sand": "on the beach sand",
    "waterline": "at the waterline",
    "shore": "on the shore",
    "sea": "at sea",
}


def parse_note(line: str) -> dict | None:
    match = NOTE_LINE.match(line.strip())
    if not match:
        return None
    day, clock, place, text = match.groups()
    return {"day": int(day), "clock": clock, "place": place or "village", "text": text}


def weather_at(day: int, hour: int) -> str:
    """Deterministic weather per 3-hour block, wetter in the rainy season."""
    n = abs(math.sin(day * 12.9898 + (hour // WEATHER_BLOCK_HOURS) * 78.233) * 43758.5453) % 1
    rain = 0.35 if month_of(day) in WET_MONTHS else 0.20
    return "rain" if n < rain else "fog" if n < rain + 0.12 else "clear"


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
    place: str = ""
    health: float = 100.0
    energy: float = 100.0
    hunger: float = 100.0
    thirst: float = 100.0
    alive: bool = True
    boat: bool = False
    axe: bool = False
    shelter: str | None = None
    partner: str | None = None
    inventory: dict = field(default_factory=lambda: {item: 0 for item in ITEMS})
    skills: dict = field(default_factory=lambda: {skill: 0.0 for skill in SKILLS})
    strength: float = 0.0
    raw_streak: int = 0
    sickness: float = 0.0
    wetness: float = 0.0
    achievement: str = ""
    achievements: list[str] = field(default_factory=list)
    fire_zone: str = ""
    fire_place: str = ""
    fire_until: int = 0
    meals_cooked: int = 0

    def skill_level(self, skill: str) -> int:
        return level_for(self.skills.get(skill, 0.0))

    def strength_level(self) -> int:
        return level_for(self.strength)

    def carry_capacity(self) -> float:
        return self.weight_kg * (1 + self.strength_level() / 100)

    def carried_weight(self) -> float:
        return sum(UNIT_WEIGHT.get(k, 1.0) * n for k, n in self.inventory.items())

    def set_achievement(self, text: str) -> None:
        self.achievement = text
        self.achievements.append(text)
        self.achievements = self.achievements[-20:]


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
            self.recipes = deepcopy(RECIPES)
            self.pending: dict = {}
            self.materials = baseline_materials(self.resources)
            self.dismissed: list[str] = []
            self.discovered_notes: list[int] = []
            self._discover_notes()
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
        elif command.startswith(("approve:", "reject:")):
            verb, _, proposal_id = command.partition(":")
            if proposal_id in self.pending:
                proposal = self.pending.pop(proposal_id)
                if proposal.get("kind") == "material":
                    if verb == "approve":
                        entry = [proposal["resource"], proposal["item"]]
                        zone_materials = self.materials.setdefault(proposal["zone"], [])
                        if entry not in zone_materials:
                            zone_materials.append(entry)
                        self._remember(f"approved material {proposal['item']}")
                    else:
                        self.dismissed.append(proposal_id)
                        self._remember(f"rejected material {proposal['item']}")
                elif verb == "approve":
                    self.recipes[proposal_id] = proposal
                    self._remember(f"approved recipe {proposal_id}")
                else:
                    self._remember(f"rejected recipe {proposal_id}")
                self._check_achievements()
                self._snapshot()
        elif command == "stop":
            return "stop"
        return command

    def _reset_world(self) -> None:
        self.time_min = self.cfg["day_start_hour"] * MINUTES_PER_HOUR
        self.resources = {key: dict(value) for key, value in self.cfg["resources"].items()}
        self.highlights = []
        self.villager.achievement = ""
        self.villager.achievements = []
        self.rng = random.Random(self.cfg["seed"])
        self.villager = self._spawn()
        self.recipes = deepcopy(RECIPES)
        self.pending = {}
        self.materials = baseline_materials(self.resources)
        self.dismissed = []
        self.discovered_notes = []
        self._discover_notes()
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
        # Old states may miss newer config keys, resources and inventory items.
        self.cfg = deep_merge(DEFAULTS, data["config"])
        self.time_min = data["time_min"]
        self.resources = data["resources"]
        self.highlights = data.get("highlights", [])
        self.villager = Villager(**data["villager"])
        for item in ITEMS:
            self.villager.inventory.setdefault(item, 0)
        for key, resource in self.cfg["resources"].items():
            self.resources.setdefault(key, dict(resource))
        self.recipes = data.get("recipes", deepcopy(RECIPES))
        for recipe_id, recipe in RECIPES.items():
            self.recipes.setdefault(recipe_id, deepcopy(recipe))
        self.pending = data.get("pending", {})
        saved_materials = data.get("materials")
        if saved_materials is None:
            self.materials = baseline_materials(self.resources)
        else:
            self.materials = {
                zone: [[key, item] for key, item in entries if key in self.resources]
                for zone, entries in saved_materials.items()
            }
        self.dismissed = data.get("dismissed", [])
        self.discovered_notes = data.get("discovered_notes", [])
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

    @property
    def month(self) -> int:
        return month_of(self.day)

    @property
    def temperature_c(self) -> float:
        """Tropical island: mild seasonal swing plus the 14:00 peak and 02:00 low."""
        seasonal = 27 + 1.5 * math.cos((self.month - 7) / MONTHS_PER_YEAR * 2 * math.pi)
        hours = self.minute_of_day / MINUTES_PER_HOUR
        return round(seasonal + 4 * math.cos((hours - 14) / 24 * 2 * math.pi), 1)

    @property
    def weather(self) -> str:
        return weather_at(self.day, self.hour)

    @property
    def fire_lit(self) -> bool:
        return bool(self.villager.fire_zone) and self.time_min < self.villager.fire_until

    @property
    def near_fire(self) -> bool:
        return (self.fire_lit and self.villager.fire_zone == self.villager.zone
                and self.villager.fire_place in ("", self.place))

    @property
    def place(self) -> str:
        """The villager's specific place inside the zone, normalized to a valid one."""
        place = self.villager.place
        if place not in PLACES.get(self.villager.zone, ()) or not self._place_accessible(place):
            return DEFAULT_PLACE[self.villager.zone]
        return place

    def _place_accessible(self, place: str) -> bool:
        requires = PLACE_REQUIRES.get(place)
        return not requires or bool(getattr(self.villager, requires))

    def _here(self, key: str) -> bool:
        """True when a world resource is reachable from the current place."""
        place = self.resources.get(key, {}).get("place")
        return place is None or place == self.place

    def conditions(self) -> list[str]:
        """The villager's current state: sick, cold, and wet or dry."""
        villager = self.villager
        states = []
        if villager.sickness > 0:
            states.append("sick")
        if villager.thirst <= 0:
            states.append("dehydrated")
        soaked = villager.wetness >= WET_THRESHOLD
        # A soaked villager feels cold even on a warm day; low temperature chills too.
        # A fire warms and dries, so it cancels the cold reading.
        if (soaked or self.temperature_c <= self.cfg["climate"]["cold_c"]) and not self.near_fire:
            states.append("cold")
        # Any dampness, or rain falling on the villager, reads wet; only a truly
        # dry villager under a dry sky reads dry. Soaking is what chills and drains.
        rained_on = self.weather == "rain" and not self.near_fire and self.place != "shelter"
        states.append("wet" if soaked or rained_on or villager.wetness > 0 else "dry")
        return states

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

    def note_place(self) -> str:
        """Where the villager is right now, as a note location: the specific place."""
        return self.place

    def note_accessible(self, place: str) -> bool:
        """A note can be read only where it was left: its place, or its zone for old notes."""
        zone = self.villager.zone
        if place == "boat":  # legacy notes written before places: the boat is at the coast
            return self.villager.boat and zone == "coast"
        if place in PLACE_ZONE:
            return place == self.place
        return place == zone

    def notes(self) -> list[dict]:
        """Every note in notes.txt, oldest first, with its place and file index."""
        if not self.notes_path.exists():
            return []
        entries = []
        for line in self.notes_path.read_text().splitlines():
            if not line.strip():
                continue
            note = parse_note(line) or {"day": 0, "clock": "", "place": "village", "text": line}
            note["index"] = len(entries)
            entries.append(note)
        return entries

    def _discover_notes(self) -> None:
        """Read the notes reachable from the current place, once each: they seed skill XP."""
        for note in self.notes():
            if note["index"] in self.discovered_notes or not self.note_accessible(note["place"]):
                continue
            self.discovered_notes.append(note["index"])
            text = note["text"].lower()
            for skill in SKILLS:
                if skill in text and skill_unlocked(self.villager.skills, skill):
                    self.villager.skills[skill] = self.villager.skills.get(skill, 0.0) + 5
            self._remember(f"read a note {PLACE_LABELS.get(note['place'], note['place'])}")

    def _write_note(self, text: str) -> None:
        with self.notes_path.open("a") as handle:
            handle.write(f"[day {self.day} {self.clock} · {self.note_place()}] {text}\n")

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

    def set_achievement(self, text: str) -> None:
        self.villager.achievement = text
        self.villager.achievements.append(text)
        self.villager.achievements = self.villager.achievements[-20:]

    def unlock_achievement(self, name: str, description: str) -> bool:
        """Record an achievement once; returns whether it was newly unlocked."""
        if name in self.villager.achievements:
            return False
        self.villager.achievement = f"{name}: {description}"
        self.villager.achievements.append(name)
        self.villager.achievements = self.villager.achievements[-20:]
        return True

    def _check_achievements(self) -> None:
        """Unlock every achievement whose predicate now holds, once each."""
        for name, (description, predicate) in ACHIEVEMENTS.items():
            if name in self.villager.achievements or not predicate(self):
                continue
            if not self.unlock_achievement(name, description):
                continue
            self._remember(f"achievement unlocked: {name}")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "achievement", "achievement": name})
            self._write_note(f"achievement unlocked: {name} ({description}).")

    # ---- world resources -------------------------------------------
    def stock(self, key: str) -> float:
        return self.resources[key]["amount"]

    def take(self, key: str, amount: float) -> float:
        resource = self.resources[key]
        got = min(amount, resource["amount"])
        resource["amount"] -= got
        return got

    def _water_source(self) -> str | None:
        """First water source with stock in the villager's zone."""
        for key, (_, zone) in WATER_SOURCES.items():
            if zone == self.villager.zone and key in self.resources and self.resources[key]["amount"] > 0:
                return key
        return None

    def resource_place(self, key: str) -> str | None:
        """The place a world resource belongs to, if it is place-bound."""
        return self.resources.get(key, {}).get("place")

    def _dirty_water(self) -> None:
        self.villager.sickness = min(
            100.0, self.villager.sickness + self.cfg["water"]["dirty_sickness_gain"])
        self._remember("felt sick after drinking untreated water")

    def _drink_salt(self) -> None:
        cfg = self.cfg["water"]
        self.villager.thirst = clamp(self.villager.thirst + cfg["sea_thirst"])
        self.villager.health = max(0.0, self.villager.health - cfg["sea_health"])
        self._dirty_water()

    def _material_candidates(self, zone: str) -> list[tuple[str, str, str]]:
        """Materials of a zone not yet approved, pending or dismissed: (id, resource key, item)."""
        approved = {key for key, _ in self.materials.get(zone, [])}
        candidates = []
        for key in self.resources:
            if not key.startswith(zone + ".") or key in HARVEST_RESOURCES or key in WATER_RESOURCES:
                continue
            if not self._here(key):
                continue
            proposal_id = f"material_{zone}_{key.split('.', 1)[1]}"
            if key in approved or proposal_id in self.pending or proposal_id in self.dismissed:
                continue
            candidates.append((proposal_id, key, material_item(key)))
        return candidates

    def _affordable(self, recipe: dict) -> bool:
        inventory = self.villager.inventory
        return all(inventory.get(item, 0) >= count
                   for item, count in recipe["ingredients"].items())

    def _consume(self, recipe: dict) -> None:
        inventory = self.villager.inventory
        for item, count in recipe["ingredients"].items():
            inventory[item] = inventory.get(item, 0) - count

    def _produce(self, recipe: dict) -> None:
        villager = self.villager
        if recipe.get("equipment"):
            setattr(villager, recipe["equipment"], True)
        for item, count in recipe.get("output", {}).items():
            villager.inventory[item] = villager.inventory.get(item, 0) + count

    def shelter_unlocked(self, shelter: dict) -> bool:
        requires = shelter.get("requires")
        return not requires or self.villager.skill_level(requires[0]) >= requires[1]

    def gather_action(self, item: str) -> str | None:
        """Action that can yield more of item, or None when it is out of reach."""
        if item == "wood":  # wood is harvested, not a collectable material
            return "chop" if self.villager.zone == "forest" else "go:forest"
        for key in self.resources:
            if material_item(key) != item:
                continue
            zone = key.split(".", 1)[0]
            if zone != self.villager.zone:
                return f"go:{zone}"
            place = self.resource_place(key)
            if place and place != self.place:
                return f"go:{place}"
            if any(key == approved for approved, _ in self.materials.get(zone, [])):
                return "collect"
            proposal_id = f"material_{zone}_{key.split('.', 1)[1]}"
            if proposal_id not in self.dismissed and proposal_id not in self.pending:
                return "explore"
        return None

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
        # The rain barrel is filled by the weather, not by a daily regrow rate.
        if self.weather == "rain" and "village.rainwater" in self.resources:
            rain = self.resources["village.rainwater"]
            rain["amount"] = min(
                rain["cap"], rain["amount"] + self.cfg["water"]["rain_capture_per_hour"] * hours)
        needs = self.cfg["needs"]
        climate = self.cfg["climate"]
        temperature = self.temperature_c
        # Rain wets, shelter only slows it (a tent or cabin still leaves you wet),
        # dry weather dries. The shelter only covers the villager where it stands,
        # so walk the interval block by block: an action can span a weather change.
        near_fire = self.near_fire
        shelter_multiplier = (
            climate["shelter_wet_multiplier"].get(villager.shelter, 1.0)
            if self.place == "shelter" else 1.0)
        block = WEATHER_BLOCK_HOURS * MINUTES_PER_HOUR
        end = self.time_min + minutes
        t = self.time_min
        while t < end:
            step = min(end - t, block - t % block)
            block_hours = step / MINUTES_PER_HOUR
            weather = weather_at(t // MINUTES_PER_DAY + 1, (t % MINUTES_PER_DAY) // MINUTES_PER_HOUR)
            if near_fire:
                villager.wetness = max(
                    0.0, villager.wetness - self.cfg["fire"]["dry_per_hour"] * block_hours)
            elif weather == "rain":
                villager.wetness = min(
                    100.0, villager.wetness + climate["rain_wet_per_hour"] * shelter_multiplier * block_hours)
            else:
                villager.wetness = max(0.0, villager.wetness - climate["dry_per_hour"] * block_hours)
            t += step
        if villager.wetness >= WET_THRESHOLD and not near_fire:
            villager.energy = max(0.0, villager.energy - climate["wet_energy_per_hour"] * hours)
        villager.hunger = max(0.0, villager.hunger - needs["hunger_per_hour"] * hours)
        thirst_rate = needs["thirst_per_hour"] * (
            climate["heat_thirst_multiplier"] if temperature >= climate["heat_c"] else 1.0)
        villager.thirst = max(0.0, villager.thirst - thirst_rate * hours)
        if temperature <= climate["cold_c"] and not near_fire:
            villager.energy = max(0.0, villager.energy - climate["cold_energy_per_hour"] * hours)
        if villager.hunger <= 0:
            villager.health -= needs["starve_health_per_hour"] * hours
        if villager.thirst <= 0:
            villager.health -= needs["thirst_health_per_hour"] * hours
        if villager.energy <= 0:
            villager.health -= needs["exhausted_health_per_hour"] * hours
        if villager.sickness > 0:
            villager.health -= villager.sickness * needs["sickness_health_per_hour"] * hours
            villager.sickness = max(
                0.0, villager.sickness - needs["sickness_recovery_per_hour"] * hours)
        self.time_min += minutes
        if villager.fire_zone and self.time_min >= villager.fire_until:
            villager.fire_zone = ""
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
            target = action.split(":", 1)[1]
            if target in PLACE_ZONE:
                zone = PLACE_ZONE[target]
                if zone != villager.zone:
                    return self._resolve(f"go:{zone}")
                if target == self.place or not self._place_accessible(target):
                    return self._resolve("rest")
                villager.place = target
                return PLACE_WALK_MINUTES, action, -energy_cfg["walk"] * PLACE_WALK_MINUTES / 60
            zone = target
            if zone == villager.zone or zone not in PLACES:
                return self._resolve("rest")
            multiplier = {
                "rain": self.cfg["climate"]["rain_walk_multiplier"],
                "fog": self.cfg["climate"]["fog_walk_multiplier"],
            }.get(self.weather, 1.0)
            if villager.wetness >= WET_THRESHOLD:
                multiplier *= self.cfg["climate"]["wet_walk_multiplier"]
            minutes = max(1, round(self._walk_minutes(villager.zone, zone) * multiplier))
            villager.zone = zone
            villager.place = DEFAULT_PLACE[zone]
            load = villager.carried_weight() / villager.carry_capacity()
            cost = energy_cfg["walk"] * minutes / 60 * (1 + load)
            return minutes, action, -cost

        if action == "drink":
            water_cfg = self.cfg["water"]
            if villager.inventory.get("clean_water", 0) > 0:
                villager.inventory["clean_water"] -= 1
                villager.thirst = 100.0
                return water_cfg["drink_minutes"], "drink", 0.0
            if villager.inventory.get("water", 0) > 0:
                villager.inventory["water"] -= 1
                villager.thirst = 100.0
                self._dirty_water()
                return water_cfg["drink_minutes"], "drink:raw", 0.0
            if villager.inventory.get("salt_water", 0) > 0:
                villager.inventory["salt_water"] -= 1
                self._drink_salt()
                return water_cfg["drink_minutes"], "drink:sea", 0.0
            source = self._water_source()
            if not source:
                return self._resolve("go:village")
            if not self._here(source):
                return self._resolve(f"go:{self.resource_place(source)}")
            if WATER_SOURCES[source][0] == "salt":
                self._drink_salt()
                return water_cfg["drink_minutes"], "drink:sea", 0.0
            self.take(source, 1.0)
            villager.thirst = 100.0
            if WATER_SOURCES[source][0] == "raw":
                self._dirty_water()
            return water_cfg["drink_minutes"], "drink", 0.0

        if action == "fill":
            source = self._water_source()
            if not source:
                return self._resolve("go:village")
            if not self._here(source):
                return self._resolve(f"go:{self.resource_place(source)}")
            got = int(self.take(source, self.cfg["water"]["carry_amount"]))
            if got <= 0:
                return self._resolve("rest")
            item = WATER_ITEM[WATER_SOURCES[source][0]]
            villager.inventory[item] = villager.inventory.get(item, 0) + got
            return self.cfg["water"]["fill_minutes"], "fill", -energy_cfg["fill"]

        if action == "boil":
            water_cfg = self.cfg["water"]
            if not self.near_fire or villager.inventory.get("sticks", 0) < water_cfg["boil_sticks"]:
                return self._resolve("rest")
            for item in ("water", "salt_water"):
                if villager.inventory.get(item, 0) > 0:
                    villager.inventory[item] -= 1
                    villager.inventory["sticks"] -= water_cfg["boil_sticks"]
                    villager.inventory["clean_water"] = villager.inventory.get("clean_water", 0) + 1
                    return water_cfg["boil_minutes"], "boil", -energy_cfg["boil"]
            return self._resolve("rest")

        if action == "eat":
            needs = self.cfg["needs"]
            if villager.inventory.get("meal", 0) > 0:
                villager.inventory["meal"] -= 1
                villager.hunger = clamp(villager.hunger + MEAL_HUNGER)
                villager.raw_streak = 0
                return 10, "eat", energy_cfg["meal"] / 60 * 10
            for item in ("food", "meat", "fish"):
                if villager.inventory.get(item, 0) > 0:
                    villager.inventory[item] -= 1
                    villager.hunger = clamp(villager.hunger + RAW_HUNGER)
                    villager.raw_streak += 1
                    if villager.raw_streak >= needs["raw_sick_after"]:
                        villager.raw_streak = 0
                        if villager.sickness <= 0:
                            villager.sickness = needs["raw_sickness_gain"]
                            self._remember("felt mildly sick after eating raw food")
                    return 10, "eat", energy_cfg["meal"] / 60 * 10
            return self._resolve("rest")

        if action == "sleep":
            if not self.is_night:
                return self._resolve("nap")
            if villager.zone == "village" and villager.shelter and self.place != "shelter":
                return self._resolve("go:shelter")
            minutes = min(self._minutes_to_morning(), 60)
            rates = energy_cfg["sleep_shelter_hour"]
            rate = rates.get(villager.shelter, energy_cfg["sleep_hour"]) \
                if self.place == "shelter" else energy_cfg["sleep_hour"]
            return minutes, "sleep", rate * minutes / 60

        if action == "nap":
            return 60, "nap", energy_cfg["nap_hour"]

        if action == "rest":
            return 60, "rest", energy_cfg["rest_hour"]

        if action == "make_fire":
            fire = self.cfg["fire"]
            if self.place == "sea" or villager.inventory.get("sticks", 0) < fire["sticks"]:
                return self._resolve("rest")
            villager.inventory["sticks"] -= fire["sticks"]
            villager.fire_zone = villager.zone
            villager.fire_place = self.place
            villager.fire_until = self.time_min + fire["minutes"]
            self._gain_skill("firemaking", fire["skill_xp"])
            self._remember("made a fire")
            return 30, "make_fire", -energy_cfg["make_fire"]

        if action == "chop":
            if villager.zone != "forest":
                return self._resolve("go:forest")
            if self.place != "clearing":
                return self._resolve("go:clearing")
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
            if self.place != "clearing":
                return self._resolve("go:clearing")
            food = self.take("forest.wild_food", 3.0)
            if food <= 0:
                return self._resolve("rest")
            villager.inventory["food"] += int(food)
            self._gain_skill("foraging", 3)
            return 30, "gather", -2

        if action == "collect":
            materials = [(key, item) for key, item in (self.materials.get(villager.zone) or [])
                         if self._here(key)]
            if not materials:
                away = next((self.resource_place(key) for key, _ in (self.materials.get(villager.zone) or [])
                             if self.resource_place(key) and self.resource_place(key) != self.place), None)
                if away:
                    return self._resolve(f"go:{away}")
                return self._resolve("rest")
            collected = False
            for key, item in materials:
                if key not in self.resources:
                    continue
                got = self.take(key, 2.0)
                if got > 0:
                    villager.inventory[item] = villager.inventory.get(item, 0) + int(got)
                    collected = True
            if not collected:
                return self._resolve("rest")
            self._gain_skill("foraging", 2)
            return 30, "collect", -2

        if action == "hunt":
            if villager.zone != "forest":
                return self._resolve("go:forest")
            if self.place != "trail":
                return self._resolve("go:trail")
            villager.inventory["meat"] += 2
            self._gain_skill("hunting", 5)
            self._gain_strength(2)
            return 120, "hunt", -energy_cfg["hunt"]

        if action == "fish":
            if not villager.boat:
                return self._resolve("rest")
            if villager.zone != "coast":
                return self._resolve("go:coast")
            if self.place != "sea":
                return self._resolve("go:sea")
            caught = self.take("coast.fish", 3.0)
            if caught <= 0:
                return self._resolve("rest")
            villager.inventory["fish"] += int(caught)
            self._gain_skill("fishing", 3)
            return 60, "fish", -energy_cfg["fish"]

        if action == "farm":
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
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
            if self.place != "square":
                return self._resolve("go:square")
            recipe = self.recipes.get("axe")
            if villager.axe or not recipe or not self._affordable(recipe):
                return self._resolve("rest")
            self._consume(recipe)
            villager.axe = True
            self._gain_skill("building", 3)
            self._gain_skill("engineering", 2)
            return 30, "craft_axe", -3

        if action == "build_boat":
            if villager.zone not in ("beach", "village"):
                return self._resolve("go:beach")
            recipe = self.recipes.get("boat")
            if villager.boat or not recipe or not self._affordable(recipe):
                return self._resolve("rest")
            self._consume(recipe)
            villager.boat = True
            self._gain_skill("building", 5)
            self._gain_skill("engineering", 4)
            self._remember("built a boat")
            return 180, "build_boat", -10

        if action == "build_shelter":
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
            entry = next_shelter(villager.shelter)
            if not entry or not self.shelter_unlocked(entry[1]) or not self._affordable(entry[1]):
                return self._resolve("rest")
            tier, shelter = entry
            self._consume(shelter)
            villager.shelter = tier
            self._gain_skill("building", 5)
            self._gain_skill("engineering", 4)
            self._remember(f"built a {shelter['name']}")
            return 240, f"build_shelter:{tier}", -12

        if action == "craft":
            for recipe_id, recipe in self.recipes.items():
                if recipe.get("equipment") and getattr(villager, recipe["equipment"]):
                    continue
                if not (recipe.get("output") or recipe.get("equipment")) or not self._affordable(recipe):
                    continue
                if recipe["kind"] == "cook":
                    # Cooking needs a lit fire here and the cooking skill; it can happen in any zone.
                    if not (self.near_fire and skill_unlocked(villager.skills, "cooking")):
                        continue
                elif villager.zone != "village" or self.place != "square":
                    continue
                self._consume(recipe)
                self._produce(recipe)
                if recipe["kind"] == "cook":
                    villager.meals_cooked += 1
                skill = "cooking" if recipe["kind"] == "cook" else "crafting"
                self._gain_skill(skill, 3)
                return 60, f"craft:{recipe_id}", -5
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
            return self._resolve("rest")

        if action == "experiment":
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
            items = sorted(item for item, count in villager.inventory.items() if count > 0)
            if len(items) < 2:
                return self._resolve("rest")
            chosen = sorted(self.rng.sample(items, min(3, len(items))))
            signature = set(chosen)
            known = list(self.recipes.values()) + list(self.pending.values())
            if any(set(recipe["ingredients"]) == signature for recipe in known):
                return self._resolve("rest")
            recipe_id = "recipe_" + "_".join(chosen)
            recipe = self._derive_recipe(recipe_id, chosen)
            self.pending[recipe_id] = recipe
            self._remember(f"proposed recipe {recipe['name']}")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "recipe_proposed", "recipe": recipe_id})
            self._gain_skill("crafting", 2)
            return 60, "experiment", -5

        if action == "explore":
            candidates = self._material_candidates(villager.zone)
            if not candidates:
                return self._resolve("rest")
            proposal_id, resource, item = candidates[0]
            self.pending[proposal_id] = {"name": item, "kind": "material",
                                         "zone": villager.zone, "resource": resource, "item": item}
            self._remember(f"found new material {item} in the {villager.zone}")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "material_proposed", "material": proposal_id})
            return 30, "explore", -2

        return self._resolve("rest")

    @staticmethod
    def _derive_recipe(recipe_id: str, chosen: list[str]) -> dict:
        ingredients = {item: 1 for item in chosen}
        name = " ".join(chosen)
        if any(item in FOOD_ITEMS for item in chosen):
            return {"name": f"cooked {name}", "kind": "cook",
                    "ingredients": ingredients, "output": {"meal": 1}}
        if "stones" in chosen and "sticks" in chosen:
            return {"name": "stone axe", "kind": "craft",
                    "ingredients": ingredients, "equipment": "axe"}
        return {"name": f"{name} bundle", "kind": "craft",
                "ingredients": ingredients, "output": {"bundle": 1}}

    def act(self, action: str) -> dict | None:
        villager = self.villager
        if not villager.alive:
            return None
        inventory_before = dict(villager.inventory)
        start_zone = villager.zone
        minutes, performed, energy_delta = self._resolve(action)
        gained = {
            key: villager.inventory[key] - inventory_before.get(key, 0)
            for key in villager.inventory
            if villager.inventory[key] != inventory_before.get(key, 0)
        }
        self._advance(minutes)
        self._discover_notes()
        villager.energy = clamp(villager.energy + energy_delta)
        villager.health = clamp(villager.health)
        villager.hunger = clamp(villager.hunger)
        villager.thirst = clamp(villager.thirst)
        detail = self._describe(performed, minutes, gained, villager.zone)
        if villager.sickness > 0:
            detail += " (mild sickness)"
        record = {
            "day": self.day,
            "clock": self.clock,
            "name": villager.name,
            "zone": villager.zone,
            "place": self.place,
            "action": performed,
            "detail": detail,
            "sickness": round(villager.sickness, 1),
            "wetness": round(villager.wetness, 1),
            "conditions": self.conditions(),
            "minutes": minutes,
            "distance": (RUN_SPEED if "run" in performed else WALK_SPEED) * self._walk_minutes(start_zone, villager.zone) if performed.startswith("go:") and start_zone != villager.zone else 0.0,
            "health": round(villager.health, 1),
            "energy": round(villager.energy, 1),
            "hunger": round(villager.hunger, 1),
            "thirst": round(villager.thirst, 1),
            "temperature": self.temperature_c,
            "weather": self.weather,
            "wood": villager.inventory["wood"],
            "food": sum(villager.inventory.get(k, 0) for k in ("food", "meat", "fish", "meal")),
        }
        self._append_log(record)
        if performed.startswith("go:"):
            self._append_log({"day": self.day, "clock": self.clock, "event": "arrival",
                              "zone": villager.zone, "place": self.place})
        print(self._format(record))
        self._check_achievements()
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
            target = action.split(":", 1)[1]
            if target in PLACE_ZONE:
                return f"moved to {target} ({minutes} min)"
            return f"walked to {zone} ({minutes} min)"
        labels = {
            "drink": "drank water", "drink:raw": "drank untreated water",
            "drink:sea": "drank sea water", "fill": "filled water", "boil": "boiled water",
            "eat": "ate food", "sleep": "slept",
            "nap": "napped", "rest": "rested", "chop": "chopped wood",
            "gather": "gathered plants", "hunt": "hunted", "fish": "fished",
            "farm": "farmed crops", "craft_axe": "crafted an axe",
            "build_boat": "built a boat", "make_fire": "made a fire",
            "collect": "collected materials", "experiment": "experimented", "explore": "explored for materials",
        }
        if action.startswith("craft:"):
            label = "crafted " + action.split(":", 1)[1].replace("_", " ")
        elif action.startswith("build_shelter:"):
            label = "built a " + action.split(":", 1)[1]
        else:
            label = labels.get(action, action)
        text = f"{label} {minutes} min"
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
            "temperature": self.temperature_c,
            "weather": self.weather,
            "conditions": self.conditions(),
            "time_min": self.time_min,
            "config": self.cfg,
            "villager": asdict(self.villager),
            "resources": {key: dict(res) for key, res in self.resources.items()},
            "recipes": self.recipes,
            "pending": self.pending,
            "materials": self.materials,
            "dismissed": self.dismissed,
            "discovered_notes": self.discovered_notes,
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
            if inventory.get("clean_water", 0) > 0:
                return "drink"
            if inventory.get("water", 0) > 0 or inventory.get("salt_water", 0) > 0:
                if sim.near_fire and inventory.get("sticks", 0) >= sim.cfg["water"]["boil_sticks"]:
                    return "boil"
                return "drink"
            source = sim._water_source()
            if source:
                return "drink" if WATER_SOURCES[source][0] == "clean" else "fill"
            return "go:village"
        if villager.hunger < 35:
            if any(inventory.get(item, 0) > 0 for item in FOOD_ITEMS):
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
        if villager.sickness > 0:
            return "rest"
        if villager.energy < 15:
            return "nap" if sim.is_night else "rest"
        # Warm up when cold, or light/train a fire so a meal can be cooked.
        fire_cost = sim.cfg["fire"]["sticks"]
        cook_ready = any(recipe["kind"] == "cook" and recipe.get("output") and sim._affordable(recipe)
                         for recipe in sim.recipes.values())
        cooking_unlocked = skill_unlocked(villager.skills, "cooking")
        if not sim.near_fire and ("cold" in sim.conditions() or cook_ready):
            if sim.place == "sea":
                return "go:shore"
            if inventory.get("sticks", 0) >= fire_cost:
                return "make_fire"
            if any(key.endswith(".sticks") and res["amount"] > 0 for key, res in sim.resources.items()):
                gather = sim.gather_action("sticks")
                if gather:
                    return gather
        axe = sim.recipes.get("axe")
        if not villager.axe and axe:
            if sim._affordable(axe):
                return "craft_axe" if villager.zone == "village" else "go:village"
            for item, zone in (("sticks", "forest"), ("stones", "beach")):
                if inventory.get(item, 0) < axe["ingredients"].get(item, 0):
                    return "collect" if villager.zone == zone else f"go:{zone}"
        boat = sim.recipes.get("boat")
        if not villager.boat and boat and sim._affordable(boat):
            return "build_boat" if villager.zone in ("beach", "village") else "go:beach"
        shelter = next_shelter(villager.shelter)
        if shelter and sim.shelter_unlocked(shelter[1]):
            info = shelter[1]
            if sim._affordable(info):
                return "build_shelter" if villager.zone == "village" else "go:village"
            for item, count in info["ingredients"].items():
                if inventory.get(item, 0) < count:
                    gather = sim.gather_action(item)
                    if gather:
                        return gather
        if not sim.pending and villager.energy > 40 and sim.rng.random() < 0.1:
            if sum(1 for count in inventory.values() if count > 0) >= 2:
                return "experiment" if villager.zone == "village" else "go:village"
        if not sim.pending and villager.energy > 40 and sim.rng.random() < 0.15:
            if sim._material_candidates(villager.zone):
                return "explore"
        cookable = any(recipe["kind"] == "cook" and recipe.get("output") and sim._affordable(recipe)
                       and sim.near_fire and cooking_unlocked
                       for recipe in sim.recipes.values())
        craftable = any(recipe["kind"] != "cook" and recipe.get("output") and sim._affordable(recipe)
                        for recipe in sim.recipes.values())
        if cookable:
            return "craft"
        if craftable:
            return "craft" if villager.zone == "village" else "go:village"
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
