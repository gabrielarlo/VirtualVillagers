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
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path

from map_config import (DISPLAY_RADIUS, PLACE_CELLS, TOTEM_CELL, fish_yield, footprint,
                        is_habitable, shelter_capacity, shelter_footprint, shelter_storage,
                        spiral_cells, speed_factor, walk_minutes as _cell_walk_minutes)
from options import Option, deduce_all
from village_time import DAYS_PER_MONTH, MONTHS_PER_YEAR, month_of

MINUTES_PER_HOUR = 60
MINUTES_PER_DAY = 1440
DAYS_PER_YEAR = DAYS_PER_MONTH * MONTHS_PER_YEAR
WALK_SPEED = 20.0  # meters per minute
RUN_SPEED = 40.0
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
    "herbalism": (None, 0),
    "leadership": (None, 0),
    "mining": (None, 0),
    "engineering": ("building", 2),
    "cooking": ("firemaking", 1),
    "governance": ("leadership", 1),
}
SKILLS = tuple(SKILL_TREE)
assert all(parent is None or parent in SKILL_TREE for parent, _ in SKILL_TREE.values()), "SKILL_TREE has an unknown parent"
UNIT_WEIGHT = {"wood": 2.0, "wild_food": 0.5, "crop": 0.5, "meat": 1.0, "fish": 0.5, "salted_meat": 1.0, "salted_fish": 0.5,
               "smoked_meat": 1.0, "smoked_fish": 0.5,
               "sticks": 0.5, "stones": 1.5, "shells": 0.2, "meal": 1.0,
               "fiber": 0.2, "clay": 1.0, "driftwood": 1.5, "reeds": 0.3,
               "water": 1.0, "clean_water": 1.0, "salt_water": 1.0, "spoiled_food": 0.5,
               "herbs": 0.2, "poultice": 0.1, "salve": 0.2, "tonic": 0.3,
               "bandage": 0.1, "herbal_tea": 0.3,
               "fruit": 0.3, "grain": 0.2, "seeds": 0.05,
               "copper_ore": 1.5, "iron_ore": 2.0, "coal": 0.5,
               "copper_ingot": 1.5, "iron_ingot": 2.0, "gem": 0.2, "salt": 0.2}
ITEMS = tuple(UNIT_WEIGHT)
FOOD_ITEMS = ("wild_food", "crop", "meat", "fish", "salted_meat", "salted_fish", "smoked_meat", "smoked_fish", "meal", "fruit")
SPOILED_ITEM = "spoiled_food"
# Perishable item -> hours from fresh (100) to spoiled (0). Salted last 4x, smoked 8x the raw ones.
SPOIL_HOURS = {"wild_food": 48, "crop": 48, "meat": 36, "fish": 24, "meal": 12, "fruit": 48,
               "salted_meat": 144, "salted_fish": 96, "smoked_meat": 288, "smoked_fish": 192}
# Curing with salt or smoking over a fire turns a raw stack into its preserved item.
CURE_MAP = {"meat": "salted_meat", "fish": "salted_fish"}
SMOKE_MAP = {"meat": "smoked_meat", "fish": "smoked_fish"}
PRESERVED_ITEMS = tuple(CURE_MAP.values()) + tuple(SMOKE_MAP.values())
RAW_HUNGER = 40
MEAL_HUNGER = 70
PLANT_HUNGER = 20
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
    "grain_meal": {"name": "grain porridge", "kind": "cook",
                   "ingredients": {"grain": 2}, "output": {"meal": 1}},
    # Gear for hunting, fishing and processing meat/fish. After the cooks so a
    # villager by a fire cooks a meal before crafting another tool.
    "spear": {"name": "spear", "kind": "craft",
              "ingredients": {"wood": 1, "sticks": 1, "stones": 1}, "equipment": "spear"},
    "bow": {"name": "bow", "kind": "craft",
            "ingredients": {"wood": 1, "fiber": 2}, "equipment": "bow"},
    "fishing_rod": {"name": "fishing rod", "kind": "craft",
                    "ingredients": {"sticks": 2, "shells": 1}, "equipment": "fishing_rod"},
    "knife": {"name": "knife", "kind": "craft",
              "ingredients": {"stones": 1, "sticks": 1}, "equipment": "knife"},
    # The hammer is the tool for big work: boats and shelters from the hut up.
    "hammer": {"name": "hammer", "kind": "craft",
               "ingredients": {"wood": 2, "stones": 2}, "equipment": "hammer"},
    # The base pickaxe: the cave needs it, and forge_pickaxe upgrades its tier.
    "pickaxe": {"name": "pickaxe", "kind": "craft",
                "ingredients": {"stones": 3, "sticks": 2}, "equipment": "pickaxe"},
    # Cart builds are their own actions; these recipes only price them.
    "sled": {"name": "sled", "kind": "craft", "ingredients": {"wood": 6, "sticks": 2}},
    "wheeled_cart": {"name": "wheeled cart", "kind": "craft",
                     "ingredients": {"wood": 12, "sticks": 4, "stones": 2}},
}
# Cooks anyone can do without the cooking skill: simple preparations.
SIMPLE_COOKS = frozenset({"grain_meal"})
# Remedies in tier order: id -> name, herbalism level needed, ingredients, and
# the sickness it cures plus the health it restores. Brewed at the square, used
# by treat anywhere.
REMEDIES = {
    "bandage": {"name": "fiber bandage", "herbalism": 0, "ingredients": {"fiber": 2},
                "cure": 5.0, "health": 3.0},
    "poultice": {"name": "herb poultice", "herbalism": 0, "ingredients": {"herbs": 1},
                 "cure": 15.0, "health": 0.0},
    "salve": {"name": "herb salve", "herbalism": 1, "ingredients": {"herbs": 2},
              "cure": 40.0, "health": 5.0},
    "herbal_tea": {"name": "herbal tea", "herbalism": 1, "fire": True,
                   "ingredients": {"herbs": 1, "clean_water": 1}, "cure": 20.0, "health": 5.0},
    "tonic": {"name": "herb tonic", "herbalism": 2,
              "ingredients": {"herbs": 3, "clean_water": 1}, "cure": 100.0, "health": 20.0},
}
REMEDY_ORDER = ("bandage", "poultice", "herbal_tea", "salve", "tonic")
# Uses a crafted tool lasts before it breaks.
TOOL_DURABILITY = {"axe": 20, "boat": 30, "spear": 12, "bow": 15, "fishing_rod": 15, "knife": 20,
                   "hammer": 80, "pickaxe": 25}
# Hunting methods: the gear or materials each one needs, and the success chance
# at hunting level 0 that grows per level (capped). A failed attempt still takes
# the time, spends the gear/materials and earns some practice.
HUNT_METHODS = {
    "trap": {"name": "trap", "tool": None, "spends": {"sticks": 1, "fiber": 1},
             "base": 0.40, "per_level": 0.05, "yield": 1.0, "minutes": 90,
             "energy": 6, "xp": 3},
    "bow": {"name": "bow and arrow", "tool": "bow", "spends": {},
            "base": 0.55, "per_level": 0.05, "yield": 1.5, "minutes": 90,
            "energy": 8, "xp": 4},
    "spear": {"name": "spear", "tool": "spear", "spends": {},
              "base": 0.70, "per_level": 0.05, "yield": 2.0, "minutes": 120,
              "energy": 12, "xp": 5},
}
HUNT_ORDER = ("trap", "bow", "spear")
MAX_HUNT_CHANCE = 0.95
# Carts are pulled equipment, not inventory: the type sets capacity, drag and wear.
CART_TYPES = {
    "sled": {"name": "sled", "capacity": 20.0, "drag": 1.35, "durability": 12},
    "wheeled": {"name": "wheeled cart", "capacity": 40.0, "drag": 1.0, "durability": 40},
}
# Pickaxe tiers: the tool ladder gated by mining level. Each tier is a durability
# cap and what it can break; the ingredients upgrade from the previous one.
PICKAXE_TIERS = {
    "stone": {"name": "stone pickaxe", "durability": 25, "mining": 0,
              "ingredients": {"stones": 3, "sticks": 2}},
    "copper": {"name": "copper pickaxe", "durability": 50, "mining": 2,
               "ingredients": {"copper_ingot": 2, "sticks": 2}},
    "iron": {"name": "iron pickaxe", "durability": 80, "mining": 4,
             "ingredients": {"iron_ingot": 2, "sticks": 2}},
}
PICKAXE_ORDER = ("stone", "copper", "iron")
# Ore veins, richest first: what a mining action can break once the requirements
# are met. A vein is a world resource, so it depletes for good (regrow 0).
MINE_VEINS = (
    {"id": "gem", "resource": "forest.gem", "item": "gem", "mining": 8,
     "pickaxe": "iron", "light": True, "yield": 1.0, "minutes": 120, "energy": 14, "xp": 10},
    {"id": "iron", "resource": "forest.iron_ore", "item": "iron_ore", "mining": 3,
     "pickaxe": "copper", "light": True, "yield": 1.0, "minutes": 90, "energy": 12, "xp": 7},
    {"id": "copper", "resource": "forest.copper_ore", "item": "copper_ore", "mining": 0,
     "pickaxe": "stone", "light": False, "yield": 2.0, "minutes": 60, "energy": 8, "xp": 4},
)
# Shelter variants: the single source of truth. The efficient ("crude": False)
# variants form the upgrade ladder; crude ones are same-tier alternatives the
# Villager can build without a blueprint. requires = (skill, level) or None.
SHELTER_VARIANTS = (
    {"id": "bush_tent", "name": "bush tent", "tier": 0, "crude": True,
     "ingredients": {"sticks": 4, "fiber": 2}, "requires": None,
     "build_hours": 1, "durability": 15},
    {"id": "tent", "name": "tent", "tier": 0, "crude": False,
     "ingredients": {"sticks": 8, "stones": 2}, "requires": None,
     "build_hours": 4, "durability": 30},
    {"id": "driftwood_hut", "name": "driftwood hut", "tier": 1, "crude": True,
     "ingredients": {"driftwood": 8, "sticks": 4}, "requires": ("building", 1),
     "build_hours": 10, "durability": 50},
    {"id": "cabin", "name": "cabin", "tier": 1, "crude": False,
     "ingredients": {"wood": 10, "sticks": 4}, "requires": ("building", 1),
     "build_hours": 12, "durability": 60},
    {"id": "cottage", "name": "cottage", "tier": 2, "crude": False,
     "ingredients": {"wood": 16, "clay": 4}, "requires": ("building", 2),
     "build_hours": 24, "durability": 90},
    {"id": "stone_house", "name": "stone house", "tier": 3, "crude": False,
     "ingredients": {"stones": 20, "wood": 8, "clay": 6}, "requires": ("building", 3),
     "build_hours": 36, "durability": 120},
    {"id": "clay_house", "name": "clay house", "tier": 4, "crude": False,
     "ingredients": {"clay": 20, "stones": 8, "wood": 12}, "requires": ("building", 4),
     "build_hours": 48, "durability": 150},
)
SHELTER_BY_ID = {variant["id"]: variant for variant in SHELTER_VARIANTS}
# Shelter durability per variant, spent by the day (weather exposure).
SHELTER_DURABILITY = {variant["id"]: variant["durability"] for variant in SHELTER_VARIANTS}
# Below this fraction of max durability an item is in its repair period.
REPAIR_BELOW = 0.25
# The efficient variants in upgrade order: (id, info).
SHELTERS = tuple((variant["id"], variant) for variant in SHELTER_VARIANTS if not variant["crude"])
SHELTER_ORDER = tuple(shelter_id for shelter_id, _ in SHELTERS)
# Minutes of work per build action, and how much a helper adds to it.
SHELTER_WORK_MINUTES = 60
SHELTER_HELP_FRACTION = 0.25
SHELTER_MAX_HELPERS = 3


def shelter_tier(shelter: str | None) -> int:
    """Tier of a shelter variant, -1 when the Villager has none."""
    return SHELTER_BY_ID.get(shelter, {}).get("tier", -1)


def build_tool(target: str, tier: int = 0) -> str | None:
    """The tool a build or repair of this target needs: a hammer for big work."""
    if target == "shelter":
        return "hammer" if tier >= 1 else None
    return "hammer" if target == "boat" else None


def next_shelter(current: str | None) -> tuple[str, dict] | None:
    """The next efficient shelter, mapping crude variants to their tier first."""
    if current in SHELTER_ORDER:
        start = SHELTER_ORDER.index(current) + 1
    else:
        tier = max(shelter_tier(current), 0)
        start = next((i for i, shelter_id in enumerate(SHELTER_ORDER)
                      if SHELTER_BY_ID[shelter_id]["tier"] >= tier), len(SHELTER_ORDER))
    return SHELTERS[start] if start < len(SHELTERS) else None


# Zone materials: zone -> ((world resource key, inventory item), ...).
ZONE_MATERIALS = {
    "forest": (("forest.sticks", "sticks"), ("forest.fruit", "fruit")),
    "village": (("village.grain", "grain"),),
    "beach": (("beach.stones", "stones"), ("beach.shells", "shells"), ("beach.salt", "salt")),
}
# Resources consumed by a harvest action: never material candidates, so collect
# does not compete with chop, gather, fish or farm.
HARVEST_RESOURCES = {"forest.wood", "forest.wild_food", "coast.fish", "village.crops",
                     "forest.copper_ore", "forest.iron_ore", "forest.gem"}
# Mining tailings are a world-impact pile at the cave, never a collectable material.
TAILINGS_RESOURCE = "forest.tailings"
# Resource suffix -> inventory item when a material is discovered by exploring.
MATERIAL_ITEMS = {"wild_food": "wild_food", "crops": "crop"}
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
WELL_SOURCE = "well"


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
    "Prospector": ("mined a gem", lambda sim: sim.villager.inventory.get("gem", 0) > 0),
}

# Persona traits: at most TRAITS_PER_VILLAGER are rolled for each new villager
# from one global pool. Each trait is a named bundle of effect multipliers the
# engine reads through Villager.trait_effect; a missing key means 1.0 (no change).
# A trait's `archetype` selects the skill(s) whose XP it accelerates (absent = every skill).

# Archetype -> the skill(s) it trains. Every skill in SKILLS is covered, so a
# trait's matching skill comes from its archetype instead of being repeated.
ARCHETYPE_SKILLS = {
    "hunter": ("hunting",),
    "fisher": ("fishing",),
    "farmer": ("farming", "foraging"),
    "builder": ("building", "engineering", "mining"),
    "healer": ("herbalism",),
    "leader": ("cooking", "leadership", "governance"),
    "crafter": ("crafting",),
    "firekeeper": ("firemaking",),
}
assert {skill for skills in ARCHETYPE_SKILLS.values() for skill in skills} == set(SKILLS), \
    "every skill needs an archetype in ARCHETYPE_SKILLS"
TRAITS_PER_VILLAGER = 3
# Spawn names: the generative model invents a gender-matched first name when one
# is selected; these pools are the offline fallback, 10 names per gender.
NAMES = {
    "female": ["Ada", "Cora", "Eira", "Hana", "Iris", "Lila", "Mira", "Nina", "Rosa", "Vera"],
    "male": ["Bram", "Dane", "Finn", "Hugo", "Ivan", "Joss", "Leon", "Milo", "Otto", "Theo"],
}
TRAITS = {
    # hunter
    "keen hunter": {"archetype": "hunter", "effects": {"yield": 1.25, "skill": 1.25}},
    "explorer": {"archetype": "hunter", "effects": {"walk": 0.85, "skill": 1.15}},
    "night owl": {"archetype": "hunter", "effects": {"energy": 1.15, "skill": 1.1}},
    "tracker": {"archetype": "hunter", "effects": {"walk": 0.9, "skill": 1.1}},
    "silent step": {"archetype": "hunter", "effects": {"walk": 0.95, "energy": 1.05, "skill": 1.05}},
    "steady aim": {"archetype": "hunter", "effects": {"yield": 1.2, "skill": 1.1}},
    "predator instinct": {"archetype": "hunter", "effects": {"yield": 1.15, "strength": 1.1, "skill": 1.15}},
    "spear hand": {"archetype": "hunter", "effects": {"strength": 1.25, "skill": 1.1}},
    "patient stalker": {"archetype": "hunter", "effects": {"energy": 1.1, "skill": 1.05}},
    "wilderness sense": {"archetype": "hunter", "effects": {"thirst": 0.9, "skill": 1.1}},
    # fisher
    "angler": {"archetype": "fisher", "effects": {"yield": 1.25, "skill": 1.25}},
    "calm waters": {"archetype": "fisher", "effects": {"energy": 1.05, "skill": 1.05}},
    "strong pull": {"archetype": "fisher", "effects": {"strength": 1.15, "skill": 1.1}},
    "tide reader": {"archetype": "fisher", "effects": {"walk": 0.95, "skill": 1.1}},
    "net mender": {"archetype": "fisher", "effects": {"yield": 1.1, "skill": 1.15}},
    "sea legs": {"archetype": "fisher", "effects": {"sickness_recovery": 1.2, "skill": 1.05}},
    "patient line": {"archetype": "fisher", "effects": {"energy": 1.1, "skill": 1.05}},
    "quick cast": {"archetype": "fisher", "effects": {"skill": 1.15}},
    "shell collector": {"archetype": "fisher", "effects": {"yield": 1.1, "skill": 1.1}},
    "storm sailor": {"archetype": "fisher", "effects": {"thirst": 0.95, "health_loss": 0.95, "skill": 1.1}},
    # farmer
    "forager": {"archetype": "farmer", "effects": {"yield": 1.25, "skill": 1.15}},
    "heat resistant": {"archetype": "farmer", "effects": {"thirst": 0.85, "skill": 1.1}},
    "green thumb": {"archetype": "farmer", "effects": {"yield": 1.15, "skill": 1.15}},
    "early riser": {"archetype": "farmer", "effects": {"energy": 1.1, "skill": 1.1}},
    "soil sense": {"archetype": "farmer", "effects": {"skill": 1.2}},
    "hardy": {"archetype": "farmer", "effects": {"health_loss": 0.9, "skill": 1.05}},
    "irrigator": {"archetype": "farmer", "effects": {"thirst": 0.9, "skill": 1.1}},
    "patient grower": {"archetype": "farmer", "effects": {"energy": 1.05, "skill": 1.05}},
    "harvest hand": {"archetype": "farmer", "effects": {"yield": 1.2, "skill": 1.15}},
    "seed keeper": {"archetype": "farmer", "effects": {"skill": 1.1}},
    # builder
    "burly": {"archetype": "builder", "effects": {"strength": 1.4, "skill": 1.2}},
    "steady hands": {"archetype": "builder", "effects": {"skill": 1.15}},
    "strong back": {"archetype": "builder", "effects": {"strength": 1.3, "skill": 1.1}},
    "detail eye": {"archetype": "builder", "effects": {"skill": 1.1}},
    "tireless": {"archetype": "builder", "effects": {"energy": 1.15, "skill": 1.05}},
    "tool wise": {"archetype": "builder", "effects": {"strength": 1.1, "skill": 1.1}},
    "stone setter": {"archetype": "builder", "effects": {"strength": 1.15, "skill": 1.1}},
    "planner": {"archetype": "builder", "effects": {"walk": 0.95, "skill": 1.1}},
    "careful": {"archetype": "builder", "effects": {"health_loss": 0.9, "skill": 1.05}},
    "efficient": {"archetype": "builder", "effects": {"energy": 1.05, "skill": 1.15}},
    # healer
    "high health resistance": {"archetype": "healer", "effects": {"health_loss": 0.5, "skill": 1.2}},
    "iron stomach": {"archetype": "healer", "effects": {"sickness_recovery": 1.5, "skill": 1.1}},
    "herb lore": {"archetype": "healer", "effects": {"yield": 1.15, "skill": 1.15}},
    "gentle hands": {"archetype": "healer", "effects": {"skill": 1.15}},
    "calm mind": {"archetype": "healer", "effects": {"energy": 1.05, "skill": 1.05}},
    "immune": {"archetype": "healer", "effects": {"health_loss": 0.85, "skill": 1.05}},
    "observant": {"archetype": "healer", "effects": {"walk": 0.95, "skill": 1.1}},
    "restorative": {"archetype": "healer", "effects": {"sickness_recovery": 1.25, "skill": 1.15}},
    "patient": {"archetype": "healer", "effects": {"energy": 1.1, "skill": 1.05}},
    "steady breath": {"archetype": "healer", "effects": {"thirst": 0.95, "skill": 1.1}},
    # leader
    "hospitable": {"archetype": "leader", "effects": {"energy": 1.2, "skill": 1.1}},
    "optimist": {"archetype": "leader", "effects": {"energy": 1.1, "skill": 1.05}},
    "quick learner": {"effects": {"skill": 1.25}},
    "charismatic": {"archetype": "leader", "effects": {"energy": 1.1, "skill": 1.1}},
    "organized": {"archetype": "leader", "effects": {"walk": 0.95, "skill": 1.1}},
    "bold": {"archetype": "leader", "effects": {"strength": 1.1, "skill": 1.1}},
    "empathetic": {"archetype": "leader", "effects": {"energy": 1.05, "skill": 1.1}},
    "decisive": {"archetype": "leader", "effects": {"skill": 1.1}},
    "storyteller": {"archetype": "leader", "effects": {"energy": 1.1, "skill": 1.1}},
    "resilient": {"archetype": "leader", "effects": {"health_loss": 0.95, "skill": 1.05}},
    # crafter
    "nimble fingers": {"archetype": "crafter", "effects": {"skill": 1.2}},
    "patient finisher": {"archetype": "crafter", "effects": {"energy": 1.05, "skill": 1.05}},
    "material sense": {"archetype": "crafter", "effects": {"yield": 1.15, "skill": 1.1}},
    "precise": {"archetype": "crafter", "effects": {"skill": 1.15}},
    "inventive": {"archetype": "crafter", "effects": {"skill": 1.15}},
    "thrifty": {"archetype": "crafter", "effects": {"energy": 1.1, "skill": 1.05}},
    "sharp eye": {"archetype": "crafter", "effects": {"skill": 1.1}},
    "dexterous": {"archetype": "crafter", "effects": {"strength": 1.1, "skill": 1.1}},
    "tinkerer": {"archetype": "crafter", "effects": {"skill": 1.15}},
    "focused": {"archetype": "crafter", "effects": {"energy": 1.1, "skill": 1.1}},
    # firekeeper
    "spark starter": {"archetype": "firekeeper", "effects": {"skill": 1.2}},
    "dry wood sense": {"archetype": "firekeeper", "effects": {"yield": 1.15, "skill": 1.1}},
    "patient flame": {"archetype": "firekeeper", "effects": {"energy": 1.1, "skill": 1.05}},
    "warm hands": {"archetype": "firekeeper", "effects": {"health_loss": 0.95, "skill": 1.05}},
    "ember keeper": {"archetype": "firekeeper", "effects": {"skill": 1.15}},
    "smoke reader": {"archetype": "firekeeper", "effects": {"skill": 1.1}},
    "even breath": {"archetype": "firekeeper", "effects": {"thirst": 0.95, "skill": 1.1}},
    "night watch": {"archetype": "firekeeper", "effects": {"energy": 1.15, "skill": 1.05}},
    "ash gatherer": {"archetype": "firekeeper", "effects": {"yield": 1.1, "skill": 1.1}},
    "hearth tender": {"archetype": "firekeeper", "effects": {"energy": 1.1, "skill": 1.1}},
}

# DNA: innate, advisory drives. They bias choices but never block an action.
DNA_WEIGHTS = ("risk", "thrift", "sociability", "curiosity")
DNA_DEFAULT_WEIGHT = 0.5
DNA_DIRECTIVES = ("find a way to survive", "aim to make good and comfortable living")
DNA_COMFORT_WEIGHTS = ("thrift", "sociability", "curiosity")
# Performed action -> the DNA weight it reinforces. Unmapped actions do not drift.
DNA_ACTION_WEIGHTS = {
    "hunt": "risk", "fish": "risk",
    "explore": "curiosity", "experiment": "curiosity",
    "craft": "thrift", "craft_axe": "thrift", "build_boat": "thrift",
    "build_shelter": "thrift", "repair": "thrift", "fertilize": "thrift",
    "collect": "thrift", "brew": "thrift", "vote": "sociability",
    "gather_fire": "sociability", "rescue": "sociability",
}
# Goals whose base weight rises with survival pressure.
SURVIVAL_GOALS = frozenset({"rescue", "sickness", "comfort", "home", "survive"})

# Brain actions that count as a learning moment when the decision answer is unclear.
CREATIVE_ACTIONS = ("explore", "experiment")
# The decision model sees only the top of the ranked menu (plus basics), so a
# long tail of equally-plausible travel options cannot pull it back and forth.
MODEL_MENU_LIMIT = 12
MODEL_MENU_ALWAYS = ("rest", "nap", "sleep", "explore")

DEFAULTS = {
    "seed": 42,
    "day_start_hour": 6,
    "day_end_hour": 18,
    "weight_kg": [60, 80],
    # Durability spent per use (tools) and per day of exposure (shelter).
    "wear": {"axe": 2, "boat": 2, "spear": 2, "bow": 2, "fishing_rod": 2, "knife": 1, "hammer": 2,
             "pickaxe": 2, "cart": 1, "shelter_per_day": 1.0},
    "needs": {
        "hunger_per_hour": 2.0,
        "thirst_per_hour": 4.0,
        "starve_health_per_hour": 0.1,
        "thirst_health_per_hour": 0.25,
        "exhausted_health_per_hour": 0.2,
        "raw_sick_after": 3,
        "plant_sick_after": 7,
        "raw_sickness_gain": 10.0,
        "spoiled_sickness_gain": 40.0,
        "sickness_recovery_per_hour": 2.0,
        "sickness_health_per_hour": 0.01,
        "rest_sickness": 25.0,
        # Extra recovery per hour while resting or sleeping sheltered, by
        # shelter tier: a small help, remedies stay the effective cure.
        "shelter_sickness_hour": [0.1, 0.2, 0.3, 0.4, 0.5],
        # Sickness gained per hour sleeping exposed at night (net of the
        # time-based recovery it is a mild penalty, healed during the day).
        "mosquito_sickness_hour": 2.5,
    },
    # Health recovery. Passive sources are deliberately small: death stays a stake.
    "healing": {
        "sleep_hour": 0.05,
        "sleep_shelter_hour": {"bush_tent": 0.08, "tent": 0.12, "driftwood_hut": 0.16,
                               "cabin": 0.22, "cottage": 0.3},
        "rest_hour": 0.05,
        "warmth_hour": 0.05,
        "convalescence_hour": 0.02,
        "convalescence_need": 50.0,
        "meal": 2.0,
        "rebound_share": 0.25,
        "herbalism_health_per_level": 0.1,
    },
    "energy": {
        "walk": 4,
        "run": 8,
        "hunt": 12,
        "fish": 6,
        "farm": 8,
        "chop": 10,
        "sleep_hour": 25,
        "sleep_shelter_hour": {"bush_tent": 28, "tent": 35, "driftwood_hut": 40,
                               "cabin": 45, "cottage": 55},
        "nap_hour": 10,
        "rest_hour": 5,
        "meal": 15,
        "make_fire": 6,
        "fill": 2,
        "boil": 2,
    },
    "fire": {"sticks": 2, "minutes": 240, "bonfire_minutes": 360, "skill_xp": 5,
             "dry_per_hour": 60.0, "gather_minutes": 30, "gather_energy": 2},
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
    "climate": {
        "heat_c": 29.0,
        "cold_c": 24.0,
        "heat_thirst_multiplier": 2.0,
        "cold_energy_per_hour": 1.0,
        "rain_walk_multiplier": 1.5,
        "fog_walk_multiplier": 1.25,
        "rain_wet_per_hour": 40.0,
        "dry_per_hour": 30.0,
        "shelter_wet_multiplier": {"bush_tent": 0.9, "tent": 0.8, "driftwood_hut": 0.7,
                                    "cabin": 0.6, "cottage": 0.4},
        "wet_energy_per_hour": 3.5,
        "wet_walk_multiplier": 1.4,
        # Shade cools the felt temperature (never the air temperature) for the heat
        # check only. Cooling scales with how high the sun is; trees drawn on the map
        # count within tree_shade_radius cells of the villager's place.
        "shade_cooling": {"shelter": 4.0, "forest": 3.0, "cave": 6.0},
        "tree_shade_cooling": 2.0,
        "tree_shade_radius": 2,
        "weather_cooling": {"rain": 3.0, "fog": 1.5, "clear": 0.0},
        # Water cools the heat but sharpens the cold and the wet: being on it or
        # at its edge chills and soaks harder than dry land.
        "water_cooling": {"sea": 4.0, "waterline": 3.0, "shore": 3.0},
        "water_wet_multiplier": 1.5,
        "water_cold_multiplier": 1.5,
    },
    "memory": {"month_days": 30, "retention_days": 90},
    "medicine": {"brew_minutes": 30, "brew_energy": 3, "treat_minutes": 10,
                 "brew_xp": 4, "treat_xp": 3, "collect_xp": 2},
    "rescue": {
        "minutes": 30,
        "energy": 5,
        "health": 20,
        "energy_give": 15,
        "sickness": 20,
        "xp": 4,
        "dna": 0.05,
        "animal_food": 1,
        "danger_health": 25,
        "danger_sickness": 25,
        "danger_energy": 10,
        "danger_hunger": 10,
        "danger_thirst": 10,
    },
    "mining": {
        "trial_days": 2,        # a mine joiner works on trial this long before the lead approves
        "help_fraction": 0.25,  # added yield per approved helper
        "max_helpers": 3,
        "charcoal_wood": 3,    # wood burned per coal
        "charcoal_driftwood": 2,
        "charcoal_minutes": 180,
        "charcoal_energy": 10,
        "charcoal_xp": 6,
        "smelt_minutes": 60,
        "smelt_energy": 5,
        "smelt_xp": 4,
        "forge_minutes": 60,
        "forge_energy": 5,
        "forge_xp": 5,
        "fail_chance": 0.18,     # chance a mine action goes wrong
        "fail_floor": 0.02,     # the chance never drops below this
        "fail_level_scale": 0.02,  # each mining level removes this much chance
        "tailings_per_ore": 2.0,  # tailings left at the cave per ore mined
        "tailings_slow": 0.6,    # at full tailings, forest regrow is this much slower
        "stream_tailings_sickness": 12.0,  # extra sickness from stream water at full tailings
        "salt_per_cure": 1,
        "cure_minutes": 45,
        "cure_energy": 4,
        "cure_xp": 4,
        "smoke_sticks": 2,
        "smoke_minutes": 60,
        "smoke_energy": 5,
        "smoke_xp": 4,
    },
    "dna": {
        "drift_repeat": 0.01,
        "drift_day": 0.005,
        "drift_season": 0.02,
        "decay_day": 0.002,
        "repeat_threshold": 3,
        "season_days": 90,
    },
    "brain": {
        "decision_model": None,   # empty = HeuristicBrain only
        "generative_model": None,
        "teen_age": 16,
        "gen_base_chance": 0.5,
        "gen_half_life_years": 20,
        "gen_daily_budget": 5,
        "decision_models": [],
        "generative_models": [],
        "ollama_url": "http://127.0.0.1:11434",
        "ollaya_url": "http://127.0.0.1:11435",
        "timeout_s": 5,
    },
    "log_max_bytes": 10_000_000,
    "snapshot_every": 3,
    "resources": {
        "forest.wood": {"amount": 80.0, "cap": 80.0, "regrow_per_day": 8.0, "place": "clearing"},
        "forest.wild_food": {"amount": 30.0, "cap": 30.0, "regrow_per_day": 6.0, "place": "clearing"},
        "forest.fruit": {"amount": 20.0, "cap": 20.0, "regrow_per_day": 3.0, "place": "clearing"},
        "coast.fish": {"amount": 40.0, "cap": 40.0, "regrow_per_day": 5.0, "place": "sea"},
        "village.crops": {"amount": 0.0, "cap": 20.0, "regrow_per_day": 0.0, "place": "square"},
        "village.grain": {"amount": 15.0, "cap": 15.0, "regrow_per_day": 2.0, "place": "square"},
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
        # Ore veins in the cave are finite: regrow 0 means mining changes the world for good.
        "forest.copper_ore": {"amount": 40.0, "cap": 40.0, "regrow_per_day": 0.0, "place": "cave"},
        "forest.iron_ore": {"amount": 24.0, "cap": 24.0, "regrow_per_day": 0.0, "place": "cave"},
        "forest.gem": {"amount": 8.0, "cap": 8.0, "regrow_per_day": 0.0, "place": "cave"},
        # Tailings pile up at the cave as ore is mined: they slow forest regrow.
        "forest.tailings": {"amount": 0.0, "cap": 100.0, "regrow_per_day": 0.0, "place": "cave"},
        "beach.salt": {"amount": 20.0, "cap": 20.0, "regrow_per_day": 1.0, "place": "waterline"},
        "coast.sea": {"amount": 1000.0, "cap": 1000.0, "regrow_per_day": 100.0, "place": "shore"},
        # Herbal medicine grows in every zone; explore discovers each patch.
        "village.herbs": {"amount": 12.0, "cap": 12.0, "regrow_per_day": 2.0, "place": "square"},
        "forest.herbs": {"amount": 20.0, "cap": 20.0, "regrow_per_day": 3.0, "place": "clearing"},
        "beach.herbs": {"amount": 12.0, "cap": 12.0, "regrow_per_day": 2.0, "place": "waterline"},
        "coast.herbs": {"amount": 12.0, "cap": 12.0, "regrow_per_day": 2.0, "place": "shore"},
    "open.herbs": {"amount": 12.0, "cap": 12.0, "regrow_per_day": 2.0, "place": "land"},
    "mining.herbs": {"amount": 12.0, "cap": 12.0, "regrow_per_day": 2.0, "place": "cave"},
    },
}


# A camping (crude) shelter lasts 3 in-game days: durability is spent by
# exposure at DEFAULTS["wear"]["shelter_per_day"] per day (_wear_shelter), so
# the constant is that daily decay times the days it should stand.
CAMPING_SHELTER_DAYS = 3
CAMPING_SHELTER_DURABILITY = CAMPING_SHELTER_DAYS * DEFAULTS["wear"]["shelter_per_day"]


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


WET_MONTHS = range(5, 11)  # May-October: the island's rainy season
WET_THRESHOLD = 50.0  # soaked: at or above this the villager chills and drains energy
# Need thresholds. Hunger and thirst are tolerable while health and energy are
# high, but never below the floor: health only drains once a need reaches zero.
NEED_URGENT = 35.0
NEED_TOLERANCE = 15.0
NEED_FLOOR = 10.0
SURVIVAL_XP = {0: 1.0, 1: 0.75, 2: 0.5, 3: 0.25}  # learning by survival tier
WEATHER_BLOCK_HOURS = 3  # weather is constant per block

# Sub-places inside each zone, in order; the first is the default.
PLACES = {
    "village": ("square", "shelter"),
    "forest": ("clearing", "trail", "cave"),
    "beach": ("sand", "waterline"),
    "coast": ("shore", "sea"),
    "open": ("land",),
    "mining": ("cave",),
}
DEFAULT_PLACE = {zone: places[0] for zone, places in PLACES.items()}
# A place listed by two zones (the cave is both a forest place and the mining
# zone's home) belongs to the first zone that lists it.
PLACE_ZONE = {}
for _zone, _places in PLACES.items():
    for _place in _places:
        PLACE_ZONE.setdefault(_place, _zone)
# Structural/water gates only: places are walkable ground, so tools gate the
# actions done there (mining needs a pickaxe), not entering and exploring them.
PLACE_REQUIRES = {"shelter": "shelter", "sea": "boat"}  # villager attribute to enter
# Terrain that is a body of water: a fire cannot be lit there.
WATER_TERRAINS = frozenset({"fresh_water", "river", "sea"})
# Travel is not gated by drawn zones: a villager roams every place on the
# island with or without a painted zone. Walkability stays with PLACE_REQUIRES
# (boat for sea, shelter for the shelter) and the terrain-based walk minutes.
# Place-to-place walk minutes are distance derived (map_config.walk_minutes).
# Place cells live in map_config.PLACE_CELLS: integer (x, y) cells inside the
# 100x100 seed, 1 cell = 1x1 m. The square is the totem cell (0, 0).

# Actions that are learned (and approved from the dashboard) before the brain can
# pick them: action -> (skill, level, place where exploring discovers it, None = experiment).
LEARNABLE_ACTIONS = {
    "craft_axe": ("building", 0, "square"),
    "build_shelter": ("building", 0, "square"),
    "craft": ("crafting", 0, "square"),
    "farm": ("farming", 0, "square"),
    "hunt": ("hunting", 0, "trail"),
    "fish": ("fishing", 0, "sea"),
    "boil": ("firemaking", 0, None),
    "build_boat": ("building", 0, "sand"),
    "fertilize": ("farming", 0, "square"),
    "brew": ("herbalism", 0, "square"),
    "treat": ("herbalism", 0, "square"),
    "vote": ("leadership", 0, "square"),
    "mine": ("mining", 0, "cave"),
    "burn_charcoal": ("firemaking", 1, "square"),
    "smelt": ("crafting", 0, "square"),
    "forge_pickaxe": ("crafting", 0, "square"),
    "cure": ("farming", 0, "square"),
    "smoke": ("firemaking", 1, "square"),
}

# Gathering events a villager can hold only after learning governance. The
# engine lists what is available; governance (the leader) activates one.
# Effects are real state deltas: energy/health/hunger/thirst/sickness are
# clamped stats, dna is a map of weight deltas (clamped to 0..1), and
# leadership_xp goes only to the activating leader.
GATHERINGS = {
    "council": {
        "name": "village council", "place": "square", "window": "day",
        "cooldown_days": 3, "minutes": 60,
        "effects": {"leadership_xp": 2, "dna": {"sociability": 0.02}},
        "detail": "the village meets at the square",
    },
    "bonfire_tale": {
        "name": "bonfire tale", "place": None, "window": "night", "needs_fire": True,
        "cooldown_days": 1, "minutes": 30,
        "effects": {"energy": 3, "dna": {"sociability": 0.03}},
        "detail": "stories around a lit fire",
    },
}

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
    "cave": "in the cave",
    "sand": "on the beach sand",
    "waterline": "at the waterline",
    "shore": "on the shore",
    "sea": "at sea",
    "land": "on open land",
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
    spear: bool = False
    bow: bool = False
    fishing_rod: bool = False
    knife: bool = False
    hammer: bool = False
    pickaxe: bool = False
    pickaxe_tier: str = "stone"  # only meaningful while pickaxe is equipped
    cart: bool = False
    cart_type: str = ""  # "sled" or "wheeled" while the cart is equipped
    durability: dict = field(default_factory=dict)  # tool -> uses left
    freshness: dict = field(default_factory=dict)  # perishable item -> 0..100
    shelter: str | None = None
    shelter_cell: tuple[int, int] | None = None
    camp: dict | None = None  # a pitched camping shelter: variant + place
    farm_cell: tuple[int, int] | None = None
    partner: str | None = None
    inventory: dict = field(default_factory=lambda: {item: 0 for item in ITEMS})
    storage: dict = field(default_factory=dict)  # shelter store, item -> count
    storage_freshness: dict = field(default_factory=dict)  # perishable freshness in the store
    skills: dict = field(default_factory=lambda: {skill: 0.0 for skill in SKILLS})
    strength: float = 0.0
    raw_streak: int = 0
    plant_streak: int = 0
    sickness: float = 0.0
    sickness_damage: float = 0.0  # health lost to the current sickness, for the recovery rebound
    wetness: float = 0.0
    achievement: str = ""
    achievements: list[str] = field(default_factory=list)
    fire_zone: str = ""
    fire_place: str = ""
    fire_until: int = 0
    gathered_night: int = 0  # last night (day number) the villager gathered by a fire
    meals_cooked: int = 0
    traits: list[str] = field(default_factory=list)  # persona traits rolled at spawn
    known_resources: dict = field(default_factory=dict)  # zone -> resource keys seen
    parents: list[str] = field(default_factory=list)    # family links used by shelter projects
    children: list[str] = field(default_factory=list)
    siblings: list[str] = field(default_factory=list)
    dna: dict = field(default_factory=lambda: {w: DNA_DEFAULT_WEIGHT for w in DNA_WEIGHTS})
    dna_repeats: dict = field(default_factory=dict)   # weight -> consecutive reinforcing actions
    dna_day_hits: dict = field(default_factory=dict)  # weight -> reinforcing actions today
    dna_season_hits: dict = field(default_factory=dict)
    dna_day: int = 0  # last day whose drift was applied
    dna_last: str = ""  # the latest override and its consequence
    dna_pending: dict = field(default_factory=dict)  # override awaiting its consequence
    dna_directives: list[str] = field(default_factory=list)  # extra directives beyond DNA_DIRECTIVES
    creative_idea: str = ""  # the last idea the generative model added, never an action

    def skill_level(self, skill: str) -> int:
        return level_for(self.skills.get(skill, 0.0))

    def strength_level(self) -> int:
        return level_for(self.strength)

    def carry_capacity(self) -> float:
        capacity = self.weight_kg * (1 + self.strength_level() / 100)
        if self.cart:
            capacity += CART_TYPES.get(self.cart_type, {}).get("capacity", 0.0)
        return capacity

    def carried_weight(self) -> float:
        return sum(UNIT_WEIGHT.get(k, 1.0) * n for k, n in self.inventory.items())

    def storage_capacity(self) -> float:
        return shelter_storage(self.shelter) if self.shelter else 0

    def stored_weight(self) -> float:
        return sum(UNIT_WEIGHT.get(k, 1.0) * n for k, n in self.storage.items())

    def trait_effect(self, key: str, skill: str | None = None) -> float:
        """Combined multiplier of the persona traits for one effect (1.0 when none).

        For the `skill` key a trait only counts when it has no archetype of its
        own or when its archetype trains the skill being learned.
        """
        value = 1.0
        for trait in self.traits:
            entry = TRAITS.get(trait, {})
            if key == "skill" and skill is not None:
                archetype = entry.get("archetype")
                if archetype and skill not in ARCHETYPE_SKILLS.get(archetype, ()):
                    continue
            value *= entry.get("effects", {}).get(key, 1.0)
        return value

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
        self.state_db_path = self.out / "state.db"
        self.map_db_path = None
        self.settings_path = self.out / "settings.json"
        self.sdb: sqlite3.Connection | None = None
        self.config_path = Path(config_path) if config_path else None
        self.actions_since_snapshot = 0
        self.paused = False
        self.last_recalls: list[str] = []
        self.fires: list[dict] = []  # lit fires by place, shared and unlimited
        self._tree_shade_cache: dict[str, bool] = {}
        if resume and self.state_db_path.exists():
            self._open_state()
            self._apply_loaded(self._db_data())
        elif resume and self.state_path.exists():
            self._load()
            self._open_state()
            self._migrate_legacy()
        else:
            self._open_state()
            if not resume:
                # CLI --reset: full wipe, no legacy import (plan v2.1).
                self._open_memory()
                self._wipe_all(marker=True)
            else:
                self._import_texts()
                self.sdb.commit()
            self.cfg = config
            self.rng = random.Random(seed if seed is not None else config["seed"])
            self.time_min = config["day_start_hour"] * MINUTES_PER_HOUR
            self.resources = {key: dict(value) for key, value in config["resources"].items()}
            self.highlights: list[str] = []
            self.villager = self._spawn()
            self.villagers: list[Villager] = [self.villager]
            self.active = 0
            self.spawn_monthly = False
            self.spawned_month = self.village_month
            self.speed = 1
            self.auto_approve = False
            self.leader: str | None = None
            self.recipes = deepcopy(RECIPES)
            self.pending: dict = {}
            self.actions: set[str] = set()
            self.approved_skills: set[str] = set()
            self.materials = baseline_materials(self.resources)
            self.dismissed: list[str] = []
            self.discovered_notes: list[int] = []
            self.visited_places: set[str] = set()  # places a villager has entered
            self.known_shelters: set[str] = {"tent"}  # the baseline blueprint everyone knows
            self.shelter_project: dict | None = None
            self.mine_crew: dict | None = None
            self.brain_models = {"decision": self.cfg["brain"]["decision_model"],
                                 "generative": self.cfg["brain"]["generative_model"]}
            self.brain_status: dict = {}
            self.planned_gathering: str | None = None
            self.gathering_cooldowns: dict[str, int] = {}
            self._discover_notes()
            self._know_zone(self.villager.zone)
        self.config_mtime = self._config_mtime()
        self.decision_queue = DecisionQueue()
        self._open_memory()
        self._compact_memory()
        self._write_settings()
        self._snapshot()

    def _config_mtime(self) -> int | None:
        if not self.config_path or not self.config_path.exists():
            return None
        return self.config_path.stat().st_mtime_ns

    # ---- state store (state.db + settings.json) ----------------------
    def _open_state(self) -> None:
        self.sdb = sqlite3.connect(self.state_db_path)
        self.sdb.execute("PRAGMA journal_mode=WAL")
        self.sdb.execute("PRAGMA synchronous=NORMAL")
        self.sdb.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        self.sdb.execute(
            "CREATE TABLE IF NOT EXISTS villagers "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, alive INTEGER, data TEXT)"
        )
        self.sdb.execute(
            "CREATE TABLE IF NOT EXISTS events "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, day INTEGER, clock TEXT, "
            "event TEXT, command TEXT, payload TEXT)"
        )
        self.sdb.execute(
            "CREATE TABLE IF NOT EXISTS notes "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, day INTEGER, clock TEXT, place TEXT, text TEXT)"
        )
        self.sdb.execute("CREATE INDEX IF NOT EXISTS idx_events_day_id ON events(day, id)")
        self.sdb.execute("CREATE INDEX IF NOT EXISTS idx_events_event_id ON events(event, id)")
        self.sdb.execute(
            "INSERT INTO meta(key, value) VALUES ('schema_version', '1') "
            "ON CONFLICT(key) DO NOTHING"
        )
        self.sdb.commit()

    def _settings_data(self) -> dict:
        return {"version": 1, "speed": self.speed, "spawn_monthly": self.spawn_monthly,
                "spawned_month": self.spawned_month, "auto_approve": self.auto_approve,
                "brain_models": self.brain_models}

    def _write_settings(self) -> None:
        tmp = self.out / ".settings.json.tmp"
        tmp.write_text(json.dumps(self._settings_data(), indent=2))
        tmp.replace(self.settings_path)

    def _read_settings(self) -> dict | None:
        try:
            return json.loads(self.settings_path.read_text())
        except (OSError, ValueError):
            return None

    def _meta_get(self, key: str) -> str | None:
        row = self.sdb.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _world_json_data(self) -> dict:
        return {
            "config": self.cfg, "resources": self.resources, "recipes": self.recipes,
            "pending": self.pending, "actions": sorted(self.actions),
            "approved_skills": sorted(self.approved_skills), "materials": self.materials,
            "dismissed": self.dismissed, "discovered_notes": self.discovered_notes,
            "visited_places": sorted(self.visited_places),
            "highlights": self.highlights, "memories": self.last_recalls,
            "dna_directives": list(DNA_DIRECTIVES) + self.villager.dna_directives,
            "known_shelters": sorted(self.known_shelters),
            "shelter_project": self.shelter_project, "mine_crew": self.mine_crew,
            "brain_status": self.brain_status, "tool_durability": TOOL_DURABILITY,
            "fires": self.fires,
            "gatherings": self.gathering_payload(),
            "durability_max": self.durability_max(), "position": self.position,
            "places": {place: list(cell) for place, cell in PLACE_CELLS.items()},
        }

    def _write_snapshot_tx(self, marker: bool = False) -> None:
        """Roster + meta + world_json in one transaction (caller commits)."""
        self.sdb.execute("DELETE FROM villagers")
        boats = self._boats()
        for index, villager in enumerate(self.villagers, start=1):
            data = asdict(villager)
            # Derived, read-only hint for the UI: effective boat (built or plotted nearby).
            data["boat_access"] = self._has_boat(villager, boats)
            # Derived, read-only carry/storage readings for the villager card.
            data["carried_weight"] = round(villager.carried_weight(), 2)
            data["carry_capacity"] = round(villager.carry_capacity(), 2)
            data["stored_weight"] = round(villager.stored_weight(), 2)
            data["storage_capacity"] = villager.storage_capacity()
            self.sdb.execute(
                "INSERT INTO villagers(id, name, alive, data) VALUES (?, ?, ?, ?)",
                (index, villager.name, 1 if villager.alive else 0, json.dumps(data)),
            )
        meta = {
            "time_min": str(self.time_min), "temperature": repr(self.temperature_c),
            "weather": str(self.weather), "conditions": json.dumps(self.conditions()),
            "active": str(self.active), "leader": json.dumps(self.leader),
            "rng_state": json.dumps(self.rng.getstate()), "world_json": json.dumps(self._world_json_data()),
        }
        if marker:
            meta["legacy_imported"] = "1"
        self.sdb.executemany(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            meta.items(),
        )

    def _db_data(self) -> dict:
        """Legacy-shaped dict from state.db + settings.json, for _apply_loaded."""
        world = json.loads(self._meta_get("world_json") or "{}")
        villagers = [json.loads(row[0]) for row in
                     self.sdb.execute("SELECT data FROM villagers ORDER BY id")]
        data = dict(world)
        data["time_min"] = int(self._meta_get("time_min") or 0)
        data["villagers"] = villagers
        data["villager"] = villagers[int(self._meta_get("active") or 0)] if villagers else None
        data["active"] = int(self._meta_get("active") or 0)
        data["leader"] = json.loads(self._meta_get("leader") or "null")
        rng_raw = self._meta_get("rng_state")
        data["rng_state"] = json.loads(rng_raw) if rng_raw else None
        settings = self._read_settings() or {}
        data["speed"] = settings.get("speed", 1)
        data["spawn_monthly"] = settings.get("spawn_monthly", False)
        data["spawned_month"] = settings.get("spawned_month")
        data["auto_approve"] = settings.get("auto_approve", False)
        data["brain_models"] = settings.get("brain_models")
        return data

    def _migrate_legacy(self) -> None:
        """One transaction: snapshot + events (.1 first) + notes + marker."""
        self._write_snapshot_tx(marker=True)
        self._import_texts()
        self.sdb.commit()
        self._write_settings()

    def _import_texts(self) -> None:
        """Insert legacy events (.1 first) + notes rows; caller commits."""
        for name in ("events.jsonl.1", "events.jsonl"):
            path = self.out / name
            if not path.exists():
                continue
            for line in path.read_text().splitlines():
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                self.sdb.execute(
                    "INSERT INTO events(day, clock, event, command, payload) VALUES (?, ?, ?, ?, ?)",
                    (record.get("day"), record.get("clock"), record.get("event"),
                     record.get("command"), json.dumps(record)),
                )
        if self.notes_path.exists():
            for line in self.notes_path.read_text().splitlines():
                if not line.strip():
                    continue
                note = parse_note(line) or {"day": None, "clock": "", "place": "village", "text": line}
                self.sdb.execute(
                    "INSERT INTO notes(day, clock, place, text) VALUES (?, ?, ?, ?)",
                    (note.get("day"), note.get("clock", ""), note.get("place", "village"), note["text"]),
                )
    def _wipe_all(self, marker: bool = True) -> None:
        """Full wipe: state.db tables + memory.db FTS/meta. Marker survives."""
        self.sdb.execute("DELETE FROM villagers")
        self.sdb.execute("DELETE FROM events")
        self.sdb.execute("DELETE FROM notes")
        keep = (("schema_version", "legacy_imported", "dna_directive_gather_once")
                if marker else ("schema_version",))
        self.sdb.execute(
            f"DELETE FROM meta WHERE key NOT IN ({','.join('?' * len(keep))})", keep
        )
        self.sdb.execute(
            "DELETE FROM sqlite_sequence WHERE name IN ('villagers', 'events', 'notes')"
        )
        if marker:
            self.sdb.execute(
                "INSERT INTO meta(key, value) VALUES ('legacy_imported', '1') "
                "ON CONFLICT(key) DO UPDATE SET value='1'"
            )
        self.sdb.commit()
        self.db.execute("DELETE FROM memory")
        self.db.execute("DELETE FROM meta")
        self.db.commit()

    # ---- memory -----------------------------------------------------
    def _open_memory(self) -> None:
        if getattr(self, "db", None) is not None:
            return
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
        if self.sdb is not None:
            self.sdb.execute("DELETE FROM events WHERE day < ?", (cutoff_day,))
            self.sdb.commit()

    def _read_control(self) -> str | None:
        """Read and consume one command from the <out>/control queue."""
        return self._read_control_file() or self._read_control_dir()

    def _read_control_file(self) -> str | None:
        """Consume one command from the legacy single-file queue."""
        path = self.out / "control"
        if not path.exists():
            return None
        try:
            lines = [line.strip() for line in path.read_text().splitlines() if line.strip()]
        except OSError:
            return None
        if not lines:
            path.unlink(missing_ok=True)
            return None
        # The dashboard appends commands, so keep the rest queued for the next tick
        # instead of dropping them: two quick approvals must both be handled.
        rest = lines[1:]
        if rest:
            path.write_text("\n".join(rest) + "\n")
        else:
            path.unlink(missing_ok=True)
        return lines[0].lower()

    def _read_control_dir(self) -> str | None:
        """Consume the oldest command from the one-file-per-command queue.

        The dashboard publishes each command as its own file (by rename), so
        consuming one can never overwrite a command sent meanwhile; a file lock
        would not help, it is not shared across the dashboard's mount.
        """
        folder = self.out / "control.d"
        for path in sorted(folder.glob("*.cmd")):
            try:
                command = path.read_text().strip()
            except OSError:
                continue
            path.unlink(missing_ok=True)
            if command:
                return command.lower()
        return None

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
        elif command in ("spawn_monthly:on", "spawn_monthly:off"):
            self.spawn_monthly = command.endswith(":on")
            if self.spawn_monthly:
                # Re-enabling must not back-fill the months spent off.
                self.spawned_month = self.village_month
            self._remember(f"monthly villager spawn {'enabled' if self.spawn_monthly else 'disabled'}")
            self._write_settings()
        elif command in ("speed:1", "speed:2", "speed:3"):
            self.speed = int(command.split(":")[1])
            self._remember(f"village speed set to {self.speed}x")
            self._write_settings()
        elif command.startswith("model:"):
            _, _, rest = command.partition(":")
            role, _, name = rest.partition(":")
            if role in ("decision", "generative"):
                name = name.strip()[:64]
                if name == "none":
                    name = ""
                old = self.brain_models.get(role)
                self.brain_models[role] = name or None
                # Drop the old model's status so the UI never shows a stale failure.
                self.brain_status = {}
                self._remember(f"{role} model set to {name or 'none'}")
                self._append_log({"day": self.day, "clock": self.clock,
                                  "event": "model_changed", "role": role,
                                  "old": old, "new": name or None})
                self._write_settings()
                self._snapshot()
        elif command in ("auto_approve:on", "auto_approve:off"):
            self.auto_approve = command.endswith(":on")
            if self.auto_approve:
                for proposal_id in list(self.pending):
                    self._decide("approve", proposal_id)
            self._remember(f"auto approve {'enabled' if self.auto_approve else 'disabled'}")
            self._write_settings()
            self._snapshot()
        elif command.startswith(("approve:", "reject:")):
            verb, _, proposal_id = command.partition(":")
            if self._decide(verb, proposal_id):
                self._snapshot()
        elif command.startswith("gathering:"):
            event_id = command.split(":", 1)[1]
            if event_id in {entry["id"] for entry in self.available_gatherings()}:
                self.planned_gathering = event_id
                self._remember(f"planned the {GATHERINGS[event_id]['name']}")
                self._snapshot()
        elif command.startswith("move_cell:"):
            self._move_object_cell(command)
        elif command.startswith("remove_villager:"):
            self._remove_villager(command.split(":", 1)[1])
        elif command == "stop":
            return "stop"
        return command

    def _remove_villager(self, name: str) -> bool:
        """Bury a dead villager for good: drop them from the roster and its references.

        Control commands arrive lowercased, so the name matches case-insensitively.
        Only the dead leave, and never the last row: the active slot must stay valid.
        """
        wanted = name.strip().lower()
        index = next((i for i, v in enumerate(self.villagers)
                      if v.name.lower() == wanted), None)
        if index is None:
            return False
        villager = self.villagers[index]
        if villager.alive or len(self.villagers) < 2:
            return False
        for other in self.villagers:
            if other is villager:
                continue
            if other.partner == villager.name:
                other.partner = None
            for attr in ("parents", "children", "siblings"):
                value = getattr(other, attr)
                if villager.name in value:
                    setattr(other, attr, [n for n in value if n != villager.name])
        if self.shelter_project:
            self.shelter_project["helpers"] = [
                n for n in self.shelter_project.get("helpers", []) if n != villager.name]
        if self.mine_crew:
            if self.mine_crew.get("lead") == villager.name:
                self.mine_crew = None
            else:
                self.mine_crew["helpers"] = [
                    n for n in self.mine_crew.get("helpers", []) if n != villager.name]
                self.mine_crew["joiners"] = {
                    n: day for n, day in self.mine_crew.get("joiners", {}).items()
                    if n != villager.name}
        del self.villagers[index]
        if index < self.active:
            self.active -= 1
        elif index == self.active:
            self.active = min(index, len(self.villagers) - 1)
        self.villager = self.villagers[self.active]
        self._rotate_to_alive()
        self._remember(f"{villager.name} was buried")
        self._append_log({"day": self.day, "clock": self.clock,
                          "event": "buried", "name": villager.name})
        self._snapshot()
        return True

    def _decide(self, verb: str, proposal_id: str) -> bool:
        """Approve or reject a pending proposal; shared by the control and auto approve."""
        proposal = self.pending.pop(proposal_id, None)
        if proposal is None:
            return False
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
        elif proposal.get("kind") == "action":
            if verb == "approve":
                self.actions.add(proposal["action"])
                self._remember(f"approved action {proposal['action']}")
            else:
                self.dismissed.append(proposal_id)
                self._remember(f"rejected action {proposal['action']}")
        elif proposal.get("kind") == "skill":
            if verb == "approve":
                self.approved_skills.add(proposal["skill"])
                self._remember(f"approved skill {proposal['skill']}")
            else:
                self.dismissed.append(proposal_id)
                self._remember(f"rejected skill {proposal['skill']}")
        elif proposal.get("kind") == "shelter":
            if verb == "approve":
                self.known_shelters.add(proposal["shelter"])
                self._remember(f"approved the {proposal['name']} blueprint")
            else:
                self.dismissed.append(proposal_id)
                self._remember(f"rejected the {proposal['name']} blueprint")
        elif verb == "approve":
            self.recipes[proposal_id] = proposal
            self._remember(f"approved recipe {proposal_id}")
        else:
            self._remember(f"rejected recipe {proposal_id}")
        self._check_achievements()
        return True

    def _propose(self, proposal_id: str, proposal: dict) -> None:
        """Queue a proposal, or approve it at once when auto approve is on."""
        self.pending[proposal_id] = proposal
        if self.auto_approve:
            self._decide("approve", proposal_id)

    def _reset_world(self) -> None:
        # Full wipe (confirmed): DBs cleared, settings to defaults, no note re-seed.
        self._wipe_all(marker=True)
        self.speed = 1
        self.spawn_monthly = False
        self.auto_approve = False
        self.time_min = self.cfg["day_start_hour"] * MINUTES_PER_HOUR
        self.resources = {key: dict(value) for key, value in self.cfg["resources"].items()}
        self.highlights = []
        self.villager.achievement = ""
        self.villager.achievements = []
        self.leader = None
        self.mine_crew = None
        # A reset starts a new world, so it gets fresh entropy instead of replaying the configured seed.
        self.rng = random.Random()
        self.villager = self._spawn()
        self.villagers = [self.villager]
        self.active = 0
        self.spawned_month = self.village_month
        self.recipes = deepcopy(RECIPES)
        self.pending = {}
        self.actions = set()
        self.approved_skills = set()
        self.materials = baseline_materials(self.resources)
        self.dismissed = []
        self.discovered_notes = []
        self.visited_places = set()
        self.known_shelters = {"tent"}
        self.shelter_project = None
        self.brain_models = {"decision": self.cfg["brain"]["decision_model"],
                             "generative": self.cfg["brain"]["generative_model"]}
        self.brain_status = {}
        self.planned_gathering = None
        self.gathering_cooldowns = {}
        self._discover_notes()
        self._know_zone(self.villager.zone)
        self._write_settings()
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
        self._apply_loaded(json.loads(self.state_path.read_text()))

    def _apply_loaded(self, data: dict) -> None:
        # Old states may miss newer config keys, resources and inventory items.
        self.cfg = deep_merge(DEFAULTS, data["config"])
        # The model pickers are built from world.json, so a save must not hide new options.
        if self.config_path and self.config_path.exists():
            live_brain = load_config(self.config_path)["brain"]
            for key in ("decision_models", "generative_models"):
                self.cfg["brain"][key] = live_brain[key]
        self.time_min = data["time_min"]
        self.resources = data["resources"]
        self.highlights = data.get("highlights", [])
        # New states carry a roster; old ones carry a single villager.
        saved_villagers = data.get("villagers")
        entries = saved_villagers or [data["villager"]]
        self.villagers, legacy_cured = [], []
        for entry in entries:
            legacy_cured.append(entry.pop("cured", {}))  # cured stacks became salted items
            for hint in ("boat_access", "carried_weight", "carry_capacity",
                         "stored_weight", "storage_capacity"):
                entry.pop(hint, None)  # derived UI hints, not Villager fields
            self.villagers.append(Villager(**entry))
        self.active = min(max(0, int(data.get("active", 0))), len(self.villagers) - 1)
        self.villager = self.villagers[self.active]
        # Fires are world state now; seed them from old per-villager records.
        self.fires = list(data.get("fires", []))
        if not self.fires:
            self.fires = [{"zone": v.fire_zone, "place": v.fire_place, "until": v.fire_until}
                          for v in self.villagers if v.fire_zone and v.fire_until > self.time_min]
        self.spawn_monthly = bool(data.get("spawn_monthly", False))
        self.spawned_month = int(data.get("spawned_month", self.village_month))
        self.speed = min(3, max(1, int(data.get("speed", 1))))
        self.auto_approve = bool(data.get("auto_approve", False))
        self.leader = data.get("leader")
        if self.leader and not any(v.name == self.leader and v.alive for v in self.villagers):
            self.leader = None
        for key, resource in self.cfg["resources"].items():
            self.resources.setdefault(key, dict(resource))
        self.recipes = data.get("recipes", deepcopy(RECIPES))
        for recipe_id, recipe in RECIPES.items():
            self.recipes.setdefault(recipe_id, deepcopy(recipe))
        self.pending = data.get("pending", {})
        # The generic food item split into wild_food and crop: old recipe stacks keep working.
        for collection in (self.recipes, self.pending):
            for recipe in collection.values():
                for key in ("ingredients", "output"):
                    stack = recipe.get(key)
                    if isinstance(stack, dict) and "food" in stack:
                        stack["wild_food"] = stack.pop("food") + stack.get("wild_food", 0)
        saved_actions = data.get("actions")
        self.actions = set(saved_actions) if saved_actions is not None else {
            action for action, (skill, _, _) in LEARNABLE_ACTIONS.items()
            if self.villager.skills.get(skill, 0) > 0}
        saved_skills = data.get("approved_skills")
        self.approved_skills = set(saved_skills) if saved_skills is not None else {
            skill for skill in SKILLS if self.villager.skills.get(skill, 0) > 0}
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
        self.visited_places = set(data.get("visited_places") or [])
        # Old saves have no visited list: where a villager already stands counts.
        self.visited_places.update(v.place for v in self.villagers if v.place)
        self.known_shelters = set(data.get("known_shelters", ["tent"]))
        self.shelter_project = self._load_shelter_project(data.get("shelter_project"))
        self.mine_crew = self._load_mine_crew(data.get("mine_crew"))
        self.brain_models = data.get("brain_models") or {
            "decision": self.cfg["brain"]["decision_model"],
            "generative": self.cfg["brain"]["generative_model"]}
        self.brain_status = data.get("brain_status", {})
        saved_gatherings = data.get("gatherings") or {}
        planned = saved_gatherings.get("planned")
        self.planned_gathering = planned if planned in GATHERINGS else None
        self.gathering_cooldowns = {
            key: int(value) for key, value in (saved_gatherings.get("cooldowns") or {}).items()
            if key in GATHERINGS}
        self.rng = random.Random()
        state = data.get("rng_state")
        if state:
            self.rng.setstate((state[0], tuple(state[1]), state[2]))
        # One-time directive for the villagers alive at this load: the marker
        # (kept across a reset) stops it reaching villagers spawned later.
        dna_directive_once = (bool(self.sdb)
                              and not self._meta_get("dna_directive_gather_once"))
        # A collapsed shelter used to leave shelter_cell behind, so the map kept
        # drawing a shelter nobody has: drop any cell with no occupant holding a
        # shelter variant (helpers share the cell of the occupant who built it).
        owned = {tuple(v.shelter_cell) for v in self.villagers
                 if v.shelter and v.shelter_cell is not None}
        for villager in self.villagers:
            if villager.shelter_cell is not None \
                    and tuple(villager.shelter_cell) not in owned:
                villager.shelter_cell = None
        for index, villager in enumerate(self.villagers):
            for attr in ("shelter_cell", "farm_cell"):
                saved = getattr(villager, attr)
                setattr(villager, attr, tuple(saved) if saved is not None else None)
            for item in ITEMS:
                villager.inventory.setdefault(item, 0)
            villager.storage = {k: v for k, v in (villager.storage or {}).items() if v > 0}
            villager.storage_freshness = {
                k: v for k, v in (villager.storage_freshness or {}).items() if k in villager.storage}
            # The generic food item split into wild_food and crop: old food becomes wild_food,
            # and the old keys are dropped so nothing weighs through the default weight.
            for bag, fresh_bag in ((villager.inventory, villager.freshness),
                                   (villager.storage, villager.storage_freshness)):
                old = bag.pop("food", 0)
                old_fresh = fresh_bag.pop("food", 100.0)
                kept = bag.get("wild_food", 0)
                if old > 0:
                    bag["wild_food"] = kept + old
                    fresh_bag["wild_food"] = (
                        (fresh_bag.get("wild_food", 100.0) * kept + old_fresh * old) / (kept + old)
                        if kept > 0 else old_fresh)
            for tool in TOOL_DURABILITY:  # old states have equipped tools but no wear
                if getattr(villager, tool) and tool not in villager.durability:
                    villager.durability[tool] = TOOL_DURABILITY[tool]
            if villager.cart:
                if villager.cart_type not in CART_TYPES:
                    villager.cart_type = "sled"
                villager.durability.setdefault(
                    "cart", CART_TYPES[villager.cart_type]["durability"])
            if villager.shelter and "shelter" not in villager.durability:
                villager.durability["shelter"] = SHELTER_DURABILITY.get(villager.shelter, 1)
            for item in SPOIL_HOURS:  # old states have no freshness; zero-count keys are stale
                if villager.inventory.get(item, 0) > 0:
                    villager.freshness.setdefault(item, 100.0)
                else:
                    villager.freshness.pop(item, None)
            for item, salted in CURE_MAP.items():  # convert pre-salted saves to salted items
                if legacy_cured[index].get(item) \
                        and villager.inventory.get(item, 0) > 0:
                    count = villager.inventory[item]
                    villager.inventory[item] = 0
                    villager.freshness.pop(item, None)
                    villager.inventory[salted] = villager.inventory.get(salted, 0) + count
                    villager.freshness[salted] = 100.0
            if not villager.traits:  # old saves predate traits: roll them once
                villager.traits = self._roll_traits()
            for weight in DNA_WEIGHTS:  # old saves predate DNA
                villager.dna.setdefault(weight, DNA_DEFAULT_WEIGHT)
            if not villager.known_resources:  # old saves predate known resources
                self._know_zone(villager.zone, villager)
            if not villager.dna_day:
                villager.dna_day = self.day
            if dna_directive_once and "gather before sleep" not in villager.dna_directives:
                villager.dna_directives.append("gather before sleep")
        if dna_directive_once:
            self.sdb.execute(
                "INSERT INTO meta(key, value) VALUES ('dna_directive_gather_once', '1') "
                "ON CONFLICT(key) DO UPDATE SET value='1'")

    # ---- time -------------------------------------------------------
    @property
    def day(self) -> int:
        return self.time_min // MINUTES_PER_DAY + 1

    @property
    def village_year(self) -> int:
        return (self.day - 1) // DAYS_PER_YEAR + 1

    @property
    def village_month(self) -> int:
        """Absolute month count since day 1 (not wrapped to the calendar year)."""
        return (self.day - 1) // DAYS_PER_MONTH + 1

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
    def sun_intensity(self) -> float:
        """How high the sun is, 0 at night to 1 at the 14:00 peak."""
        hours = self.minute_of_day / MINUTES_PER_HOUR
        return max(0.0, math.cos((hours - 14) / 24 * 2 * math.pi))

    def _shade_base(self, place: str) -> float:
        """Shade a place offers before the sun and the map trees are applied."""
        climate = self.cfg["climate"]
        zone = PLACE_ZONE.get(place)
        base = 0.0
        if place == "shelter" or (place == self.place and self.sheltered):
            base = climate["shade_cooling"].get("shelter", 0.0)
        elif place == "cave":
            base = climate["shade_cooling"].get("cave", 0.0)
        elif zone == "forest":
            base = climate["shade_cooling"].get("forest", 0.0)
        if self._tree_shade_near(place):
            base = max(base, climate["tree_shade_cooling"])
        return base

    def shade_cooling(self, villager=None) -> float:
        """Shade at the villager's place, scaled by the sun. Cools felt heat only."""
        sun = self.sun_intensity
        if sun <= 0:
            return 0.0
        villager = villager or self.villager
        place = villager.place or DEFAULT_PLACE.get(villager.zone, "")
        return self._shade_base(place) * sun

    def cooling_at(self, place: str) -> float:
        """Felt cooling a place gives right now: shade scaled by the sun, plus water."""
        return (self._shade_base(place) * self.sun_intensity
                + self.cfg["climate"]["water_cooling"].get(place, 0.0))

    def cooling_place(self, villager=None) -> str | None:
        """The accessible place with the most cooling per minute of travel, or None."""
        villager = villager or self.villager
        current = self.place
        best_place, best_score = None, 0.0
        for place in PLACE_ZONE:
            if not self._place_accessible(place):
                continue
            cooling = self.cooling_at(place)
            if cooling <= 0:
                continue
            minutes = 0 if place == current else self._place_walk_minutes(current, place)
            score = cooling / (minutes + 1)
            if score > best_score:
                best_place, best_score = place, score
        return best_place

    def felt_temperature_c(self, villager=None) -> float:
        """Air temperature minus shade, water and weather cooling, for the heat check."""
        villager = villager or self.villager
        place = villager.place or DEFAULT_PLACE.get(villager.zone, "")
        cooling = (self.shade_cooling(villager)
                   + self.cfg["climate"]["water_cooling"].get(place, 0.0)
                   + self.cfg["climate"]["weather_cooling"].get(self.weather, 0.0))
        return self.temperature_c - cooling

    @property
    def fire_lit(self) -> bool:
        return any(v.fire_zone and self.time_min < v.fire_until for v in self.villagers)

    def _fire_near(self, zone: str, place: str) -> bool:
        """A lit fire at that place, whoever lit it: fires belong to the place."""
        if any(fire["zone"] == zone and self.time_min < fire["until"]
               and fire["place"] in ("", place) for fire in self.fires):
            return True
        # Legacy saves and older callers keep the fire on the villager.
        return any(v.fire_zone == zone and self.time_min < v.fire_until
                   and v.fire_place in ("", place) for v in self.villagers)

    def _add_fire(self, zone: str, place: str, minutes: int) -> None:
        """Light a fire for a while. Fires are world state, so a villager may keep several."""
        until = self.time_min + minutes
        for fire in self.fires:
            if fire["zone"] == zone and fire["place"] == place:
                fire["until"] = until
                return
        self.fires.append({"zone": zone, "place": place, "until": until})

    @property
    def near_fire(self) -> bool:
        return self._fire_near(self.villager.zone, self.place)

    @property
    def place(self) -> str:
        """The villager's specific place inside the zone, normalized to a valid one."""
        place = self.villager.place
        if place not in PLACES.get(self.villager.zone, ()) or not self._place_accessible(place):
            return DEFAULT_PLACE[self.villager.zone]
        return place

    @property
    def position(self) -> dict:
        """The villager's place as 2D coordinates on the island plane."""
        x, y = PLACE_CELLS.get(self.place, (0, 0))
        return {"x": x, "y": y}

    @property
    def shelter_variant(self) -> str | None:
        """The shelter covering the villager now: the village shelter or a camp."""
        if self.place == "shelter":
            return self.villager.shelter
        camp = self.villager.camp
        return camp["variant"] if camp and camp.get("place") == self.place else None

    @property
    def sheltered(self) -> bool:
        """Under the village shelter or inside a camp pitched at this place."""
        return self.shelter_variant is not None

    def _place_accessible(self, place: str) -> bool:
        requires = PLACE_REQUIRES.get(place)
        return not requires or self._has_requirement(self.villager, requires)

    def _has_requirement(self, villager, requires: str) -> bool:
        """Whether a villager meets a PLACE_REQUIRES attribute (boat may be plotted nearby)."""
        if requires == "boat":
            return self._has_boat(villager)
        return bool(getattr(villager, requires))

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
        # Heat reads the felt temperature: shade and rain cool it, the air stays hot.
        if self.felt_temperature_c() >= self.cfg["climate"]["heat_c"]:
            states.append("hot")
        if self.shade_cooling() > 0:
            states.append("shaded")
        # Any dampness, or rain falling on the villager, reads wet; only a truly
        # dry villager under a dry sky reads dry. Soaking is what chills and drains.
        rained_on = self.weather == "rain" and not self.near_fire and not self.sheltered
        states.append("wet" if soaked or rained_on or villager.wetness > 0 else "dry")
        return states

    def _minutes_to_morning(self) -> int:
        start = self.cfg["day_start_hour"] * MINUTES_PER_HOUR
        if self.minute_of_day >= self.cfg["day_end_hour"] * MINUTES_PER_HOUR:
            return MINUTES_PER_DAY - self.minute_of_day + start
        return start - self.minute_of_day

    # ---- setup ------------------------------------------------------
    def _spawn(self) -> Villager:
        low, high = self.cfg["weight_kg"]
        gender = self.rng.choice(["female", "male"])
        villager = Villager(
            name=self._generate_name(gender),
            gender=gender,
            weight_kg=round(self.rng.uniform(low, high), 1),
        )
        villager.traits = self._roll_traits()
        villager.dna_day = self.day
        return villager

    def _generate_name(self, gender: str) -> str:
        """A gender-matched first name: the generative model when one runs, else the pool."""
        pool = NAMES[gender]
        taken = {v.name for v in getattr(self, "villagers", ())}
        models = getattr(self, "brain_models", None) or {}
        model = models.get("generative") or self.cfg["brain"].get("generative_model")
        if model:
            prompt = (f"Invent one short first name for a {gender} villager. "
                      "Reply with the name only: one word, letters only, no punctuation.")
            try:
                answer = ollama_generate(self.cfg["brain"]["ollama_url"], model, prompt,
                                         self.cfg["brain"]["timeout_s"])
            except Exception:
                answer = ""
            # Keep the first word, letters only, so a chatty model still yields a name.
            word = re.sub(r"[^A-Za-z]", "", (answer.split() or [""])[0])
            name = word.capitalize()
            if name and len(name) <= 20 and name not in taken:
                return name
        free = [name for name in pool if name not in taken]
        return self.rng.choice(free or pool)

    def _roll_traits(self) -> list[str]:
        """Up to TRAITS_PER_VILLAGER distinct persona traits from the global pool."""
        return self.rng.sample(sorted(TRAITS), k=min(TRAITS_PER_VILLAGER, len(TRAITS)))

    def _activate(self, index: int) -> None:
        """Make a roster entry the acting villager, keeping the plain attribute in sync."""
        self.active = index % len(self.villagers)
        self.villager = self.villagers[self.active]

    def _rotate_active(self) -> None:
        """Round-robin: hand the next action to the next living villager."""
        for offset in range(1, len(self.villagers) + 1):
            index = (self.active + offset) % len(self.villagers)
            if self.villagers[index].alive:
                self._activate(index)
                return

    def _rotate_to_alive(self) -> bool:
        """Point the active slot at a living villager; False when none are alive."""
        if self.villager.alive:
            return True
        for offset in range(1, len(self.villagers) + 1):
            index = (self.active + offset) % len(self.villagers)
            if self.villagers[index].alive:
                self._activate(index)
                return True
        return False

    def _spawn_for_new_month(self) -> None:
        """Spawn one villager per crossed month, never back-filling months spent off."""
        while self.spawn_monthly and self.village_month > self.spawned_month:
            newcomer = self._spawn()
            self.villagers.append(newcomer)
            self.spawned_month += 1
            self._remember(f"{newcomer.name} joined the village in month {self.spawned_month}")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "villager_spawned", "name": newcomer.name,
                              "month": self.spawned_month})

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
        """Every note, oldest first, with its place and 0-based discovery index."""
        if self.sdb is None:
            return []
        entries = []
        for day, clock, place, text in self.sdb.execute(
            "SELECT day, clock, place, text FROM notes ORDER BY id"
        ):
            entries.append({"day": day if day is not None else 0, "clock": clock or "",
                            "place": place or "village", "text": text, "index": len(entries)})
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
        self.sdb.execute(
            "INSERT INTO notes(day, clock, place, text) VALUES (?, ?, ?, ?)",
            (self.day, self.clock, self.note_place(), text),
        )
        self.sdb.commit()

    def _append_log(self, record: dict) -> None:
        """Append one event to the events table (pruned by retention, see _compact_memory)."""
        self.sdb.execute(
            "INSERT INTO events(day, clock, event, command, payload) VALUES (?, ?, ?, ?, ?)",
            (record.get("day"), record.get("clock"), record.get("event"),
             record.get("command"), json.dumps(record)),
        )
        self.sdb.commit()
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

    def _map_db_ro(self):
        path = self.map_db_path or (Path(self.out) / "map.db")
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.2)

    def _wells(self) -> list[tuple[int, int]]:
        try:
            conn = self._map_db_ro()
            try:
                return [(int(x), int(y)) for x, y in
                        conn.execute("SELECT x, y FROM map_objects WHERE kind='well'")]
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return []

    def _bonfires(self) -> list[tuple[int, int]]:
        """Plotted bonfire objects (x, y) from map.db; [] on any error."""
        try:
            conn = self._map_db_ro()
            try:
                return [(int(x), int(y)) for x, y in
                        conn.execute("SELECT x, y FROM map_objects WHERE kind='bonfire'")]
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return []

    def _drawn_template_at(self, cell) -> str | None:
        """Drawn zone template at a cell from map.db, or None on any error/missing row."""
        try:
            conn = self._map_db_ro()
            try:
                row = conn.execute("SELECT template FROM drawn_zones WHERE x=? AND y=?", cell).fetchone()
                return row[0] if row else None
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return None

    def _known_templates(self) -> set[str] | None:
        """Distinct drawn-zone templates known anywhere in map.db, or None.

        None means the db/table is missing or unreadable: gating is disabled
        (legacy all-accessible behaviour). A readable db, even with an empty
        drawn_zones table, returns a set (possibly empty) and gating is active.
        """
        try:
            conn = self._map_db_ro()
            try:
                rows = conn.execute("SELECT DISTINCT template FROM drawn_zones").fetchall()
                return {row[0] for row in rows}
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return None

    def _main_shelter_allowed(self) -> bool:
        """Main (non-crude) shelters need the village template known anywhere.

        Erasing every village cell therefore blocks main shelters at the
        square (camping crude fallback). Unreadable/missing map.db keeps the
        legacy behaviour (allowed), so tests without a map.db can build.
        """
        known = self._known_templates()
        return known is None or "village" in known

    def _terrain_at(self, cell) -> str | None:
        """Stored terrain at a cell from map.db, or None on any error or missing row."""
        try:
            conn = self._map_db_ro()
            try:
                row = conn.execute("SELECT terrain FROM map_cells WHERE x=? AND y=?", cell).fetchone()
                return row[0] if row else None
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return None

    def _on_water(self) -> bool:
        """True when the current place cell is a stored body of water.

        Unplotted cells (no map row) count as dry so a missing map never blocks
        a fire; the sea place is refused separately even if its cell is land.
        """
        cell = PLACE_CELLS.get(self.place)
        return bool(cell) and self._terrain_at(cell) in WATER_TERRAINS

    def _fish_depth(self) -> int:
        """Fish per cast at the current place: stored water depth, sea place as deep water.

        Raw terrain only (a missing row is dry, not the sea default), except the
        designated sea place, which stays fishable as deep water on any map.
        """
        cell = PLACE_CELLS.get(self.place)
        depth = fish_yield(self._terrain_at(cell) if cell else None)
        if depth:
            return depth
        return fish_yield("sea") if self.place == "sea" else 0

    def _best_fish_place(self) -> str:
        """Deepest reachable water place, or the sea place when none is painted."""
        best, best_depth = "sea", 0
        for place in PLACE_CELLS:
            if place not in PLACE_ZONE or not self._place_accessible(place):
                continue
            depth = fish_yield(self._terrain_at(PLACE_CELLS[place]))
            if depth > best_depth:
                best, best_depth = place, depth
        return best

    def _tree_shade_near(self, place: str) -> bool:
        """Whether any drawn tree stands within tree_shade_radius of a place cell."""
        # shortcut: cached per place and cleared each tick, so a live map edit
        # shows up on the next advance rather than instantly.
        if place in self._tree_shade_cache:
            return self._tree_shade_cache[place]
        cell = PLACE_CELLS.get(place)
        shaded = False
        if cell:
            radius = int(self.cfg["climate"]["tree_shade_radius"])
            x, y = cell
            try:
                conn = self._map_db_ro()
                try:
                    shaded = conn.execute(
                        "SELECT 1 FROM map_cells WHERE terrain='tree' "
                        "AND x BETWEEN ? AND ? AND y BETWEEN ? AND ? LIMIT 1",
                        (x - radius, x + radius, y - radius, y + radius)).fetchone() is not None
                finally:
                    conn.close()
            except (sqlite3.Error, OSError, ValueError, TypeError):
                shaded = False
        self._tree_shade_cache[place] = shaded
        return shaded

    def _near_well(self, villager=None) -> bool:
        villager = villager or self.villager
        cx, cy = PLACE_CELLS.get(villager.place, PLACE_CELLS["square"])
        for wx, wy in self._wells():
            nx = min(max(cx, wx), wx + 1)
            ny = min(max(cy, wy), wy + 1)
            if max(abs(cx - nx), abs(cy - ny)) <= 1:
                return True
        return False

    def _near_bonfire(self, villager=None) -> bool:
        """Inside the village with a plotted bonfire: the villager is in the
        village zone and a bonfire footprint lies in the village (a drawn
        village cell, or, with no drawn zones, within Chebyshev 1 of a
        village place cell)."""
        villager = villager or self.villager
        if villager.zone != "village":
            return False
        w, h = footprint("bonfire")
        village_cells = [PLACE_CELLS[p] for p in PLACES["village"]]
        for bx, by in self._bonfires():
            cells = [(bx + dx, by + dy) for dx in range(w) for dy in range(h)]
            if any(self._drawn_template_at(cell) == "village" for cell in cells):
                return True
            if all(self._drawn_template_at(cell) is None for cell in cells):
                for cx, cy in village_cells:
                    nx = min(max(cx, bx), bx + w - 1)
                    ny = min(max(cy, by), by + h - 1)
                    if max(abs(cx - nx), abs(cy - ny)) <= 1:
                        return True
        return False

    def _boats(self) -> list[tuple[int, int, str]]:
        """Plotted boat objects (x, y, rot) from map.db; [] on any error."""
        try:
            conn = self._map_db_ro()
            try:
                return [(int(x), int(y), rot or "") for x, y, rot in
                        conn.execute("SELECT x, y, rot FROM map_objects WHERE kind='boat'")]
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return []

    def _near_boat(self, villager=None, boats=None) -> bool:
        """A plotted boat's footprint within Chebyshev 1 of the villager's place cell."""
        villager = villager or self.villager
        cx, cy = PLACE_CELLS.get(villager.place, PLACE_CELLS["square"])
        for bx, by, rot in (self._boats() if boats is None else boats):
            w, h = footprint("boat", rot)
            nx = min(max(cx, bx), bx + w - 1)
            ny = min(max(cy, by), by + h - 1)
            if max(abs(cx - nx), abs(cy - ny)) <= 1:
                return True
        return False

    def _has_boat(self, villager=None, boats=None) -> bool:
        """Effective boat: a built boat (attached) or a plotted boat nearby."""
        villager = villager or self.villager
        return bool(villager.boat or self._near_boat(villager, boats))

    def _place_walk_minutes(self, from_place: str, to_place: str) -> int:
        dest = PLACE_CELLS.get(to_place, PLACE_CELLS["square"])
        src = PLACE_CELLS.get(from_place, PLACE_CELLS["square"])
        terrain = self._terrain_at(dest)
        factor = speed_factor(terrain) if terrain else 1.0
        if not (0 < factor <= 1.0):
            factor = 1.0
        return _cell_walk_minutes(src, dest, factor=factor)

    def _water_source(self) -> str | None:
        """Well if near one (clean, preferred), else first zone source with stock."""
        if self._near_well():
            return WELL_SOURCE
        for key, (_, zone) in WATER_SOURCES.items():
            if zone == self.villager.zone and key in self.resources and self.resources[key]["amount"] > 0:
                return key
        return None

    def resource_place(self, key: str) -> str | None:
        """The place a world resource belongs to, if it is place-bound."""
        return self.resources.get(key, {}).get("place")

    def _sick_event(self, was_sick: bool, cause: str) -> None:
        if was_sick or self.villager.sickness <= 0:
            return
        self._append_log({"day": self.day, "clock": self.clock, "event": "sick",
                          "name": self.villager.name, "cause": cause,
                          "sickness": self.villager.sickness, "health": self.villager.health,
                          "detail": f"felt sick ({cause})"})

    def _dirty_water(self, extra: float = 0.0, cause: str = "drinking untreated water") -> None:
        was_sick = self.villager.sickness > 0
        self.villager.sickness = min(
            100.0, self.villager.sickness + self.cfg["water"]["dirty_sickness_gain"] + extra)
        self._remember("felt sick after drinking untreated water")
        self._sick_event(was_sick, cause)

    def _raw_bite(self, item: str, streak_attr: str, threshold_key: str, hunger: float) -> None:
        """Eat one raw item: hunger, its own streak, and sickness at the threshold.

        The streak resets at the threshold even when already sick; only the
        sickness gain is guarded, so an active sickness never stacks.
        """
        needs = self.cfg["needs"]
        self._spend(item)
        self.villager.hunger = clamp(self.villager.hunger + hunger)
        streak = getattr(self.villager, streak_attr) + 1
        if streak >= needs[threshold_key]:
            streak = 0
            if self.villager.sickness <= 0:
                self.villager.sickness = needs["raw_sickness_gain"]
                self._remember("felt mildly sick after eating raw food")
                self._sick_event(False, "eating raw food")
        setattr(self.villager, streak_attr, streak)

    def _tailings_share(self) -> float:
        """How full the cave tailings pile is, 0..1."""
        pile = self.resources.get(TAILINGS_RESOURCE)
        return min(1.0, pile["amount"] / pile["cap"]) if pile and pile.get("cap") else 0.0

    def _add_tailings(self, amount: float) -> None:
        pile = self.resources.get(TAILINGS_RESOURCE)
        if pile:
            pile["amount"] = min(pile["cap"], pile["amount"] + amount)

    def _stream_sickness(self) -> float:
        """Extra sickness from the stream when mining silt has dirtied it."""
        return self.cfg["mining"]["stream_tailings_sickness"] * self._tailings_share()

    def _drink_salt(self) -> None:
        cfg = self.cfg["water"]
        self.villager.thirst = clamp(self.villager.thirst + cfg["sea_thirst"])
        self.villager.health = max(0.0, self.villager.health - cfg["sea_health"])
        self._dirty_water(cause="drinking sea water")

    def _material_candidates(self, zone: str) -> list[tuple[str, str, str]]:
        """Materials of a zone not yet approved, pending or dismissed: (id, resource key, item)."""
        approved = {key for key, _ in self.materials.get(zone, [])}
        candidates = []
        for key in self.resources:
            if not key.startswith(zone + ".") or key in HARVEST_RESOURCES or key in WATER_RESOURCES \
                    or key == TAILINGS_RESOURCE:
                continue
            if not self._here(key):
                continue
            proposal_id = f"material_{zone}_{key.split('.', 1)[1]}"
            if key in approved or proposal_id in self.pending or proposal_id in self.dismissed:
                continue
            candidates.append((proposal_id, key, material_item(key)))
        return candidates

    def _affordable(self, recipe: dict) -> bool:
        return all(self._held(item) >= count
                   for item, count in recipe["ingredients"].items())

    def _consume(self, recipe: dict) -> None:
        for item, count in recipe["ingredients"].items():
            self._spend(item, count)

    def cart_build(self) -> str | None:
        """The best cart build affordable now: wheels once a hammer exists, else sled."""
        villager = self.villager
        wheeled = self.recipes.get("wheeled_cart") or {}
        if (villager.hammer and (not villager.cart or villager.cart_type != "wheeled")
                and wheeled and self._affordable(wheeled)):
            return "build_cart"
        sled = self.recipes.get("sled") or {}
        if not villager.cart and sled and self._affordable(sled):
            return "build_sled"
        return None

    def _cart_drag(self) -> float:
        """Walk minutes multiplier for the pulled cart: the sled drags, wheels do not."""
        if not self.villager.cart:
            return 1.0
        return CART_TYPES.get(self.villager.cart_type, {}).get("drag", 1.0)

    def _produce(self, recipe: dict) -> None:
        if recipe.get("equipment"):
            self._equip(recipe["equipment"])
        for item, count in recipe.get("output", {}).items():
            self._gain(item, count)

    def _free_capacity(self, item: str) -> int:
        """How many more units of `item` fit in the carry capacity."""
        weight = UNIT_WEIGHT.get(item, 1.0)
        if weight <= 0:
            return 10 ** 9
        space = self.villager.carry_capacity() - self.villager.carried_weight()
        return max(0, int(space // weight))

    def _at_shelter(self) -> bool:
        """Storage is reachable only at the equipped shelter's place."""
        return self.place == "shelter"

    def _held(self, item: str) -> int:
        """Carried units plus, at the shelter, the stored ones."""
        count = self.villager.inventory.get(item, 0)
        if self._at_shelter():
            count += self.villager.storage.get(item, 0)
        return count

    def _free_storage(self, item: str) -> int:
        """How many more units of `item` fit in the shelter store."""
        weight = UNIT_WEIGHT.get(item, 1.0)
        if weight <= 0:
            return 10 ** 9
        space = self.villager.storage_capacity() - self.villager.stored_weight()
        return max(0, int(space // weight))

    def _store(self, item: str, count: int, freshness: float = 100.0) -> int:
        """Move items into the shelter store; returns how many fit."""
        if count <= 0 or not self._at_shelter():
            return 0
        count = min(count, self._free_storage(item))
        if count <= 0:
            return 0
        villager = self.villager
        old = villager.storage.get(item, 0)
        if item in SPOIL_HOURS:
            kept = villager.storage_freshness.get(item, freshness) if old > 0 else 0.0
            villager.storage_freshness[item] = (kept * old + freshness * count) / (old + count)
        villager.storage[item] = old + count
        return count

    def _withdraw(self, item: str, count: int) -> int:
        """Move items out of the shelter store; returns how many came out."""
        villager = self.villager
        have = villager.storage.get(item, 0)
        moved = min(count, have)
        if moved <= 0:
            return 0
        if item in SPOIL_HOURS:
            old = villager.inventory.get(item, 0)
            stored = villager.storage_freshness.get(item, 100.0)
            kept = villager.freshness.get(item, 100.0) if old > 0 else 0.0
            villager.freshness[item] = (kept * old + stored * moved) / (old + moved)
        villager.inventory[item] = villager.inventory.get(item, 0) + moved
        villager.storage[item] = have - moved
        if villager.storage[item] <= 0:
            villager.storage.pop(item)
            villager.storage_freshness.pop(item, None)
        return moved

    def _gain(self, item: str, count: int) -> int:
        """Add items up to the carry capacity; the overflow is stored at the shelter, else dropped."""
        if count <= 0:
            return 0
        villager = self.villager
        kept = min(count, self._free_capacity(item))
        if kept > 0:
            old = villager.inventory.get(item, 0)
            if item in SPOIL_HOURS:
                fresh = villager.freshness.get(item, 100.0) if old > 0 else 0.0
                villager.freshness[item] = (fresh * old + 100.0 * kept) / (old + kept)
            villager.inventory[item] = old + kept
        overflow = count - kept
        stored = self._store(item, overflow)
        if stored:
            self._append_log({"day": self.day, "clock": self.clock, "event": "stored",
                              "name": villager.name, "item": item, "count": stored})
        if overflow - stored > 0:
            self._append_log({"day": self.day, "clock": self.clock, "event": "dropped",
                              "name": villager.name, "item": item, "count": overflow - stored})
        return kept

    def _shed_overload(self) -> None:
        """Bring carried weight back within capacity: store at the shelter, else drop.

        An overload can only come from a saved state made under an older weight
        table (capacity never shrinks), so this runs after every action and is a
        no-op while the load is legal. Food, water, medicine and seeds are kept.
        """
        villager = self.villager
        excess = villager.carried_weight() - villager.carry_capacity()
        if excess <= 0:
            return
        # A cart can keep the load: let the brain build it instead of losing items.
        if self.cart_build() and self.place != "sea":
            return
        protected = set(FOOD_ITEMS) | {"water", "clean_water", "salt_water", "herbs",
                                       "poultice", "salve", "tonic", "bandage",
                                       "herbal_tea", "seeds"}
        stacks = sorted(
            ((item, n) for item, n in villager.inventory.items()
             if n > 0 and item not in protected),
            key=lambda pair: (pair[0] != SPOILED_ITEM,
                              -UNIT_WEIGHT.get(pair[0], 1.0) * pair[1], pair[0]))
        for item, have in stacks:
            if excess <= 0:
                break
            weight = UNIT_WEIGHT.get(item, 1.0)
            count = have if weight <= 0 else min(have, math.ceil(excess / weight))
            stored = self._store(item, count) if self._at_shelter() else 0
            villager.inventory[item] = have - count
            if villager.inventory[item] <= 0:
                villager.inventory.pop(item)
                villager.freshness.pop(item, None)
            if stored:
                self._append_log({"day": self.day, "clock": self.clock, "event": "stored",
                                  "name": villager.name, "item": item, "count": stored})
            if count - stored > 0:
                self._append_log({"day": self.day, "clock": self.clock, "event": "dropped",
                                  "name": villager.name, "item": item,
                                  "count": count - stored})
            excess -= count * weight

    def _spend(self, item: str, count: int = 1) -> None:
        villager = self.villager
        short = count - villager.inventory.get(item, 0)
        if short > 0 and self._at_shelter():
            self._withdraw(item, short)
        villager.inventory[item] = villager.inventory.get(item, 0) - count
        if villager.inventory[item] <= 0:
            villager.freshness.pop(item, None)

    def _equip(self, tool: str) -> None:
        setattr(self.villager, tool, True)
        self.villager.durability[tool] = TOOL_DURABILITY.get(tool, 1)

    @staticmethod
    def _needs_sharp(recipe: dict) -> bool:
        """A meat or fish cook needs a knife or a sharp stone to pierce it."""
        return any(item in ("meat", "fish") for item in recipe.get("ingredients", {}))

    def _can_sharpen(self) -> bool:
        return bool(self.villager.knife or self._held("stones") > 0)

    def _sharpen(self) -> None:
        """Use the sharp tool: wear the knife, or chip one stone."""
        if self.villager.knife:
            self._wear_tool("knife")
        else:
            self._spend("stones", 1)

    def _wear_tool(self, tool: str) -> None:
        """Spend this tool's wear per use; it breaks and is removed at zero."""
        villager = self.villager
        if not getattr(villager, tool):
            return
        wear = self.cfg["wear"].get(tool, 1)
        left = villager.durability.get(tool, TOOL_DURABILITY.get(tool, 1)) - wear
        if left > 0:
            villager.durability[tool] = left
            return
        setattr(villager, tool, False)
        villager.durability.pop(tool, None)
        self._remember(f"the {tool} broke")
        self._append_log({"day": self.day, "clock": self.clock, "event": "tool_broke", "tool": tool})
        if tool == "boat" and self.place == "sea":
            villager.place = "shore"
            self.visited_places.add("shore")

    def durability_max(self) -> dict:
        """Max durability per equipped/built item; the shelter cap follows its tier."""
        caps = dict(TOOL_DURABILITY)
        if self.villager.pickaxe:
            caps["pickaxe"] = PICKAXE_TIERS.get(
                self.villager.pickaxe_tier, PICKAXE_TIERS["stone"])["durability"]
        if self.villager.shelter:
            caps["shelter"] = SHELTER_DURABILITY.get(self.villager.shelter, 1)
        if self.villager.cart:
            caps["cart"] = CART_TYPES.get(
                self.villager.cart_type, CART_TYPES["sled"])["durability"]
        return caps

    def repair_target(self, margin: float = 0.0) -> str | None:
        """The worn item with the lowest ratio inside its repair period, if any."""
        caps = self.durability_max()
        best: tuple[str, float] | None = None
        for name, cap in caps.items():
            if name == "shelter" and not self.villager.shelter:
                continue
            if name in TOOL_DURABILITY and not getattr(self.villager, name):
                continue
            left = self.villager.durability.get(name)
            if left is None or cap <= 0:
                continue
            ratio = left / cap
            if ratio <= REPAIR_BELOW + margin and (best is None or ratio < best[1]):
                best = (name, ratio)
        return best[0] if best else None

    def repair_cost(self, target: str) -> dict:
        """Materials to repair: the build cost scaled by the missing durability."""
        if target == "shelter":
            variant = SHELTER_BY_ID.get(self.villager.shelter)
            base = variant["ingredients"] if variant else {}
        else:
            base = RECIPES.get(target, {}).get("ingredients", {})
        cap = self.durability_max().get(target, 0)
        left = self.villager.durability.get(target, 0)
        damage = 0.0 if cap <= 0 else min(1.0, max(0.0, 1 - left / cap))
        if damage <= 0:
            return {}
        return {item: max(1, math.ceil(count * damage))
                for item, count in base.items() if count > 0}

    def repair_tool(self, target: str) -> str | None:
        """The tool this repair needs, matching what its build needed."""
        tier = shelter_tier(self.villager.shelter) if target == "shelter" else 0
        return build_tool(target, tier)

    # ---- DNA and drives ---------------------------------------------
    def _nudge_dna(self, villager: Villager, weight: str, delta: float) -> None:
        villager.dna[weight] = round(
            min(1.0, max(0.0, villager.dna.get(weight, DNA_DEFAULT_WEIGHT) + delta)), 3)

    def _drift_dna(self, villager: Villager, action: str) -> None:
        """Reinforce the weight behind a performed action; repeats nudge it."""
        weight = DNA_ACTION_WEIGHTS.get(action.split(":", 1)[0])
        if not weight:
            return
        cfg = self.cfg["dna"]
        villager.dna_repeats[weight] = villager.dna_repeats.get(weight, 0) + 1
        villager.dna_day_hits[weight] = villager.dna_day_hits.get(weight, 0) + 1
        villager.dna_season_hits[weight] = villager.dna_season_hits.get(weight, 0) + 1
        if villager.dna_repeats[weight] >= cfg["repeat_threshold"]:
            self._nudge_dna(villager, weight, cfg["drift_repeat"])
            villager.dna_repeats[weight] = 0

    def _drift_dna_day(self, villager: Villager, day: int) -> None:
        """One day of evidence: reinforce repeated habits, decay the rest toward default."""
        cfg = self.cfg["dna"]
        threshold = cfg["repeat_threshold"]
        for weight in DNA_WEIGHTS:
            current = villager.dna.get(weight, DNA_DEFAULT_WEIGHT)
            if villager.dna_day_hits.get(weight, 0) >= threshold:
                # A preserved habit does not decay while the villager keeps living it.
                self._nudge_dna(villager, weight, cfg["drift_day"])
            elif current > DNA_DEFAULT_WEIGHT:
                self._nudge_dna(villager, weight, -min(cfg["decay_day"], current - DNA_DEFAULT_WEIGHT))
            elif current < DNA_DEFAULT_WEIGHT:
                self._nudge_dna(villager, weight, min(cfg["decay_day"], DNA_DEFAULT_WEIGHT - current))
        if cfg["season_days"] and day % cfg["season_days"] == 0:
            top = max(DNA_WEIGHTS, key=lambda w: villager.dna_season_hits.get(w, 0))
            if villager.dna_season_hits.get(top, 0) >= threshold:
                self._nudge_dna(villager, top, cfg["drift_season"])
            villager.dna_season_hits = {}
        villager.dna_day_hits = {}
        villager.dna_repeats = {}
        villager.dna_day = day

    def _source_distance(self, need: str) -> float:
        """Walk minutes to where a need can be met; 0 when it can be met here."""
        villager = self.villager
        if need == "thirst":
            if self._water_source():
                return 0.0
            zones = {zone for key, (_, zone) in WATER_SOURCES.items()
                     if key in self.resources and self.resources[key]["amount"] > 0}
        else:
            if any(self._held(item) > 0 for item in FOOD_ITEMS):
                return 0.0
            food_keys = ("forest.wild_food", "village.crops", "coast.fish")
            zones = {key.split(".", 1)[0] for key in food_keys
                     if key in self.resources and self.resources[key]["amount"] > 0}
        if not zones or villager.zone in zones:
            return 0.0
        return float(min(self._walk_minutes(villager.zone, zone) for zone in zones))

    def threat(self) -> dict:
        """Current danger level, its top need and the minutes to harm."""
        villager = self.villager
        cold = "cold" in self.conditions()
        night_without_fire = self.is_night and not self.near_fire
        min_need = min(villager.hunger, villager.thirst)
        if villager.health <= 25 or min_need <= 10 or (cold and night_without_fire):
            level = 3
        elif min_need <= 25 or villager.sickness > 0 or cold:
            level = 2
        elif min_need <= 50 or villager.energy <= 20:
            level = 1
        else:
            level = 0
        needs = self.cfg["needs"]
        eta = {
            "hunger": villager.hunger / needs["hunger_per_hour"] * 60 if needs["hunger_per_hour"] else 0.0,
            "thirst": villager.thirst / needs["thirst_per_hour"] * 60 if needs["thirst_per_hour"] else 0.0,
        }
        if villager.energy <= 0:
            eta["energy"] = 0.0
        top = min(eta, key=lambda need: eta[need] + self._source_distance(need))
        minutes = eta[top] + self._source_distance(top)
        if villager.health <= 25:
            top = "health"
        elif cold and night_without_fire:
            top = "cold"
        return {"level": level, "top": top, "eta_minutes": round(minutes)}

    def survival_pressure(self) -> float:
        """0..1 survival pull: rises as needs fall, and cold or wet adds to it.

        It fades to 0 when stats are high (hunger and thirst at 35 or more,
        energy 15, health 25, no sickness), so comfort work resumes.
        """
        villager = self.villager
        pressure = max(
            (35 - min(villager.hunger, villager.thirst)) / 35,
            (15 - villager.energy) / 15,
            villager.sickness / 30,
            (25 - villager.health) / 25,
        )
        if "cold" in self.conditions():
            pressure += 0.35
        pressure += 0.35 * min(villager.wetness / 100, 1.0)
        return clamp(pressure, 0.0, 1.0)

    def survival_tier(self) -> int:
        """0 comfort, 1 watch, 2 hard survival, 3 emergency."""
        pressure = self.survival_pressure()
        if pressure > 0.5:
            return 3
        if pressure >= 0.2:
            return 2
        return 1 if pressure > 0 else 0

    def survival_xp_multiplier(self) -> float:
        """Learning scales down as survival pressure rises."""
        return SURVIVAL_XP[self.survival_tier()]

    def _comfort_gaps(self) -> list[dict]:
        """The two biggest non-survival gaps, severity 0..1."""
        villager = self.villager
        gaps = []
        following = next_shelter(villager.shelter)
        if villager.shelter is None:
            shelter = 1.0
        elif following is None:
            shelter = 0.0
        elif self.shelter_unlocked(following[1]) and self._affordable(following[1]):
            shelter = 0.7
        else:
            shelter = 0.4
        if shelter > 0:
            gaps.append({"gap": "shelter", "severity": shelter})
        food = sum(villager.inventory.get(item, 0) for item in FOOD_ITEMS)
        if food < 5:
            gaps.append({"gap": "food_store", "severity": round(1 - food / 5, 2)})
        missing_tool = ((not villager.axe and self._affordable(self.recipes.get("axe", {})))
                        or (not villager.boat and self._affordable(self.recipes.get("boat", {}))))
        if missing_tool:
            gaps.append({"gap": "tools", "severity": 0.6})
        if not villager.partner:
            gaps.append({"gap": "bonds", "severity": 1.0})
        if villager.energy < 50:
            gaps.append({"gap": "rest", "severity": round((50 - villager.energy) / 50, 2)})
        gaps.sort(key=lambda gap: gap["severity"], reverse=True)
        return gaps[:2]

    def drive_summary(self) -> dict:
        """Short projection of DNA and needs; the only DNA input the model sees."""
        villager = self.villager
        materials = [key.split(".", 1)[1] for key, res in self.resources.items()
                     if key.startswith(villager.zone + ".") and res["amount"] > 0]
        return {
            "threat": self.threat(),
            "needs": {"hunger": round(villager.hunger), "thirst": round(villager.thirst),
                      "energy": round(villager.energy), "health": round(villager.health)},
            "conditions": self.conditions(),
            "comfort": self._comfort_gaps(),
            "opportunity": {
                "zone": villager.zone,
                "place": self.place,
                "materials": materials,
                "daylight_minutes": max(0, self.cfg["day_end_hour"] * 60 - self.minute_of_day),
            },
            "dna": {"priority": "survive > thrive",
                    "weights": {w: round(villager.dna.get(w, DNA_DEFAULT_WEIGHT), 2)
                                for w in DNA_WEIGHTS}},
            "last": villager.dna_last,
        }

    def action_menu(self) -> list[str]:
        """Every feasible action the model may choose from, plus the basics."""
        villager = self.villager
        inventory = villager.inventory
        menu = {"explore"}
        if self.is_night:
            menu.add("sleep")
        else:
            menu.update(("rest", "nap"))
        water_here = self._water_source()
        carried_water = any(inventory.get(item, 0) for item in ("water", "clean_water", "salt_water"))
        if water_here or carried_water:
            menu.add("drink")
        if water_here:
            menu.add("fill")
        if (self.near_fire and inventory.get("sticks", 0) >= self.cfg["water"]["boil_sticks"]
                and (inventory.get("water", 0) or inventory.get("salt_water", 0))):
            menu.add("boil")
        if any(inventory.get(item, 0) for item in FOOD_ITEMS + (SPOILED_ITEM,)):
            menu.add("eat")
        if villager.zone == "forest":
            menu.update(("gather", "chop"))
            if any(self._hunt_ready(method_id) for method_id in HUNT_ORDER):
                menu.add("hunt")
        if self._fish_depth() and self._has_boat(villager) and villager.fishing_rod:
            menu.add("fish")
        if villager.zone == "village":
            menu.add("farm")
        # Collect only pays while a material here has stock and there is room.
        if any(self._here(key) and self.resources.get(key, {}).get("amount", 0) > 0
               and self._free_capacity(item) > 0
               for key, item in (self.materials.get(villager.zone) or [])):
            menu.add("collect")
        if inventory.get("sticks", 0) >= self.cfg["fire"]["sticks"]:
            menu.add("make_fire")
            if self._near_bonfire() and not self.near_fire:
                menu.add("light_bonfire")
        if self.near_fire:
            menu.add("gather_fire")
        if sum(1 for count in inventory.values() if count > 0) >= 2:
            menu.add("experiment")
        at_square = villager.zone == "village" and self.place == "square"
        if (self.shelter_project
                or (at_square and self._main_shelter_allowed() and self.best_shelter_variant())
                or self.best_camp_variant()):
            menu.add("build_shelter")
        if self.repair_target():
            menu.add("repair")
        if self.rescue_target() or villager.zone == "forest":
            menu.add("rescue")
        if "fertilize" in self.actions and inventory.get(SPOILED_ITEM, 0) > 0:
            menu.add("fertilize")
        if self.shelter_project:
            menu.add("abandon_shelter")
        if "vote" in self.actions and self.place == "square":
            menu.add("vote")
        if "mine" in self.actions and self.place == "cave" and villager.pickaxe:
            menu.add("mine")
        if "smelt" in self.actions and self.near_fire:
            menu.add("smelt")
        if "burn_charcoal" in self.actions and self.near_fire:
            menu.add("burn_charcoal")
        if "forge_pickaxe" in self.actions:
            menu.add("forge_pickaxe")
        if ("cure" in self.actions and inventory.get("salt", 0) >= self.cfg["mining"]["salt_per_cure"]
                and any(inventory.get(item, 0) > 0 for item in CURE_MAP)):
            menu.add("cure")
        if ("smoke" in self.actions and self.near_fire
                and inventory.get("sticks", 0) >= self.cfg["mining"]["smoke_sticks"]
                and any(inventory.get(item, 0) > 0 for item in SMOKE_MAP)):
            menu.add("smoke")
        can_run = villager.energy > 10
        for zone in PLACES:
            if zone != villager.zone:
                menu.add(f"go:{zone}")
                if can_run:
                    menu.add(f"run:{zone}")
        for place, zone in PLACE_ZONE.items():
            if place == self.place or zone != villager.zone:
                continue
            needs = PLACE_REQUIRES.get(place)
            if needs and not self._has_requirement(villager, needs):
                continue
            menu.add(f"go:{place}")
            if can_run:
                menu.add(f"run:{place}")
        return sorted(menu)

    # ---- option deduction -------------------------------------------
    def active_goals(self) -> frozenset[str]:
        """Goals that may open options right now, derived from state.

        A goal is a coarse guard only: every option still checks the action menu.
        """
        villager = self.villager
        weather = set(self.conditions())
        goals = {"basic", "survive", "work"}
        if self.rescue_target() or villager.zone == "forest":
            goals.add("rescue")
        if villager.sickness > 0 or villager.health <= 25:
            goals.add("sickness")
        if weather & {"hot", "cold"} or villager.wetness >= 30 or self.repair_target():
            goals.add("comfort")
        if self.shelter_project or self.best_shelter_variant() or self.best_camp_variant():
            goals.add("home")
        if self.is_night:
            goals.add("night")
        if villager.energy > 40:
            goals.add("learn")
        if "vote" in self.actions or "mine" in self.actions:
            goals.add("village")
        return frozenset(goals)

    def _option(self, action: str, goal: str, weight: float, menu: set[str]) -> Option:
        """A leaf option that is available exactly when the engine menu has it."""
        return Option(id=action, goal=goal, action=action,
                      weight=weight * self._circumstance(goal, action),
                      available=lambda sim, a=action: a in menu)

    def _circumstance(self, goal: str, action: str | None = None) -> float:
        """Scale a base weight by the situation; 1.0 is neutral.

        Every weight in the option tree is a base times this, so the numbers in
        `deduction_options` are starting points, not final priorities.
        """
        villager = self.villager
        pressure = self.survival_pressure()
        conditions = set(self.conditions())
        factor = 1.0
        if goal in SURVIVAL_GOALS:
            factor += pressure
        if goal == "sickness":
            factor += villager.sickness / 100
        if goal == "comfort":
            factor += 0.5 if conditions & {"cold", "hot"} else 0.0
            factor += villager.wetness / 100
        if goal == "home":
            factor += 0.5 if self.is_night or villager.wetness >= 30 else 0.0
        if goal == "night":
            factor += 0.5 if villager.energy < 30 else 0.0
        if goal == "work":
            factor += 0.5 if villager.energy > 60 else 0.0
        if goal == "learn":
            factor += 0.5 if villager.energy > 70 else 0.0
        if goal == "village":
            factor += 0.5 if self.leader is None else 0.0
        if action:
            drive = DNA_ACTION_WEIGHTS.get(action.split(":", 1)[0])
            if drive:
                factor *= 0.5 + villager.dna.get(drive, DNA_DEFAULT_WEIGHT)
        return factor

    def _travel_weight(self, action: str, base: float) -> float:
        """Distance lowers the weight: far stays available, just less attractive."""
        target = action.split(":", 1)[1]
        place = target if target in PLACE_ZONE else DEFAULT_PLACE.get(target, "square")
        return base / (1 + self._place_walk_minutes(self.place, place) / 60)

    def deduction_options(self, menu: set[str] | None = None) -> tuple[Option, ...]:
        """The goal-guarded option tree over the post-vital decision space.

        Goals own branches; a branch holds the concrete actions that serve it.
        Only the sub-choices that change the action string are branches.
        """
        menu = set(self.action_menu()) if menu is None else menu
        villager = self.villager
        leaf = self._option
        options: list[Option] = []

        # Rescue: reach the target, then help.
        target = self.rescue_target()
        rescue_children = []
        if target:
            place = target.place or DEFAULT_PLACE.get(target.zone, "")
            if place and place != self.place:
                rescue_children.append(leaf(f"go:{place}", "rescue", 9, menu))
            rescue_children.append(leaf("rescue", "rescue", 8, menu))
        elif villager.zone == "forest":
            rescue_children.append(leaf("rescue", "rescue", 1, menu))
        if rescue_children:
            options.append(Option(id="rescue", goal="rescue", weight=90,
                                  children=tuple(rescue_children)))

        # Sickness: treat, brew, gather herbs, or rest.
        sick_children = [leaf(action, "sickness", weight, menu)
                         for action, weight in (("treat", 9), ("brew", 8), ("rest", 2))]
        herb = self.gather_action("herbs")
        if herb:
            sick_children.append(leaf(herb, "sickness", 5, menu))
        options.append(Option(id="sickness", goal="sickness", weight=80,
                              children=tuple(sick_children)))

        # Comfort: fire, repair, the small chores, and cooling when hot.
        comfort_children = [leaf(action, "comfort", weight, menu)
                            for action, weight in (("make_fire", 6), ("light_bonfire", 5),
                                                   ("gather_fire", 3), ("repair", 4),
                                                   ("fertilize", 2), ("cure", 2),
                                                   ("smoke", 2), ("drop", 1))]
        if "hot" in set(self.conditions()):
            cool = self.cooling_place(villager)
            if cool and cool != self.place:
                zone = PLACE_ZONE[cool]
                action = f"go:{zone}" if villager.zone != zone else f"go:{cool}"
                comfort_children.append(leaf(action, "comfort", 4, menu))
        options.append(Option(id="comfort", goal="comfort", weight=50,
                              children=tuple(comfort_children)))

        # Home: use a shelter, improve it, or walk to the village.
        home_children = []
        if villager.shelter:
            home_children.append(leaf("go:shelter", "home", 6, menu))
        home_children.append(leaf("build_shelter", "home", 5, menu))
        if villager.zone != "village":
            home_children.append(leaf("go:village", "home", 3, menu))
        options.append(Option(id="home", goal="home", weight=35,
                              children=tuple(home_children)))

        # Night: sleep, or gather by a fire (vital already owns shelter at night).
        if self.is_night:
            options.append(Option(id="night", goal="night", weight=60, children=(
                leaf("sleep", "night", 8, menu),
                leaf("gather_fire", "night", 2, menu),
                leaf("light_bonfire", "night", 2, menu))))

        # Learn: explore or experiment when energy is high.
        options.append(Option(id="learn", goal="learn", weight=10, children=(
            leaf("explore", "learn", 2, menu), leaf("experiment", "learn", 2, menu))))

        # Survive: the DNA directives ("find a way to survive", "make a good and
        # comfortable living") bias the survival actions by the villager's drives.
        # Weight rises with survival pressure; a drive at 0.5 is neutral.
        survive_children = [leaf(action, "survive", base, menu)
                            for action, base in (("hunt", 4.0), ("fish", 4.0),
                                                 ("gather", 3.0), ("collect", 3.0),
                                                 ("craft", 3.0), ("gather_fire", 2.0),
                                                 ("explore", 2.0), ("experiment", 2.0))]
        options.append(Option(id="survive", goal="survive", weight=15,
                              children=tuple(survive_children)))

        # Village duties: vote and the mining chain.
        options.append(Option(id="village", goal="village", weight=25, children=tuple(
            leaf(action, "village", weight, menu)
            for action, weight in (("vote", 4), ("mine", 3), ("smelt", 3),
                                   ("burn_charcoal", 3), ("forge_pickaxe", 3)))))

        # Work: useful actions, with travel weighted by distance.
        work_children = [leaf(action, "work", weight, menu)
                         for action, weight in (("craft", 4), ("fish", 4), ("chop", 3),
                                                ("gather", 3), ("farm", 3), ("collect", 2))]
        for action in sorted(menu):
            if action.startswith(("go:", "run:")):
                work_children.append(leaf(action, "work", self._travel_weight(action, 1.0), menu))
        options.append(Option(id="work", goal="work", weight=20,
                              children=tuple(work_children)))

        # Basics: always there, so the model always has a valid fallback.
        options.append(Option(id="basic", goal="basic", weight=0.5, children=(
            leaf("rest", "basic", 0.3, menu), leaf("nap", "basic", 0.3, menu),
            leaf("explore", "basic", 0.2, menu))))
        # Branches are bases too: scale each one by its goal's circumstances.
        return tuple(Option(id=option.id, goal=option.goal,
                            weight=option.weight * self._circumstance(option.goal),
                            action=option.action, available=option.available,
                            children=option.children)
                     for option in options)

    def deduction_menu(self) -> list[str]:
        """Feasible actions ranked by the deduction, best first.

        Records the winning path as JSON-safe pairs in brain_status["deduction"].
        """
        menu = set(self.action_menu())
        found = list(deduce_all(self.deduction_options(menu), self, self.active_goals()))
        top = found[0] if found else None
        self.brain_status = {
            **self.brain_status,
            "deduction": ([[option_id, round(weight, 3)] for option_id, weight in top.path]
                          if top else []),
        }
        ranked: list[str] = []
        for deduction in found:
            if deduction.action not in ranked:
                ranked.append(deduction.action)
        return ranked

    def _note_dna_override(self, villager: Villager, action: str, threat: int,
                           needs_before: dict) -> None:
        """Remember when a Villager chose a comfort drive while survival was threatened."""
        weight = DNA_ACTION_WEIGHTS.get(action.split(":", 1)[0])
        if threat < 2 or weight not in DNA_COMFORT_WEIGHTS:
            return
        villager.dna_pending = {"action": action, "threat": threat, "needs": dict(needs_before)}
        self._append_log({"day": self.day, "clock": self.clock, "event": "dna_override",
                          "villager": villager.name, "action": action, "threat": threat,
                          "directives": list(DNA_DIRECTIVES) + villager.dna_directives,
                          "dna": {w: round(villager.dna.get(w, DNA_DEFAULT_WEIGHT), 2)
                                  for w in DNA_WEIGHTS}})

    def _settle_dna_override(self, villager: Villager) -> None:
        """Turn the pending override into a consequence line on that Villager's next turn."""
        pending = villager.dna_pending
        if not pending:
            return
        after = {"hunger": villager.hunger, "thirst": villager.thirst,
                 "energy": villager.energy, "health": villager.health}
        deltas = {key: round(after[key] - pending["needs"][key], 1) for key in after}
        text = ", ".join(f"{key} {value:+.0f}" for key, value in deltas.items() if value)
        villager.dna_last = f"{pending['action']} at threat {pending['threat']}: {text or 'no change'}"
        self._append_log({"day": self.day, "clock": self.clock, "event": "dna_consequence",
                          "villager": villager.name, "action": pending["action"],
                          "threat": pending["threat"], "deltas": deltas})
        villager.dna_pending = {}

    def shelter_unlocked(self, shelter: dict) -> bool:
        requires = shelter.get("requires")
        return not requires or self.villager.skill_level(requires[0]) >= requires[1]

    # ---- shelter knowledge and projects -----------------------------
    def _know_zone(self, zone: str, villager: Villager | None = None) -> None:
        """Record the resources a Villager has seen in a zone."""
        villager = villager or self.villager
        known = villager.known_resources.setdefault(zone, [])
        for key in self.resources:
            if key.startswith(zone + ".") and key not in known:
                known.append(key)

    def _knows_material(self, villager: Villager, item: str) -> bool:
        """Whether a material is carried or was seen somewhere."""
        if villager.inventory.get(item, 0) > 0:
            return True
        return any(material_item(key) == item or key.split(".", 1)[1] == item
                   for keys in villager.known_resources.values() for key in keys)

    def _shelter_ready(self, variant: dict, villager: Villager | None = None) -> bool:
        """Skill gate first, then the blueprint: crude needs none, efficient does."""
        villager = villager or self.villager
        requires = variant.get("requires")
        if requires and villager.skill_level(requires[0]) < requires[1]:
            return False
        return bool(variant.get("crude")) or variant["id"] in self.known_shelters

    def _shelter_known_materials(self, variant: dict, villager: Villager | None = None) -> bool:
        villager = villager or self.villager
        return all(self._knows_material(villager, item) for item in variant["ingredients"])

    def _shelter_makeable(self, variant: dict, villager: Villager | None = None) -> bool:
        """Skill plus known materials: what the Villager could learn to build."""
        villager = villager or self.villager
        requires = variant.get("requires")
        if requires and villager.skill_level(requires[0]) < requires[1]:
            return False
        return self._shelter_known_materials(variant, villager)

    def best_shelter_variant(self, crude_only: bool = False) -> dict | None:
        """The best variant the Villager can start: known materials, skill, blueprint."""
        villager = self.villager
        tier = shelter_tier(villager.shelter)
        candidates = [variant for variant in SHELTER_VARIANTS
                      if variant["tier"] >= max(tier, 0) and variant["id"] != villager.shelter
                      and (variant["crude"] or not crude_only)
                      and self._shelter_ready(variant) and self._shelter_known_materials(variant)]
        if not candidates:
            return None
        return max(candidates, key=lambda v: (not v["crude"], v["tier"], v["durability"]))

    def best_camp_variant(self, villager: Villager | None = None) -> dict | None:
        """The best crude shelter to pitch, ignoring the equipped shelter's tier."""
        villager = villager or self.villager
        candidates = [variant for variant in SHELTER_VARIANTS
                      if variant["crude"]
                      and self._shelter_ready(variant, villager)
                      and self._shelter_known_materials(variant, villager)]
        if not candidates:
            return None
        return max(candidates, key=lambda v: (v["tier"], v["durability"]))

    def _propose_shelter(self) -> bool:
        """Offer the best efficient shelter blueprint the Villager can now make."""
        tier = shelter_tier(self.villager.shelter)
        max_tier = max(variant["tier"] for variant in SHELTER_VARIANTS)
        for candidate_tier in range(max(tier, 0), max_tier + 1):
            options = [variant for variant in SHELTER_VARIANTS
                       if variant["tier"] == candidate_tier and not variant["crude"]
                       and variant["id"] != self.villager.shelter
                       and self._shelter_makeable(variant)]
            if not options:
                continue
            best = max(options, key=lambda v: v["durability"])
            family = f"shelter_{candidate_tier}"
            if (best["id"] in self.known_shelters or family in self.pending
                    or family in self.dismissed):
                continue
            self._propose(family, {
                "name": best["name"], "kind": "shelter", "shelter": best["id"],
                "tier": candidate_tier, "ingredients": best["ingredients"],
                "build_hours": best["build_hours"],
                "detail": f"{best['build_hours']}h of work, needs {', '.join(best['ingredients'])}",
            })
            self._remember(f"figured out how to build a {best['name']}")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "shelter_proposed", "shelter": best["id"]})
            return True
        return False

    def _villager_named(self, name: str) -> Villager | None:
        return next((v for v in self.villagers if v.name == name and v.alive), None)

    def _relatives(self, villager: Villager) -> list[Villager]:
        names = {villager.partner, *villager.parents, *villager.children, *villager.siblings}
        names.discard(None)
        return [v for v in self.villagers if v.name in names and v is not villager]

    def _start_shelter_project(self, variant: dict, anchor=None, camping: bool = False) -> bool:
        anchor = tuple(anchor) if anchor is not None else PLACE_CELLS["square"]
        if not camping:
            # Main shelters are village buildings: anchor the project at the
            # first claimable Village cell, never the totem or a no-build cell.
            anchor = self._claimable_cell(anchor, "shelter_cell", variant)
            if anchor is None:
                return False
        elif anchor == TOTEM_CELL:
            # The totem is a no-build cell: pitch a camping shelter beside it.
            anchor = self._claimable_cell(anchor, "shelter_cell", variant)
            if anchor is None:
                return False
        self.shelter_project = {
            "variant": variant["id"], "name": variant["name"], "tier": variant["tier"],
            "phase": "gather", "need": dict(variant["ingredients"]),
            "progress_min": 0, "total_min": variant["build_hours"] * 60,
            "lead": self.villager.name, "helpers": [],
            "anchor": list(anchor), "camping": bool(camping),
        }
        self._remember(f"started building a {variant['name']}")
        self._append_log({"day": self.day, "clock": self.clock, "event": "shelter_started",
                          "shelter": variant["id"], "lead": self.villager.name})
        return True

    def _shelter_materials_ready(self) -> bool:
        lead = self._villager_named(self.shelter_project["lead"])
        return bool(lead) and all(lead.inventory.get(item, 0) >= count
                                  for item, count in self.shelter_project["need"].items())

    def _project_work(self, villager: Villager) -> int:
        """Minutes a builder adds: the lead works fully, helpers add a fixed fraction."""
        project = self.shelter_project
        if villager.name == project["lead"]:
            return SHELTER_WORK_MINUTES
        safe = villager.hunger >= 35 and villager.thirst >= 35 and villager.energy >= 15
        if (not safe or villager.name in project["helpers"]
                or len(project["helpers"]) >= SHELTER_MAX_HELPERS):
            return 0
        project["helpers"].append(villager.name)
        return int(SHELTER_WORK_MINUTES * SHELTER_HELP_FRACTION)

    def _claimable_cell(self, anchor, attr: str, variant=None) -> tuple[int, int] | None:
        """First cell spiralling from anchor that may host a villager-built object.

        No overlap rule: keep clear of the totem, every villager-built
        shelter/farm footprint and every plotted map asset footprint. Shared by
        claiming and by shelter project anchoring, so a project site is never
        placed where its finished object could not be claimed.
        """
        occupied = {TOTEM_CELL} | self._built_object_cells() | self._map_object_cells()
        cx, cy = tuple(anchor)
        # Farmland claims are restricted to drawn Village/Farm zones. A
        # readable map.db without either template can never match, so bail
        # before scanning; an unreadable/missing db keeps the legacy claim.
        farm_gating = False
        if attr == "farm_cell":
            known = self._known_templates()
            if known is not None:
                if not known & {"village", "farm"}:
                    return None
                farm_gating = True
        # Main (non-crude) shelters are village buildings: their claimed cell
        # must be a drawn Village zone cell. Camping crude shelters stay on any
        # habitable cell. An unreadable/missing map.db keeps the legacy claim.
        shelter_gating = False
        if attr == "shelter_cell" and variant is not None and not variant.get("crude"):
            known = self._known_templates()
            if known is not None:
                if "village" not in known:
                    return None
                shelter_gating = True
        for cell in spiral_cells(cx, cy, DISPLAY_RADIUS):
            if cell in occupied:
                continue
            terrain = self._terrain_at(cell)
            if terrain is not None and not is_habitable(terrain):
                continue
            template = self._drawn_template_at(cell)
            if template == "no_build":
                continue
            if shelter_gating and template != "village":
                continue
            if farm_gating and template not in ("village", "farm"):
                continue
            return cell
        if attr == "farm_cell" or shelter_gating:
            return None  # no eligible zone cell: leave the attribute unchanged
        if (cx, cy) == TOTEM_CELL or self._drawn_template_at((cx, cy)) == "no_build":
            return None  # the anchor is the totem or a no-build zone: claim nothing
        return (cx, cy)  # seed exhausted, unreachable in practice

    def _claim_object_cell(self, villager: Villager, attr: str, anchor=None) -> tuple[int, int] | None:
        cx, cy = tuple(anchor) if anchor is not None else PLACE_CELLS["square"]
        variant = SHELTER_BY_ID.get(villager.shelter) if attr == "shelter_cell" else None
        cell = self._claimable_cell((cx, cy), attr, variant)
        if cell is not None:
            setattr(villager, attr, cell)
        return cell

    def _move_object_cell(self, command: str) -> None:
        """Relocate a villager-built shelter (all owners) or farm to an exact cell.

        Sent by the map editor's Move tool: villager-built objects live in the
        villagers' own state, so moving one is an engine command, not a map save.
        """
        try:
            _, kind, sx, sy, tx, ty = command.split(":")
            source, target = (int(sx), int(sy)), (int(tx), int(ty))
        except (ValueError, TypeError):
            return
        if kind not in ("shelter", "farm") or source == target:
            return
        attr = f"{kind}_cell"
        owners = [v for v in self.villagers if getattr(v, attr, None) == source]
        variant = owners[0].shelter if owners and kind == "shelter" else None
        if not owners or not self._object_cell_free(target, kind, variant, skip=owners):
            self._append_log({"day": self.day, "clock": self.clock, "event": "move_cell_refused",
                              "kind": kind, "from": list(source), "to": list(target)})
            return
        for villager in owners:
            setattr(villager, attr, target)
        self._remember(f"moved {kind} to {target[0]},{target[1]}")
        self._append_log({"day": self.day, "clock": self.clock, "event": "move_cell",
                          "kind": kind, "from": list(source), "to": list(target),
                          "owners": [v.name for v in owners]})
        self._snapshot()

    def _built_object_cells(self, skip=()) -> set[tuple[int, int]]:
        """Every cell owned by a villager-built shelter or farm, full footprints."""
        cells = set()
        for other in self.villagers:
            if other in skip:
                continue
            anchor = getattr(other, "shelter_cell", None)
            if anchor is not None:
                w, h = shelter_footprint(other.shelter)
                cells.update((anchor[0] + dx, anchor[1] + dy)
                             for dx in range(w) for dy in range(h))
            farm = getattr(other, "farm_cell", None)
            if farm is not None:
                cells.add(tuple(farm))
        return cells

    def _map_object_cells(self) -> set[tuple[int, int]]:
        """Every cell occupied by a plotted map asset (well, bonfire, boat, shelter...)."""
        cells = set()
        try:
            conn = self._map_db_ro()
        except (sqlite3.Error, OSError):
            return cells
        try:
            try:
                rows = conn.execute("SELECT kind, x, y, rot FROM map_objects").fetchall()
            except sqlite3.Error:
                # Older map.db without a rot column.
                rows = [(kind, x, y, "") for kind, x, y in
                        conn.execute("SELECT kind, x, y FROM map_objects")]
        except (sqlite3.Error, ValueError, TypeError):
            rows = []
        finally:
            conn.close()
        for kind, x, y, rot in rows:
            if kind == "grave":
                continue  # a headstone is a marker, not an obstacle
            try:
                w, h = footprint(kind, rot or "")
                x, y = int(x), int(y)
            except (TypeError, ValueError):
                continue
            cells.update((x + dx, y + dy) for dx in range(w) for dy in range(h))
        return cells

    def _object_cell_free(self, cell: tuple[int, int], kind: str, variant=None, skip=()) -> bool:
        """A villager-built object may move onto free, habitable, non-no-build ground.

        No overlap rule: every footprint cell of the object must be clear of the
        totem, other villager-built objects (full footprints) and plotted assets.
        """
        w, h = shelter_footprint(variant) if kind == "shelter" else (1, 1)
        cells = {(cell[0] + dx, cell[1] + dy) for dx in range(w) for dy in range(h)}
        blocked = self._built_object_cells(skip) | self._map_object_cells()
        if TOTEM_CELL in cells or cells & blocked:
            return False
        for c in cells:
            terrain = self._terrain_at(c)
            if terrain is not None and not is_habitable(terrain):
                return False
            template = self._drawn_template_at(c)
            if template == "no_build":
                return False
            if kind == "farm" and template is not None and template not in ("village", "farm"):
                return False
        return True

    def _finish_shelter(self) -> str:
        project = self.shelter_project
        lead = self._villager_named(project["lead"]) or self.villager
        variant = SHELTER_BY_ID[project["variant"]]
        camping = bool(project.get("camping"))
        if camping:
            # A camp shelters its own place; it is tracked apart from the
            # equipped shelter so pitching one never downgrades a better house.
            lead.camp = {"variant": variant["id"], "place": self.place}
        # shortcut: a camp never wears out on its own, only an equipped one does
        # (durability); give camps durability when they start lasting for days.
        keep = camping and lead.shelter and shelter_tier(lead.shelter) > variant["tier"]
        if not keep:
            lead.shelter = variant["id"]
            if camping:
                lead.durability["shelter"] = CAMPING_SHELTER_DURABILITY
            else:
                lead.durability["shelter"] = variant["durability"]
            anchor = project.get("anchor")
            cell = self._claim_object_cell(
                lead, "shelter_cell",
                anchor=tuple(anchor) if anchor is not None else None)
            # Only half the footprint can be occupied, so a small shelter houses
            # just its lead: big families must build a larger house or more shelters.
            occupants = [lead]
            for helper_name in project.get("helpers", []):
                helper = self._villager_named(helper_name)
                if helper is not None and helper.alive:
                    occupants.append(helper)
            for occupant in occupants[:shelter_capacity(variant["id"])]:
                occupant.shelter_cell = cell
        self._gain_skill("building", 5)
        self._gain_skill("engineering", 4)
        self._remember(f"finished the {variant['name']}")
        self._append_log({"day": self.day, "clock": self.clock, "event": "shelter_finished",
                          "shelter": variant["id"], "lead": lead.name,
                          "helpers": project["helpers"]})
        self.shelter_project = None
        return variant["id"]

    def _hold_vote(self) -> tuple[int, str, float]:
        """Elect a village leader: every living villager backs the most skilled candidate."""
        living = [v for v in self.villagers if v.alive]
        if len(living) <= 1:
            if living:
                self.leader = living[0].name
            return 10, "vote", -1.0
        tally: dict[str, int] = {}
        for voter in living:
            candidate = max(living, key=lambda v: (v.skills.get("leadership", 0.0),
                                                    v.age_days, -self.villagers.index(v)))
            tally[candidate.name] = tally.get(candidate.name, 0) + 1
        winner = max(living, key=lambda v: (tally.get(v.name, 0), v.skills.get("leadership", 0.0),
                                            v.age_days, -self.villagers.index(v)))
        self.leader = winner.name
        self._gain_skill("leadership", 5)
        self._remember(f"{winner.name} was chosen as village leader")
        self._append_log({"day": self.day, "clock": self.clock, "event": "election",
                          "leader": winner.name, "tally": tally})
        return 30, "vote", -2.0

    # ---- governance and gatherings -----------------------------------
    def governance_known(self) -> bool:
        """Governance counts once its child skill is unlocked and approved."""
        return self.skill_ready("governance")

    def gathering_payload(self) -> dict:
        """What the dashboard needs: the available list, the planned id and the cooldowns."""
        planned = GATHERINGS.get(self.planned_gathering or "", {})
        return {"available": self.available_gatherings(), "planned": self.planned_gathering,
                "planned_name": planned.get("name"), "cooldowns": self.gathering_cooldowns}

    def available_gatherings(self) -> list[dict]:
        """Events governance could hold now: gate, window, fire and cooldown."""
        if not self.governance_known():
            return []
        night = self.is_night
        available = []
        for event_id, event in GATHERINGS.items():
            if self.gathering_cooldowns.get(event_id, 0) > self.time_min:
                continue
            if event["window"] != "any" and (event["window"] == "night") != night:
                continue
            if event.get("needs_fire") and not self.near_fire:
                continue
            available.append({"id": event_id, "name": event["name"],
                              "place": event["place"], "minutes": event["minutes"],
                              "detail": event["detail"]})
        return available

    def _gathering_effect(self, villager: Villager, effects: dict) -> None:
        """Apply a gathering's real-state deltas to one resident (DNA clamped 0..1)."""
        for stat in ("energy", "health", "hunger", "thirst", "sickness"):
            if stat in effects:
                setattr(villager, stat, clamp(getattr(villager, stat) + effects[stat]))
        for weight, delta in (effects.get("dna") or {}).items():
            self._nudge_dna(villager, weight, delta)

    def _resolve_gathering(self, event_id: str) -> tuple[int, str, float]:
        """Hold one gathering: navigate there, then apply it to every resident."""
        event = GATHERINGS.get(event_id)
        if (event is None or self.leader != self.villager.name
                or event_id not in {entry["id"] for entry in self.available_gatherings()}):
            return self._resolve("rest")
        place = event["place"]
        if place and self.place != place:
            return self._resolve(f"go:{place}")
        if event.get("needs_fire") and not self.near_fire:
            sticks = self.cfg["fire"]["sticks"]
            return self._resolve("make_fire" if self._held("sticks") >= sticks else "rest")
        self.planned_gathering = None
        self.gathering_cooldowns[event_id] = self.time_min + event["cooldown_days"] * MINUTES_PER_DAY
        for resident in self.villagers:
            if resident.alive:
                self._gathering_effect(resident, event["effects"])
        if event["effects"].get("leadership_xp"):
            self._gain_skill("leadership", event["effects"]["leadership_xp"])
        participants = [resident.name for resident in self.villagers if resident.alive]
        self._remember(f"held the {event['name']}")
        self._append_log({"day": self.day, "clock": self.clock, "event": "gathering",
                          "gathering": event_id, "name": event["name"],
                          "participants": participants})
        return event["minutes"], f"gather:{event_id}", 0.0

    def governance_action(self) -> str | None:
        """The leader's move: hold a planned gathering, or pick one to hold."""
        if self.leader != self.villager.name or not self.governance_known():
            return None
        available = {entry["id"]: entry for entry in self.available_gatherings()}
        if not available:
            return None
        event_id = self.planned_gathering if self.planned_gathering in available else next(iter(available))
        event = GATHERINGS[event_id]
        if event["place"] and self.place != event["place"]:
            return f"go:{event['place']}"
        return f"gather:{event_id}"

    # ---- mining -----------------------------------------------------
    def _next_pickaxe(self) -> str | None:
        """The pickaxe tier to forge next, or None at the top of the ladder."""
        villager = self.villager
        if not villager.pickaxe:
            return "stone"
        index = PICKAXE_ORDER.index(villager.pickaxe_tier) \
            if villager.pickaxe_tier in PICKAXE_ORDER else 0
        return PICKAXE_ORDER[index + 1] if index + 1 < len(PICKAXE_ORDER) else None

    def _reachable_vein(self) -> dict | None:
        """The richest vein the villager's skill and pickaxe can break, if it has stock."""
        villager = self.villager
        if not villager.pickaxe:  # the cave is walkable, but mining needs the tool
            return None
        tier = PICKAXE_TIERS.get(villager.pickaxe_tier, PICKAXE_TIERS["stone"])
        for vein in MINE_VEINS:
            if villager.skill_level("mining") < vein["mining"]:
                continue
            if tier["mining"] < PICKAXE_TIERS[vein["pickaxe"]]["mining"]:
                continue
            if self.resources.get(vein["resource"], {}).get("amount", 0) < 1:
                continue
            return vein
        return None

    def _mine_crew_tick(self) -> float:
        """Keep the crew current and return the lead's yield multiplier.

        The lead starts the crew; others join on trial and the lead approves them
        after `trial_days`; approved helpers add `help_fraction` yield each.
        """
        crew = self.mine_crew
        villager = self.villager
        if not crew or not self._villager_named(crew.get("lead", "")):
            crew = self.mine_crew = {"lead": villager.name, "joiners": {}, "helpers": []}
        if villager.name != crew["lead"]:
            crew["joiners"].setdefault(villager.name, self.day)
            return 1.0
        cfg = self.cfg["mining"]
        for name, joined in list(crew["joiners"].items()):
            member = self._villager_named(name)
            if not member:
                crew["joiners"].pop(name)
            elif self.day - joined >= cfg["trial_days"] and len(crew["helpers"]) < cfg["max_helpers"]:
                crew["joiners"].pop(name)
                crew["helpers"].append(name)
                self._remember(f"{name} was approved for the mine crew")
                self._append_log({"day": self.day, "clock": self.clock,
                                  "event": "mine_crew_approved", "name": name,
                                  "lead": crew["lead"]})
        return 1 + cfg["help_fraction"] * len(crew["helpers"])

    def _mine(self) -> tuple[int, str, float]:
        villager = self.villager
        cfg = self.cfg["mining"]
        if villager.zone != "forest":
            return self._resolve("go:forest")
        if self.place != "cave":
            return self._resolve("go:cave")
        if not villager.pickaxe:
            return self._resolve("rest")
        vein = self._reachable_vein()
        if vein is None:
            self._remember("the ore veins are worked out")
            return self._resolve("rest")
        if vein["light"] and not self.near_fire:
            if self._held("sticks") >= self.cfg["fire"]["sticks"]:
                return self._resolve("make_fire")
            gather = self.gather_action("sticks")
            return self._resolve(gather) if gather else self._resolve("rest")
        crew_yield = self._mine_crew_tick()
        got = self.take(vein["resource"],
                        min(vein["yield"] * villager.trait_effect("yield") * crew_yield,
                            self._free_capacity(vein["item"])))
        if got <= 0:
            return self._resolve("rest")
        self._add_tailings(got * cfg["tailings_per_ore"])
        # A bad seam halves the haul or spikes the wear; skill makes it rarer.
        fail = max(cfg["fail_floor"],
                   cfg["fail_chance"] - cfg["fail_level_scale"] * villager.skill_level("mining"))
        mishap = self.rng.random() < fail
        spike = False
        if mishap:
            if self.rng.random() < 0.5:
                got = max(1.0, got * 0.5)
                self._remember("the seam crumbled")
            else:
                spike = True
                self._remember("the pickaxe took a hard knock")
        self._gain(vein["item"], int(got))
        self._wear_tool("pickaxe")
        if spike:
            self._wear_tool("pickaxe")  # the wear spike of a bad strike
        self._gain_skill("mining", vein["xp"])
        self._gain_skill("engineering", 1)
        self._gain_strength(3)
        return vein["minutes"], f"mine:{vein['id']}", -vein["energy"]

    def _burn_charcoal(self) -> tuple[int, str, float]:
        villager = self.villager
        cfg = self.cfg["mining"]
        if villager.zone != "village":
            return self._resolve("go:village")
        if self.place != "square":
            return self._resolve("go:square")
        if not self.near_fire:
            if self._held("sticks") >= self.cfg["fire"]["sticks"]:
                return self._resolve("make_fire")
            return self._resolve("rest")
        if self._held("wood") >= cfg["charcoal_wood"]:
            self._spend("wood", cfg["charcoal_wood"])
        elif self._held("driftwood") >= cfg["charcoal_driftwood"]:
            self._spend("driftwood", cfg["charcoal_driftwood"])
        else:
            return self._resolve("go:forest") if villager.zone != "forest" else self._resolve("chop")
        self._gain("coal", 1)
        self._gain_skill("firemaking", cfg["charcoal_xp"])
        self._remember("burned charcoal")
        return cfg["charcoal_minutes"], "burn_charcoal", -cfg["charcoal_energy"]

    def _smelt(self) -> tuple[int, str, float]:
        villager = self.villager
        cfg = self.cfg["mining"]
        if villager.zone != "village":
            return self._resolve("go:village")
        if self.place != "square":
            return self._resolve("go:square")
        if not self.near_fire:
            if villager.inventory.get("sticks", 0) >= self.cfg["fire"]["sticks"]:
                return self._resolve("make_fire")
            return self._resolve("rest")
        if self._held("coal") <= 0:
            return self._resolve("rest")
        wanted = "iron_ore" if self._next_pickaxe() == "iron" else "copper_ore"
        pairs = (("copper_ore", "copper_ingot"), ("iron_ore", "iron_ingot"))
        for ore, ingot in sorted(pairs, key=lambda pair: pair[0] != wanted):
            if self._held(ore) > 0:
                self._spend(ore, 1)
                self._spend("coal", 1)
                self._gain(ingot, 1)
                self._gain_skill("crafting", cfg["smelt_xp"])
                self._remember(f"smelted {ingot.replace('_', ' ')}")
                return cfg["smelt_minutes"], "smelt", -cfg["smelt_energy"]
        return self._resolve("rest")

    def _forge_pickaxe(self) -> tuple[int, str, float]:
        villager = self.villager
        cfg = self.cfg["mining"]
        if villager.zone != "village":
            return self._resolve("go:village")
        if self.place != "square":
            return self._resolve("go:square")
        tier = self._next_pickaxe()
        if tier is None:
            return self._resolve("rest")
        entry = PICKAXE_TIERS[tier]
        if not all(self._held(item) >= count
                   for item, count in entry["ingredients"].items()):
            return self._resolve("rest")
        for item, count in entry["ingredients"].items():
            self._spend(item, count)
        villager.pickaxe = True
        villager.pickaxe_tier = tier
        villager.durability["pickaxe"] = entry["durability"]
        self._gain_skill("crafting", cfg["forge_xp"])
        self._gain_skill("mining", 2)
        self._remember(f"forged a {entry['name']}")
        self._append_log({"day": self.day, "clock": self.clock,
                          "event": "pickaxe_forged", "tier": tier})
        return cfg["forge_minutes"], f"forge:{tier}", -cfg["forge_energy"]

    def _cure(self) -> tuple[int, str, float]:
        villager = self.villager
        cfg = self.cfg["mining"]
        if villager.zone != "village":
            return self._resolve("go:village")
        if self.place != "square":
            return self._resolve("go:square")
        if self._held("salt") < cfg["salt_per_cure"]:
            return self._resolve("rest")
        target = next((item for item in CURE_MAP
                       if self._held(item) > 0), None)
        if target is None:
            return self._resolve("rest")
        self._spend("salt", cfg["salt_per_cure"])
        count = self._held(target)
        self._spend(target, count)
        villager.freshness.pop(target, None)
        self._gain(CURE_MAP[target], count)
        self._gain_skill("farming", cfg["cure_xp"])
        self._remember(f"cured the {target} with salt")
        return cfg["cure_minutes"], f"cure:{target}", -cfg["cure_energy"]

    def _smoke(self) -> tuple[int, str, float]:
        villager = self.villager
        cfg = self.cfg["mining"]
        if villager.zone != "village":
            return self._resolve("go:village")
        if self.place != "square":
            return self._resolve("go:square")
        if not self.near_fire:
            if self._held("sticks") >= self.cfg["fire"]["sticks"]:
                return self._resolve("make_fire")
            return self._resolve("rest")
        if self._held("sticks") < cfg["smoke_sticks"]:
            gather = self.gather_action("sticks")
            return self._resolve(gather) if gather else self._resolve("rest")
        target = next((item for item in SMOKE_MAP
                       if self._held(item) > 0), None)
        if target is None:
            return self._resolve("rest")
        self._spend("sticks", cfg["smoke_sticks"])
        count = self._held(target)
        self._spend(target, count)
        villager.freshness.pop(target, None)
        self._gain(SMOKE_MAP[target], count)
        self._gain_skill("firemaking", cfg["smoke_xp"])
        self._remember(f"smoked the {target} over the fire")
        return cfg["smoke_minutes"], f"smoke:{target}", -cfg["smoke_energy"]

    def industry_action(self) -> str | None:
        """The next step of the mining chain, or None when it has nothing to do."""
        villager = self.villager
        inventory = villager.inventory
        cfg = self.cfg["mining"]
        if "smelt" in self.actions and inventory.get("coal", 0) > 0 \
                and (inventory.get("copper_ore", 0) > 0 or inventory.get("iron_ore", 0) > 0):
            if villager.zone != "village":
                return "go:village"
            if self.place != "square":
                return "go:square"
            if not self.near_fire:
                if inventory.get("sticks", 0) >= self.cfg["fire"]["sticks"]:
                    return "make_fire"
                return self.gather_action("sticks")
            return "smelt"
        if "burn_charcoal" in self.actions and inventory.get("coal", 0) < 2 \
                and (inventory.get("wood", 0) >= cfg["charcoal_wood"]
                     or inventory.get("driftwood", 0) >= cfg["charcoal_driftwood"]):
            if villager.zone != "village":
                return "go:village"
            if self.place != "square":
                return "go:square"
            if not self.near_fire:
                if inventory.get("sticks", 0) >= self.cfg["fire"]["sticks"]:
                    return "make_fire"
                return self.gather_action("sticks")
            return "burn_charcoal"
        if "forge_pickaxe" in self.actions:
            tier = self._next_pickaxe()
            if tier and all(inventory.get(item, 0) >= count
                            for item, count in PICKAXE_TIERS[tier]["ingredients"].items()):
                if villager.zone != "village":
                    return "go:village"
                return "forge_pickaxe" if self.place == "square" else "go:square"
        if "mine" in self.actions and villager.pickaxe and not self.is_night and villager.energy > 30:
            vein = self._reachable_vein()
            if vein:
                if villager.zone != "forest":
                    return "go:forest"
                if self.place != "cave":
                    return "go:cave"
                if vein["light"] and not self.near_fire:
                    if inventory.get("sticks", 0) >= self.cfg["fire"]["sticks"]:
                        return "make_fire"
                    return self.gather_action("sticks")
                return "mine"
        return None

    def _shelter_lead_died(self, villager: Villager) -> None:
        project = self.shelter_project
        if not project or project["lead"] != villager.name:
            return
        successor = self._villager_named(self.leader) or next(
            (r for r in self._relatives(villager) if r.alive), None)
        if successor:
            project["lead"] = successor.name
            self._remember(f"{successor.name} takes over the {project['name']} project")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "shelter_lead_transferred", "to": successor.name})
        else:
            self.shelter_project = None
            self._remember(f"the {project['name']} project was lost")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "shelter_project_lost"})

    def _load_mine_crew(self, crew: dict | None) -> dict | None:
        """Normalize a saved crew: drop it when its lead is gone, keep only the living."""
        if not crew or not self._villager_named(crew.get("lead", "")):
            return None
        crew["joiners"] = {name: int(day) for name, day in crew.get("joiners", {}).items()
                           if self._villager_named(name)}
        crew["helpers"] = [name for name in crew.get("helpers", [])
                           if self._villager_named(name)]
        return crew

    def _load_shelter_project(self, project: dict | None) -> dict | None:
        """Normalize a saved project: drop it when its variant or lead is gone."""
        if not project or project.get("variant") not in SHELTER_BY_ID:
            return None
        if not any(v.name == project.get("lead") and v.alive for v in self.villagers):
            return None
        project["helpers"] = [name for name in project.get("helpers", [])
                              if any(v.name == name and v.alive for v in self.villagers)]
        project["need"] = {item: count for item, count in project.get("need", {}).items()
                           if count > 0}
        project.setdefault("phase", "gather")
        project.setdefault("progress_min", 0)
        project.setdefault("total_min", SHELTER_BY_ID[project["variant"]]["build_hours"] * 60)
        anchor = project.get("anchor")
        if isinstance(anchor, (list, tuple)) and len(anchor) == 2:
            anchor = tuple(anchor)
            if anchor == TOTEM_CELL or self._drawn_template_at(anchor) == "no_build":
                # A site saved before anchors were resolved off the totem or out
                # of a no-build zone: relocate it to the first claimable cell.
                cell = self._claimable_cell(anchor, "shelter_cell",
                                           SHELTER_BY_ID[project["variant"]])
                if cell is not None:
                    project["anchor"] = list(cell)
        return project

    def gather_action(self, item: str) -> str | None:
        """Action that can yield more of item, or None when it is out of reach."""
        if item == "wood":  # wood is harvested, not a collectable material
            return "chop" if self.villager.zone == "forest" else "go:forest"
        keys = [key for key in self.resources if material_item(key) == item]
        # Stay in the zone that has the item. Choosing whichever zone came first
        # in the dict made the villager walk to the forest for village herbs and
        # straight back, forever, since herbs exist in every zone.
        local = [key for key in keys if key.split(".", 1)[0] == self.villager.zone]
        for key in local or keys:
            zone = key.split(".", 1)[0]
            proposal_id = f"material_{zone}_{key.split('.', 1)[1]}"
            if proposal_id in self.dismissed:  # never walk to a rejected patch
                continue
            if zone != self.villager.zone:
                return f"go:{zone}"
            place = self.resource_place(key)
            if place and place != self.place:
                return f"go:{place}"
            if any(key == approved for approved, _ in self.materials.get(zone, [])):
                return "collect"
            if proposal_id not in self.pending:
                return "explore"
        return None

    # ---- hunting ----------------------------------------------------
    def _hunt_ready(self, method_id: str) -> bool:
        """A method is usable with its tool equipped and its materials carried."""
        method = HUNT_METHODS.get(method_id)
        if not method:
            return False
        if method["tool"] and not getattr(self.villager, method["tool"]):
            return False
        return all(self._held(item) >= count for item, count in method["spends"].items())

    def _hunt_method(self) -> str:
        """The best ready method, the spear first: richer yield and XP."""
        for method_id in reversed(HUNT_ORDER):
            if self._hunt_ready(method_id):
                return method_id
        return "spear"

    def _hunt_chance(self, method_id: str) -> float:
        method = HUNT_METHODS[method_id]
        return min(MAX_HUNT_CHANCE,
                   method["base"] + method["per_level"] * self.villager.skill_level("hunting"))

    def _tool_action(self, tool: str) -> str | None:
        """Craft a missing tool, or gather what it still needs."""
        recipe = self.recipes.get(tool)
        if not recipe:
            return None
        if self._affordable(recipe):
            return "craft" if self.villager.zone == "village" else "go:village"
        for item, count in recipe["ingredients"].items():
            if self._held(item) < count:
                gather = self.gather_action(item)
                if gather:
                    return gather
        return None

    # ---- medicine ---------------------------------------------------
    def remedy_ready(self, remedy_id: str) -> bool:
        """Brewable when the herbalism level is reached and the ingredients are carried."""
        remedy = REMEDIES[remedy_id]
        if remedy.get("fire") and not self.near_fire:
            return False
        return (self.villager.skill_level("herbalism") >= remedy["herbalism"]
                and self._affordable(remedy))

    def brew_target(self) -> str | None:
        """The highest-tier remedy brewable right now, or None."""
        for remedy_id in reversed(REMEDY_ORDER):
            if self.remedy_ready(remedy_id):
                return remedy_id
        return None

    def carried_remedy(self) -> str | None:
        """The strongest remedy in the inventory, or None."""
        for remedy_id in reversed(REMEDY_ORDER):
            if self._held(remedy_id) > 0:
                return remedy_id
        return None

    def cook_allowed(self, recipe_id: str) -> bool:
        """Cooking needs the cooking skill, except for the simplest preparations."""
        return recipe_id in SIMPLE_COOKS or skill_unlocked(self.villager.skills, "cooking")

    # ---- learning ---------------------------------------------------
    def action_known(self, action: str) -> bool:
        """An action is usable when it is basic or was learned and approved."""
        return action not in LEARNABLE_ACTIONS or action in self.actions

    def skill_ready(self, skill: str) -> bool:
        """A skill gains XP when the tree unlocks it and it was approved (roots need no approval)."""
        if not skill_unlocked(self.villager.skills, skill):
            return False
        return SKILL_TREE.get(skill, (None, 0))[0] is None or skill in self.approved_skills

    def learn_action(self, action: str) -> str:
        """Route to learning an action: reach its place and explore, or experiment."""
        skill, level, place = LEARNABLE_ACTIONS[action]
        if not skill_unlocked(self.villager.skills, skill) \
                or level_for(self.villager.skills.get(skill, 0)) < level:
            return "rest"
        if f"action_{action}" in self.pending or f"action_{action}" in self.dismissed:
            return self._basic_work()
        if place and place != self.place:
            return f"go:{place}"
        return "explore" if place else "experiment"

    def _basic_work(self) -> str:
        """Productive fallback while a learned action waits for approval."""
        if self.villager.zone == "forest":
            return "gather"
        if self._material_candidates(self.villager.zone):
            return "collect"
        return "rest"

    def _propose_action(self, action: str) -> bool:
        """Offer a learnable action once; returns whether it was proposed."""
        proposal_id = f"action_{action}"
        skill, level, _ = LEARNABLE_ACTIONS[action]
        # Fertilizer is only discoverable once there is spoiled food to try it with.
        if action == "fertilize" and self._held(SPOILED_ITEM) <= 0:
            return False
        if (action in self.actions or proposal_id in self.pending or proposal_id in self.dismissed
                or not skill_unlocked(self.villager.skills, skill)
                or level_for(self.villager.skills.get(skill, 0)) < level):
            return False
        self._propose(proposal_id, {"name": action, "kind": "action", "action": action,
                                    "detail": f"learned by practice ({skill})"})
        self._remember(f"discovered how to {action}")
        self._append_log({"day": self.day, "clock": self.clock,
                          "event": "action_proposed", "action": action})
        return True

    def _propose_skill(self, skill: str) -> bool:
        """Offer a tree-unlocked skill once; roots never need approval."""
        proposal_id = f"skill_{skill}"
        if (SKILL_TREE.get(skill, (None, 0))[0] is None or skill in self.approved_skills
                or proposal_id in self.pending or proposal_id in self.dismissed
                or not skill_unlocked(self.villager.skills, skill)):
            return False
        self._propose(proposal_id, {"name": skill, "kind": "skill", "skill": skill,
                                    "detail": "a new skill to practice"})
        self._remember(f"discovered the {skill} skill")
        self._append_log({"day": self.day, "clock": self.clock,
                          "event": "skill_proposed", "skill": skill})
        return True

    def _experiment_fallback(self) -> tuple[int, str, float] | None:
        """Offer a new shelter, action or skill when no recipe can be derived."""
        if self._propose_shelter():
            return 60, "experiment", -5
        for action_id in LEARNABLE_ACTIONS:
            if self._propose_action(action_id):
                return 60, "experiment", -5
        for skill in SKILLS:
            if self._propose_skill(skill):
                return 60, "experiment", -5
        return None

    # ---- skills -----------------------------------------------------
    def _gain_skill(self, skill: str, base: float) -> None:
        villager = self.villager
        if not skill_unlocked(villager.skills, skill):
            return
        if not self.skill_ready(skill):
            self._propose_skill(skill)
            return
        villager.skills.setdefault(skill, 0.0)
        before = villager.skill_level(skill)
        base *= self.survival_xp_multiplier()
        villager.skills[skill] += base * villager.trait_effect("skill", skill) / (1 + before)
        after = villager.skill_level(skill)
        if after > before:
            self._level_up(skill, after)

    def _gain_strength(self, base: float) -> None:
        villager = self.villager
        before = villager.strength_level()
        villager.strength += base * villager.trait_effect("strength") / (1 + before)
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
        self.fires = [fire for fire in self.fires if fire["until"] > self.time_min]
        self._tree_shade_cache = {}
        day_before = self.day
        for villager in self.villagers:
            villager.age_days += minutes / MINUTES_PER_DAY
        tailings_slow = 1.0 - self.cfg["mining"]["tailings_slow"] * self._tailings_share()
        forest_places = set(PLACES["forest"])
        for resource in self.resources.values():
            if resource["regrow_per_day"]:
                slow = tailings_slow if resource.get("place") in forest_places else 1.0
                grown = resource["regrow_per_day"] * slow * minutes / MINUTES_PER_DAY
                resource["amount"] = min(resource["cap"], resource["amount"] + grown)
        # The rain barrel is filled by the weather, not by a daily regrow rate.
        if self.weather == "rain" and "village.rainwater" in self.resources:
            rain = self.resources["village.rainwater"]
            rain["amount"] = min(
                rain["cap"], rain["amount"] + self.cfg["water"]["rain_capture_per_hour"] * hours)
        temperature = self.temperature_c
        # Tick a snapshot: a villager spawned below must not be decayed for time it missed.
        for villager in [v for v in self.villagers if v.alive]:
            self._advance_villager(villager, minutes, hours, temperature)
        self.time_min += minutes
        # An action can span a day boundary: drift every crossed day for the whole roster.
        while day_before < self.day:
            day_before += 1
            for villager in self.villagers:
                if villager.alive:
                    self._drift_dna_day(villager, day_before)
        self._spawn_for_new_month()

    def _advance_villager(self, villager: Villager, minutes: int, hours: float,
                          temperature: float) -> None:
        needs = self.cfg["needs"]
        climate = self.cfg["climate"]
        place = villager.place or DEFAULT_PLACE.get(villager.zone, "")
        near_fire = self._fire_near(villager.zone, place)
        # Rain wets, shelter only slows it (a tent or cabin still leaves you wet),
        # dry weather dries. Walk the interval block by block: an action can span
        # a weather change.
        camp = villager.camp or {}
        covered = place == "shelter" or camp.get("place") == place
        variant = villager.shelter if place == "shelter" else camp.get("variant")
        shelter_multiplier = (
            climate["shelter_wet_multiplier"].get(variant, 1.0) if covered else 1.0)
        block = WEATHER_BLOCK_HOURS * MINUTES_PER_HOUR
        end = self.time_min + minutes
        t = self.time_min
        in_water = place in climate["water_cooling"]
        wet_multiplier = climate["water_wet_multiplier"] if in_water else 1.0
        while t < end:
            step = min(end - t, block - t % block)
            block_hours = step / MINUTES_PER_HOUR
            weather = weather_at(t // MINUTES_PER_DAY + 1, (t % MINUTES_PER_DAY) // MINUTES_PER_HOUR)
            if near_fire:
                villager.wetness = max(
                    0.0, villager.wetness - self.cfg["fire"]["dry_per_hour"] * block_hours)
            elif weather == "rain":
                villager.wetness = min(
                    100.0, villager.wetness + climate["rain_wet_per_hour"] * shelter_multiplier
                    * wet_multiplier * block_hours)
            else:
                villager.wetness = max(
                    0.0, villager.wetness - climate["dry_per_hour"] / wet_multiplier * block_hours)
            t += step
        if villager.wetness >= WET_THRESHOLD and not near_fire:
            villager.energy = max(
                0.0, villager.energy - climate["wet_energy_per_hour"] * wet_multiplier * hours)
        villager.hunger = max(0.0, villager.hunger - needs["hunger_per_hour"] * hours)
        in_water = place in climate["water_cooling"]
        felt = (temperature - self.shade_cooling(villager)
                - climate["water_cooling"].get(place, 0.0)
                - climate["weather_cooling"].get(self.weather, 0.0))
        thirst_rate = needs["thirst_per_hour"] * (
            climate["heat_thirst_multiplier"] if felt >= climate["heat_c"] else 1.0
        ) * villager.trait_effect("thirst")
        villager.thirst = max(0.0, villager.thirst - thirst_rate * hours)
        if temperature <= climate["cold_c"] and not near_fire:
            cold_multiplier = climate["water_cold_multiplier"] if in_water else 1.0
            villager.energy = max(
                0.0, villager.energy - climate["cold_energy_per_hour"] * cold_multiplier * hours)
        resistance = villager.trait_effect("health_loss")
        healing = self.cfg["healing"]
        cold = temperature <= climate["cold_c"]
        if near_fire and (cold or villager.wetness >= WET_THRESHOLD):
            villager.health = clamp(villager.health + healing["warmth_hour"] * hours)
        if (villager.sickness <= 0 and villager.hunger >= healing["convalescence_need"]
                and villager.thirst >= healing["convalescence_need"] and not cold
                and villager.wetness < WET_THRESHOLD):
            villager.health = clamp(villager.health + healing["convalescence_hour"] * hours)
        if villager.hunger <= 0:
            villager.health -= needs["starve_health_per_hour"] * hours * resistance
        if villager.thirst <= 0:
            villager.health -= needs["thirst_health_per_hour"] * hours * resistance
        if villager.energy <= 0:
            villager.health -= needs["exhausted_health_per_hour"] * hours * resistance
        if villager.sickness > 0:
            damage = villager.sickness * needs["sickness_health_per_hour"] * hours * resistance
            villager.health -= damage
            villager.sickness_damage += damage
            villager.sickness = max(
                0.0, villager.sickness - needs["sickness_recovery_per_hour"] * hours
                * villager.trait_effect("sickness_recovery"))
            if villager.sickness <= 0:  # rebound a small share of the health it cost
                villager.health += villager.sickness_damage * healing["rebound_share"]
                villager.sickness_damage = 0.0
        if villager.fire_zone and self.time_min + minutes >= villager.fire_until:
            villager.fire_zone = ""
        self._wear_shelter(villager, hours)
        self._spoil(villager, hours)
        if villager.health <= 0:
            villager.health = 0.0
            villager.alive = False

    def _wear_shelter(self, villager: Villager, hours: float) -> None:
        """Shelters wear with exposure; at zero the shelter collapses."""
        if not villager.shelter:
            return
        cap = SHELTER_DURABILITY.get(villager.shelter, 1)
        left = villager.durability.get("shelter", cap) \
            - self.cfg["wear"]["shelter_per_day"] * hours / 24
        if left > 0:
            villager.durability["shelter"] = left
            return
        tier = villager.shelter
        villager.durability.pop("shelter", None)
        villager.shelter = None
        # The household shares one cell: when the shelter collapses, nobody
        # keeps a shelter cell (a stale cell draws a shelter that is gone).
        cell = villager.shelter_cell
        for other in self.villagers:
            if cell is not None and other.shelter_cell == cell:
                other.shelter_cell = None
        if villager.place == "shelter":
            villager.place = "square"
        self._remember(f"the {tier} shelter collapsed")
        self._append_log({"day": self.day, "clock": self.clock,
                          "event": "shelter_collapsed", "shelter": tier})

    def _spoil(self, villager: Villager, hours: float) -> None:
        """Perishables lose freshness; a spoiled stack becomes spoiled food."""
        spoiled = []
        for item, life in SPOIL_HOURS.items():
            count = villager.inventory.get(item, 0)
            if count <= 0:
                villager.freshness.pop(item, None)
                continue
            fresh = villager.freshness.get(item, 100.0) - 100.0 * hours / life
            if fresh <= 0:
                spoiled.append((item, count))
                villager.freshness.pop(item, None)
            else:
                villager.freshness[item] = fresh
        for item, count in spoiled:  # applied after the loop: the dict cannot change while iterated
            villager.inventory[item] = 0
            villager.inventory[SPOILED_ITEM] = villager.inventory.get(SPOILED_ITEM, 0) + count
            self._remember(f"the {item} spoiled")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "spoiled", "item": item, "count": count})

    # ---- rescue -----------------------------------------------------
    def rescue_target(self) -> Villager | None:
        """The living villager most in danger, if one needs rescue and is reachable."""
        cfg = self.cfg["rescue"]
        rescuer = self.villager
        best, best_score = None, 0.0
        for other in self.villagers:
            if other is rescuer or not other.alive:
                continue
            place = other.place or DEFAULT_PLACE.get(other.zone, "")
            score = 0.0
            if place == "sea" and not other.boat:
                # Trapped or drowning offshore: only a rescuer with a boat can reach them.
                if not self._has_boat(rescuer):
                    continue
                score = 40.0
            if other.health <= cfg["danger_health"]:
                score = max(score, 30.0 - other.health)
            if other.sickness >= cfg["danger_sickness"]:
                score = max(score, other.sickness / 2)
            if other.energy <= cfg["danger_energy"]:
                score = max(score, 10.0)
            # Starving or parched villagers are in danger too: each critical
            # need is weighted by how far it has dropped below its gate.
            if other.hunger <= cfg["danger_hunger"]:
                score = max(score, 10.0 + cfg["danger_hunger"] - other.hunger)
            if other.thirst <= cfg["danger_thirst"]:
                score = max(score, 10.0 + cfg["danger_thirst"] - other.thirst)
            if score > best_score:
                best, best_score = other, score
        return best

    def _rescue(self) -> tuple[int, str, float]:
        """Help a villager in danger (or free a trapped animal), with real effects."""
        cfg = self.cfg["rescue"]
        rescuer = self.villager
        target = self.rescue_target()
        if target is None:
            if rescuer.zone != "forest":
                return self._resolve("rest")
            self._gain("wild_food", cfg["animal_food"])
            self._gain_skill("herbalism", cfg["xp"])
            self._nudge_dna(rescuer, "sociability", cfg["dna"])
            self._remember("rescued a trapped animal")
            self.unlock_achievement("Rescuer", "saved a living thing")
            self._append_log({"day": self.day, "clock": self.clock, "event": "rescue",
                              "kind": "animal", "rescuer": rescuer.name,
                              "detail": "freed a trapped animal"})
            return cfg["minutes"], "rescue:animal", -cfg["energy"]
        place = target.place or DEFAULT_PLACE.get(target.zone, "")
        if place != self.place:
            return self._resolve(f"go:{place}")
        kind = ("drowning" if place == "sea"
                else "sick" if target.sickness > 0 else "injured")
        target.health = clamp(target.health + cfg["health"])
        target.energy = clamp(target.energy + cfg["energy_give"])
        target.sickness = max(0.0, target.sickness - cfg["sickness"])
        target.raw_streak = 0
        target.plant_streak = 0
        if place == "sea":
            target.zone = "coast"
            target.place = "shore"
        self._gain_skill("leadership", cfg["xp"])
        self._gain_skill("herbalism", cfg["xp"])
        self._nudge_dna(rescuer, "sociability", cfg["dna"])
        self._remember(f"rescued {target.name}")
        self.unlock_achievement("Rescuer", "saved another villager")
        self._append_log({"day": self.day, "clock": self.clock, "event": "rescue",
                          "kind": kind, "rescuer": rescuer.name, "villager": target.name,
                          "detail": f"rescued {target.name}",
                          "health": round(target.health, 1)})
        return cfg["minutes"], f"rescue:{kind}:{target.name}", -cfg["energy"]

    # ---- actions ----------------------------------------------------
    def _walk_minutes(self, start: str, end: str) -> int:
        return self._place_walk_minutes(DEFAULT_PLACE.get(start, "square"),
                                        DEFAULT_PLACE.get(end, "square"))

    def _nearest_night_shelter(self) -> str | None:
        """Nearest place to sleep at night when away from home: a camp or the house.

        Only an accessible place that is not the current one is offered, so the
        walk can never fall back to a rest and re-enter the sleep route. A place
        whose walk does not fit in the rest of the night, or a villager too
        tired to walk, gets None and sleeps where it stands.
        """
        camp = self.villager.camp
        options = []
        if camp and camp.get("place") and self._place_accessible(camp["place"]):
            options.append(camp["place"])
        if self.villager.shelter:
            options.append("shelter")
        options = [place for place in options if place != self.place]
        if not options:
            return None
        target = min(options, key=lambda place: self._place_walk_minutes(self.place, place))
        zone = PLACE_ZONE.get(target, self.villager.zone)
        walk = (0 if zone == self.villager.zone
                else self._walk_minutes(self.villager.zone, zone))
        walk += self._place_walk_minutes(self.place, target)
        if walk + 5 >= self._minutes_to_morning() or self.villager.energy <= 10:
            return None
        return target

    def _shelter_sickness_relief(self, minutes: int) -> None:
        """Extra sickness recovery while resting or sleeping under a shelter.

        It is a small addition to the time-based recovery, scaled by the
        shelter tier (camps count), so other remedies stay the effective cure.
        """
        villager = self.villager
        variant = self.shelter_variant
        rates = self.cfg["needs"].get("shelter_sickness_hour") or ()
        if variant is None or not rates or villager.sickness <= 0:
            return
        rate = rates[max(0, min(shelter_tier(variant), len(rates) - 1))]
        villager.sickness = max(0.0, villager.sickness - rate * minutes / 60)
        if villager.sickness <= 0:  # mirror the time-based rebound
            villager.health = clamp(
                villager.health + villager.sickness_damage * self.cfg["healing"]["rebound_share"])
            villager.sickness_damage = 0.0

    def _resolve(self, action: str) -> tuple[int, str, float]:
        """Run the action, mutate state, return (minutes, performed, energy delta)."""
        villager = self.villager
        energy_cfg = self.cfg["energy"]
        # Night has one rest action: rest and nap both become sleep, which
        # walks a village villager into its shelter first.
        if action in ("rest", "nap") and self.is_night:
            action = "sleep"

        if action.startswith(("go:", "run:")):
            running = action.startswith("run:")
            target = action.split(":", 1)[1]
            if target in PLACE_ZONE:
                zone = PLACE_ZONE[target]
                if zone != villager.zone:
                    return self._resolve(f"{'run' if running else 'go'}:{zone}")
                if target == self.place or not self._place_accessible(target):
                    return self._resolve("rest")
                minutes = self._place_walk_minutes(self.place, target)
                if target != "sea":  # the boat carries the cart, no drag at sea
                    minutes = max(1, round(minutes * self._cart_drag()))
                    self._wear_tool("cart")
                if running:
                    minutes = max(1, round(minutes * WALK_SPEED / RUN_SPEED))
                villager.place = target
                self.visited_places.add(target)
                rate = energy_cfg["run"] if running else energy_cfg["walk"]
                return minutes, action, -rate * minutes / 60
            zone = target
            if zone == villager.zone or zone not in PLACES:
                return self._resolve("rest")
            multiplier = {
                "rain": self.cfg["climate"]["rain_walk_multiplier"],
                "fog": self.cfg["climate"]["fog_walk_multiplier"],
            }.get(self.weather, 1.0)
            if villager.wetness >= WET_THRESHOLD:
                multiplier *= self.cfg["climate"]["wet_walk_multiplier"]
            minutes = max(1, round(self._walk_minutes(villager.zone, zone) * multiplier
                                   * villager.trait_effect("walk") * self._cart_drag()))
            if running:
                minutes = max(1, round(minutes * WALK_SPEED / RUN_SPEED))
            villager.zone = zone
            villager.place = DEFAULT_PLACE[zone]
            self.visited_places.add(villager.place)
            self._wear_tool("cart")
            load = villager.carried_weight() / villager.carry_capacity()
            rate = energy_cfg["run"] if running else energy_cfg["walk"]
            cost = rate * minutes / 60 * (1 + load)
            return minutes, action, -cost

        if action.startswith("gather:"):
            return self._resolve_gathering(action.split(":", 1)[1])

        if action == "rescue":
            return self._rescue()

        if action == "vote":
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
            return self._hold_vote()

        if action == "mine":
            return self._mine()
        if action == "burn_charcoal":
            return self._burn_charcoal()
        if action == "smelt":
            return self._smelt()
        if action == "forge_pickaxe":
            return self._forge_pickaxe()
        if action == "cure":
            return self._cure()
        if action == "smoke":
            return self._smoke()

        if action == "drink":
            water_cfg = self.cfg["water"]
            if self._held("clean_water") > 0:
                self._spend("clean_water")
                villager.thirst = 100.0
                return water_cfg["drink_minutes"], "drink", 0.0
            if self._held("water") > 0:
                self._spend("water")
                villager.thirst = 100.0
                self._dirty_water(self._stream_sickness())
                return water_cfg["drink_minutes"], "drink:raw", 0.0
            if self._held("salt_water") > 0:
                self._spend("salt_water")
                self._drink_salt()
                return water_cfg["drink_minutes"], "drink:sea", 0.0
            source = self._water_source()
            if not source:
                return self._resolve("go:village")
            if source == WELL_SOURCE:
                villager.thirst = 100.0
                return water_cfg["drink_minutes"], "drink:well", 0.0
            if not self._here(source):
                return self._resolve(f"go:{self.resource_place(source)}")
            if WATER_SOURCES[source][0] == "salt":
                self._drink_salt()
                return water_cfg["drink_minutes"], "drink:sea", 0.0
            self.take(source, 1.0)
            villager.thirst = 100.0
            if WATER_SOURCES[source][0] == "raw":
                self._dirty_water(self._stream_sickness())
            return water_cfg["drink_minutes"], "drink", 0.0

        if action == "fill":
            source = self._water_source()
            if not source:
                return self._resolve("go:village")
            if source == WELL_SOURCE:
                if self._gain("clean_water", int(self.cfg["water"]["carry_amount"])) <= 0:
                    # No carry space: drink at the well instead of resting forever.
                    return self._resolve("drink")
                return self.cfg["water"]["fill_minutes"], "fill:well", -energy_cfg["fill"]
            if not self._here(source):
                return self._resolve(f"go:{self.resource_place(source)}")
            item = WATER_ITEM[WATER_SOURCES[source][0]]
            got = int(self.take(source, min(self.cfg["water"]["carry_amount"], self._free_capacity(item))))
            if got <= 0:
                # No carry space: drink at the source instead of resting forever.
                return self._resolve("drink")
            self._gain(item, got)
            return self.cfg["water"]["fill_minutes"], "fill", -energy_cfg["fill"]

        if action == "boil":
            water_cfg = self.cfg["water"]
            if not self.near_fire or self._held("sticks") < water_cfg["boil_sticks"]:
                return self._resolve("rest")
            for item in ("water", "salt_water"):
                if self._held(item) > 0:
                    self._spend(item)
                    self._spend("sticks", water_cfg["boil_sticks"])
                    self._gain("clean_water", 1)
                    return water_cfg["boil_minutes"], "boil", -energy_cfg["boil"]
            return self._resolve("rest")

        if action == "eat":
            if self._held("meal") > 0:
                self._spend("meal")
                villager.hunger = clamp(villager.hunger + MEAL_HUNGER)
                villager.health = clamp(villager.health + self.cfg["healing"]["meal"])
                villager.raw_streak = 0
                villager.plant_streak = 0
                return 10, "eat", energy_cfg["meal"] / 60 * 10
            if self._held("fruit") > 0:
                self._raw_bite("fruit", "plant_streak", "plant_sick_after", PLANT_HUNGER)
                self._gain("seeds", 1)
                return 10, "eat:fruit", energy_cfg["meal"] / 60 * 10
            for item in PRESERVED_ITEMS:  # preserved: safe to eat raw, no sickness streak
                if self._held(item) > 0:
                    self._spend(item)
                    villager.hunger = clamp(villager.hunger + RAW_HUNGER)
                    return 10, "eat", energy_cfg["meal"] / 60 * 10
            for item in ("meat", "fish"):
                if self._held(item) > 0:
                    self._raw_bite(item, "raw_streak", "raw_sick_after", RAW_HUNGER)
                    return 10, "eat", energy_cfg["meal"] / 60 * 10
            for item in ("wild_food", "crop"):
                if self._held(item) > 0:
                    self._raw_bite(item, "plant_streak", "plant_sick_after", PLANT_HUNGER)
                    return 10, "eat", energy_cfg["meal"] / 60 * 10
            if self._held(SPOILED_ITEM) > 0:
                self._spend(SPOILED_ITEM)
                villager.hunger = clamp(villager.hunger + RAW_HUNGER / 2)
                was_sick = villager.sickness > 0
                villager.sickness = max(villager.sickness, self.cfg["needs"]["spoiled_sickness_gain"])
                self._remember("felt sick after eating spoiled food")
                self._sick_event(was_sick, "eating spoiled food")
                return 10, "eat:spoiled", energy_cfg["meal"] / 60 * 10
            return self._resolve("rest")

        if action == "sleep":
            if not self.is_night:
                return self._resolve("nap")
            if villager.zone == "village" and villager.shelter and self.place != "shelter":
                return self._resolve("go:shelter")
            if not self.sheltered:
                target = self._nearest_night_shelter()
                if target:
                    return self._resolve(f"go:{target}")
            minutes = min(self._minutes_to_morning(), 60)
            variant = self.shelter_variant
            rates = energy_cfg["sleep_shelter_hour"]
            rate = rates.get(variant, energy_cfg["sleep_hour"]) if variant \
                else energy_cfg["sleep_hour"]
            healing = self.cfg["healing"]
            sleep_heal = healing["sleep_shelter_hour"].get(variant, healing["sleep_hour"]) \
                if variant else healing["sleep_hour"]
            villager.health = clamp(villager.health + sleep_heal * minutes / 60)
            self._shelter_sickness_relief(minutes)
            if variant is None:  # mosquitoes find anyone sleeping in the open
                was_sick = villager.sickness > 0
                villager.sickness += self.cfg["needs"]["mosquito_sickness_hour"] * minutes / 60
                self._sick_event(was_sick, "mosquito bites")
            return minutes, "sleep", rate * minutes / 60 * villager.trait_effect("energy")

        if action == "nap":
            return 60, "nap", energy_cfg["nap_hour"] * villager.trait_effect("energy")

        if action == "rest":
            villager.health = clamp(villager.health + self.cfg["healing"]["rest_hour"])
            self._shelter_sickness_relief(60)
            return 60, "rest", energy_cfg["rest_hour"] * villager.trait_effect("energy")

        if action == "make_fire":
            fire = self.cfg["fire"]
            if (self.place == "sea" or self._on_water()
                    or self._held("sticks") < fire["sticks"]):
                return self._resolve("rest")
            self._spend("sticks", fire["sticks"])
            villager.fire_zone = villager.zone
            villager.fire_place = self.place
            villager.fire_until = self.time_min + fire["minutes"]
            self._add_fire(villager.zone, self.place, fire["minutes"])
            self._gain_skill("firemaking", fire["skill_xp"])
            self._remember("made a fire")
            return 30, "make_fire", -energy_cfg["make_fire"]

        if action == "light_bonfire":
            fire = self.cfg["fire"]
            if (not self._near_bonfire() or self.near_fire or self.place == "sea"
                    or self._on_water()
                    or self._held("sticks") < fire["sticks"]):
                return self._resolve("rest")
            self._spend("sticks", fire["sticks"])
            villager.fire_zone = villager.zone
            villager.fire_place = self.place
            villager.fire_until = self.time_min + fire["bonfire_minutes"]
            self._add_fire(villager.zone, self.place, fire["bonfire_minutes"])
            self._gain_skill("firemaking", fire["skill_xp"])
            self._remember("lit the bonfire")
            return 30, "light_bonfire", -energy_cfg["make_fire"]

        if action == "gather_fire":
            if not self.near_fire:
                return self._resolve("rest")
            if self.is_night:
                villager.gathered_night = self.day
            self._remember("gathered by the fire")
            return self.cfg["fire"]["gather_minutes"], "gather_fire", \
                self.cfg["fire"]["gather_energy"]

        if action == "chop":
            if villager.zone != "forest":
                return self._resolve("go:forest")
            if self.place != "clearing":
                return self._resolve("go:clearing")
            wood = self.take("forest.wood",
                             min(7.0 if villager.axe else 5.0, self._free_capacity("wood")))
            if wood <= 0:
                return self._resolve("rest")
            villager.inventory["wood"] += int(wood)
            self._wear_tool("axe")
            self._gain_strength(4)
            self._gain_skill("building", 1)
            self._gain_skill("engineering", 1)
            return 60, "chop", -energy_cfg["chop"]

        if action == "gather":
            if villager.zone != "forest":
                return self._resolve("go:forest")
            if self.place != "clearing":
                return self._resolve("go:clearing")
            food = self.take("forest.wild_food",
                             min(3.0 * villager.trait_effect("yield"), self._free_capacity("wild_food")))
            if food <= 0:
                return self._resolve("rest")
            self._gain("wild_food", int(food))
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
            collected = []
            herbs = False
            for key, item in materials:
                if key not in self.resources:
                    continue
                got = int(self.take(key, min(2.0 * villager.trait_effect("yield"),
                                            self._free_capacity(item))))
                if got > 0:
                    self._gain(item, got)
                    if item not in collected:
                        collected.append(item)
                    herbs = herbs or item == "herbs"
            if not collected:
                return self._resolve("rest")
            self._gain_skill("foraging", 2)
            if herbs:
                self._gain_skill("herbalism", self.cfg["medicine"]["collect_xp"])
            return 30, "collect:" + "+".join(collected), -2

        if action == "hunt" or action.startswith("hunt:"):
            method_id = action.split(":", 1)[1] if ":" in action else self._hunt_method()
            if method_id not in HUNT_METHODS or not self._hunt_ready(method_id):
                return self._resolve("rest")
            method = HUNT_METHODS[method_id]
            if villager.zone != "forest":
                return self._resolve("go:forest")
            if self.place != "trail":
                return self._resolve("go:trail")
            for item, count in method["spends"].items():
                self._spend(item, count)
            if method["tool"]:
                self._wear_tool(method["tool"])
            if self.rng.random() < self._hunt_chance(method_id):
                self._gain("meat", max(1, int(method["yield"] * villager.trait_effect("yield"))))
                self._gain_skill("hunting", method["xp"])
                self._gain_strength(2)
            else:
                self._gain_skill("hunting", max(1, method["xp"] // 2))
            return method["minutes"], f"hunt:{method_id}", -method["energy"]

        if action == "fish":
            if not (self._has_boat(villager) and villager.fishing_rod):
                return self._resolve("rest")
            depth = self._fish_depth()
            if depth <= 0:
                # Walk toward the water and let the next tick fish: a zone hop
                # lands on the zone's default place, not necessarily the target.
                target = self._best_fish_place()
                zone = PLACE_ZONE.get(target)
                if zone and villager.zone != zone:
                    return self._resolve(f"go:{zone}")
                return self._resolve(f"go:{target}")
            caught = self.take("coast.fish",
                               min(depth * villager.trait_effect("yield"), self._free_capacity("fish")))
            if caught <= 0:
                return self._resolve("rest")
            self._gain("fish", max(1, int(caught)))
            self._wear_tool("boat")
            self._wear_tool("fishing_rod")
            self._gain_skill("fishing", 3)
            return 60, "fish", -energy_cfg["fish"]

        if action == "farm":
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
            crops = self.resources["village.crops"]
            before = crops["amount"]
            planted = False
            if crops["amount"] >= 5 and self._free_capacity("crop") >= 5:
                crops["amount"] -= 5
                self._gain("crop", 5)
            elif self._held("seeds") > 0:
                self._spend("seeds")
                crops["amount"] = min(crops["cap"], crops["amount"] + 3)
                planted = crops["amount"] > before
            elif self._held("grain") > 0:
                self._spend("grain")
                crops["amount"] = min(crops["cap"], crops["amount"] + 4)
                planted = crops["amount"] > before
            else:
                crops["amount"] = min(crops["cap"], crops["amount"] + 2)
                planted = crops["amount"] > before
            if planted and villager.farm_cell is None:
                self._claim_object_cell(villager, "farm_cell")
            self._gain_skill("farming", 3)
            return 60, "farm", -energy_cfg["farm"]

        if action == "fertilize":
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
            if self._held(SPOILED_ITEM) <= 0:
                return self._resolve("rest")
            self._spend(SPOILED_ITEM)
            crops = self.resources["village.crops"]
            crops["amount"] = min(crops["cap"], crops["amount"] + 4)
            self._gain_skill("farming", 4)
            self._remember("used spoiled food as fertilizer")
            return 30, "fertilize", -energy_cfg["farm"]

        if action == "drop":
            if self._held(SPOILED_ITEM) <= 0:
                return self._resolve("rest")
            self._spend(SPOILED_ITEM)
            self._remember("tossed spoiled food")
            return 5, "drop", 0

        if action == "craft_axe":
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
            recipe = self.recipes.get("axe")
            if villager.axe or not recipe or not self._affordable(recipe):
                return self._resolve("rest")
            self._consume(recipe)
            self._equip("axe")
            self._gain_skill("building", 3)
            self._gain_skill("engineering", 2)
            return 30, "craft_axe", -3

        if action in ("build_sled", "build_cart"):
            wheeled = action == "build_cart"
            kind = "wheeled" if wheeled else "sled"
            recipe = self.recipes.get("wheeled_cart" if wheeled else "sled")
            if not recipe or not self._affordable(recipe) \
                    or (wheeled and not villager.hammer):
                return self._resolve("rest")
            self._consume(recipe)
            villager.cart = True
            villager.cart_type = kind
            villager.durability["cart"] = CART_TYPES[kind]["durability"]
            if wheeled:
                self._wear_tool("hammer")
                self._gain_skill("building", 4)
                self._gain_skill("engineering", 3)
            else:
                self._gain_skill("building", 2)
            self._remember(f"built a {CART_TYPES[kind]['name']}")
            return (120 if wheeled else 45), action, (-8 if wheeled else -4)

        if action == "build_boat":
            if villager.zone not in ("beach", "village"):
                return self._resolve("go:beach")
            recipe = self.recipes.get("boat")
            if villager.boat or not recipe or not self._affordable(recipe):
                return self._resolve("rest")
            if build_tool("boat") and not villager.hammer:
                return self._resolve("rest")
            self._consume(recipe)
            self._equip("boat")
            if build_tool("boat"):
                self._wear_tool("hammer")
            self._gain_skill("building", 5)
            self._gain_skill("engineering", 4)
            self._remember("built a boat")
            return 180, "build_boat", -10

        if action == "build_shelter":
            camping_project = bool(self.shelter_project and self.shelter_project.get("camping"))
            at_square = villager.zone == "village" and self.place == "square"
            if self.shelter_project is None and not at_square:
                variant = self.best_camp_variant()
                if not variant:
                    if villager.zone != "village":
                        return self._resolve("go:village")
                    return self._resolve("go:square")
                anchor = PLACE_CELLS.get(self.place, PLACE_CELLS["square"])
                if self._drawn_template_at(anchor) == "no_build":
                    return self._resolve("go:square")
                self._start_shelter_project(variant, anchor=anchor, camping=True)
            elif self.shelter_project is None and at_square and not self._main_shelter_allowed():
                # No village zone known anywhere: main shelter blocked, fall
                # through to a camping crude shelter anchored at the square.
                variant = self.best_camp_variant()
                if not variant or self._drawn_template_at(PLACE_CELLS["square"]) == "no_build":
                    return self._resolve("rest")
                if not self._start_shelter_project(variant, anchor=PLACE_CELLS["square"],
                                                  camping=True):
                    return self._resolve("rest")
            elif not camping_project:
                if villager.zone != "village":
                    return self._resolve("go:village")
                if self.place != "square":
                    return self._resolve("go:square")
            if self.shelter_project is None:
                if self._drawn_template_at(PLACE_CELLS["square"]) == "no_build":
                    return self._resolve("rest")
                variant = self.best_shelter_variant()
                if not variant:
                    return self._resolve("rest")
                if not self._start_shelter_project(variant):
                    return self._resolve("rest")
            project = self.shelter_project
            if project["phase"] == "gather":
                if not self._shelter_materials_ready():
                    lead = self._villager_named(project["lead"])
                    for item, count in project["need"].items():
                        if lead and lead.inventory.get(item, 0) < count:
                            gather = self.gather_action(item)
                            if gather:
                                return self._resolve(gather)
                    return self._resolve("rest")
                lead = self._villager_named(project["lead"])
                if lead:
                    for item, count in project["need"].items():
                        lead.inventory[item] -= count
                project["phase"] = "build"
                self._append_log({"day": self.day, "clock": self.clock,
                                  "event": "shelter_materials_ready",
                                  "shelter": project["variant"]})
            if build_tool("shelter", project["tier"]) and not villager.hammer:
                # A missing hammer must not stall a ready project: go make one.
                action = self._tool_action("hammer")
                return self._resolve(action) if action else self._resolve("rest")
            work = self._project_work(villager)
            if work <= 0:
                return self._resolve("rest")
            if build_tool("shelter", project["tier"]):
                self._wear_tool("hammer")
            project["progress_min"] += work
            if project["progress_min"] >= project["total_min"]:
                variant_id = self._finish_shelter()
                return SHELTER_WORK_MINUTES, f"build_shelter:{variant_id}", -12
            return SHELTER_WORK_MINUTES, f"build_shelter:{project['variant']}", -12

        if action == "abandon_shelter":
            if not self.shelter_project:
                return self._resolve("rest")
            name = self.shelter_project["name"]
            self.shelter_project = None
            self._remember(f"abandoned the {name}")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "shelter_abandoned"})
            return 5, "abandon_shelter", -1

        if action == "repair":
            target = self.repair_target()
            if not target:
                return self._resolve("rest")
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
            tool = self.repair_tool(target)
            if tool and not getattr(villager, tool):
                return self._resolve("rest")
            cost = self.repair_cost(target)
            if not self._affordable({"ingredients": cost}):
                return self._resolve("rest")
            self._consume({"ingredients": cost})
            if tool:
                self._wear_tool(tool)
            villager.durability[target] = self.durability_max().get(target, 1)
            self._gain_skill("building", 3)
            self._gain_skill("engineering", 2)
            self._remember(f"repaired the {target}")
            return 60, f"repair:{target}", -5

        if action == "brew":
            if villager.zone != "village":
                return self._resolve("go:village")
            if self.place != "square":
                return self._resolve("go:square")
            remedy_id = self.brew_target()
            if not remedy_id:
                return self._resolve("rest")
            remedy = REMEDIES[remedy_id]
            self._consume(remedy)
            self._gain(remedy_id, 1)
            self._gain_skill("herbalism", self.cfg["medicine"]["brew_xp"])
            self._remember(f"brewed {remedy['name']}")
            return (self.cfg["medicine"]["brew_minutes"], f"brew:{remedy_id}",
                    -self.cfg["medicine"]["brew_energy"])

        if action == "treat":
            remedy_id = self.carried_remedy()
            if not remedy_id:
                return self._resolve("rest")
            remedy = REMEDIES[remedy_id]
            self._spend(remedy_id)
            villager.sickness = max(0.0, villager.sickness - remedy["cure"])
            bonus = 1 + self.cfg["healing"]["herbalism_health_per_level"] * villager.skill_level("herbalism")
            villager.health = clamp(villager.health + remedy["health"] * bonus)
            self._gain_skill("herbalism", self.cfg["medicine"]["treat_xp"])
            self._remember(f"used {remedy['name']}")
            return self.cfg["medicine"]["treat_minutes"], f"treat:{remedy_id}", 0.0

        if action == "craft":
            for recipe_id, recipe in self.recipes.items():
                if recipe.get("equipment") and getattr(villager, recipe["equipment"]):
                    continue
                if not (recipe.get("output") or recipe.get("equipment")) or not self._affordable(recipe):
                    continue
                if recipe["kind"] == "cook":
                    # Cooking needs a lit fire here; only some cooks need the skill.
                    if not (self.near_fire and self.cook_allowed(recipe_id)):
                        continue
                    # Piercing meat or fish also needs a knife or a sharp stone.
                    if self._needs_sharp(recipe) and not self._can_sharpen():
                        continue
                elif villager.zone != "village" or self.place != "square":
                    continue
                self._consume(recipe)
                if recipe["kind"] == "cook" and self._needs_sharp(recipe):
                    self._sharpen()  # a knife breaking on its last use still leaves the meal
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
                return self._experiment_fallback() or self._resolve("rest")
            chosen = sorted(self.rng.sample(items, min(3, len(items))))
            signature = set(chosen)
            known = list(self.recipes.values()) + [p for p in self.pending.values() if "ingredients" in p]
            if any(set(recipe["ingredients"]) == signature for recipe in known):
                return self._experiment_fallback() or self._resolve("rest")
            recipe_id = "recipe_" + "_".join(chosen)
            recipe = self._derive_recipe(recipe_id, chosen)
            if recipe is None:
                return self._experiment_fallback() or self._resolve("rest")
            self._propose(recipe_id, recipe)
            self._remember(f"proposed recipe {recipe['name']}")
            self._append_log({"day": self.day, "clock": self.clock,
                              "event": "recipe_proposed", "recipe": recipe_id})
            self._gain_skill("crafting", 2)
            return 60, "experiment", -5

        if action == "explore":
            for action_id, (_, _, place) in LEARNABLE_ACTIONS.items():
                if place == self.place and self._propose_action(action_id):
                    return 30, "explore", -2
            candidates = self._material_candidates(villager.zone)
            if candidates:
                proposal_id, resource, item = candidates[0]
                self._propose(proposal_id, {"name": item, "kind": "material",
                                            "zone": villager.zone, "resource": resource, "item": item})
                self._remember(f"found new material {item} in the {villager.zone}")
                self._append_log({"day": self.day, "clock": self.clock,
                                  "event": "material_proposed", "material": proposal_id})
                return 30, "explore", -2
            if self._propose_shelter():
                return 30, "explore", -2
            for skill in SKILLS:
                if self._propose_skill(skill):
                    return 30, "explore", -2
            return self._resolve("rest")

        return self._resolve("rest")

    @staticmethod
    def _derive_recipe(recipe_id: str, chosen: list[str]) -> dict | None:
        ingredients = {item: 1 for item in chosen}
        name = " ".join(chosen)
        if any(item in FOOD_ITEMS for item in chosen):
            return {"name": f"cooked {name}", "kind": "cook",
                    "ingredients": ingredients, "output": {"meal": 1}}
        if "stones" in chosen and "sticks" in chosen:
            return {"name": "stone axe", "kind": "craft",
                    "ingredients": ingredients, "equipment": "axe"}
        return None

    def act(self, action: str) -> dict | None:
        villager = self.villager
        if not villager.alive:
            return None
        self._settle_dna_override(villager)
        inventory_before = dict(villager.inventory)
        start_zone = villager.zone
        start_place = self.place
        threat_before = self.threat()["level"]
        needs_before = {"hunger": villager.hunger, "thirst": villager.thirst,
                        "energy": villager.energy, "health": villager.health}
        minutes, performed, energy_delta = self._resolve(action)
        self._drift_dna(villager, performed)
        gained = {
            key: villager.inventory[key] - inventory_before.get(key, 0)
            for key in villager.inventory
            if villager.inventory[key] != inventory_before.get(key, 0)
        }
        self._advance(minutes)
        self._shed_overload()
        self._discover_notes()
        if villager.zone != start_zone:
            self._know_zone(villager.zone, villager)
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
            "position": self.position,
            "action": performed,
            "detail": detail,
            "sickness": round(villager.sickness, 1),
            "wetness": round(villager.wetness, 1),
            "conditions": self.conditions(),
            "minutes": minutes,
            "distance": ((RUN_SPEED if "run" in performed else WALK_SPEED) * self._walk_minutes(start_zone, villager.zone)
                         if start_zone != villager.zone else
                         math.hypot(PLACE_CELLS[self.place][0] - PLACE_CELLS[start_place][0],
                                    PLACE_CELLS[self.place][1] - PLACE_CELLS[start_place][1]))
                        if performed.startswith("go:") and (start_zone != villager.zone or self.place != start_place) else 0.0,
            "health": round(villager.health, 1),
            "energy": round(villager.energy, 1),
            "hunger": round(villager.hunger, 1),
            "thirst": round(villager.thirst, 1),
            "temperature": self.temperature_c,
            "weather": self.weather,
            "wood": villager.inventory["wood"],
            "food": sum(villager.inventory.get(k, 0) for k in ("wild_food", "crop", "meat", "fish", "meal")),
            "dna": {w: round(villager.dna.get(w, DNA_DEFAULT_WEIGHT), 2) for w in DNA_WEIGHTS},
        }
        self._note_dna_override(villager, performed, threat_before, needs_before)
        self._append_log(record)
        if performed.startswith("go:"):
            self._append_log({"day": self.day, "clock": self.clock, "event": "arrival",
                              "name": villager.name, "zone": villager.zone, "place": self.place})
        print(self._format(record))
        self._check_achievements()
        self._rotate_active()
        if not villager.alive:
            villager.dna_pending = {}
            self._shelter_lead_died(villager)
            if self.leader == villager.name:
                self.leader = None
                self._remember("the village lost its leader")
                self._append_log({"day": self.day, "clock": self.clock,
                                  "event": "leader_lost", "name": villager.name})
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
            "drink:sea": "drank sea water", "drink:well": "drank from the well",
            "fill": "filled water", "fill:well": "filled water from the well", "boil": "boiled water",
            "eat": "ate food", "sleep": "slept",
            "nap": "napped", "rest": "rested", "chop": "chopped wood",
            "gather": "gathered plants", "hunt": "hunted", "fish": "fished",
            "farm": "farmed crops", "craft_axe": "crafted an axe",
            "build_boat": "built a boat", "make_fire": "made a fire",
            "build_sled": "built a sled", "build_cart": "built a cart",
            "light_bonfire": "lit the bonfire", "gather_fire": "gathered by the fire",
            "collect": "collected materials", "experiment": "experimented", "explore": "explored for materials",
            "brew": "brewed a remedy", "treat": "used a remedy", "vote": "held a village vote",
            "mine": "mined ore", "burn_charcoal": "burned charcoal", "smelt": "smelted an ingot",
            "cure": "cured food", "smoke": "smoked food",
            "drop": "tossed spoiled food",
            "rescue:animal": "rescued a trapped animal",
            "rescue:drowning": "rescued a villager from the water",
            "rescue:sick": "nursed a sick villager",
            "rescue:injured": "rescued an injured villager",
        }
        if action.startswith("rescue:") and action.count(":") == 2:
            kind, who = action.split(":")[1:]
            label = f"{labels.get('rescue:' + kind, 'rescued a villager')} ({who})"
        elif action.startswith("collect:"):
            items = action.split(":", 1)[1].split("+")
            label = "collected " + ", ".join(
                f"{item} {gained[item]:+d}" if gained.get(item) else item for item in items)
            gained = {}
        elif action.startswith("craft:"):
            label = "crafted " + action.split(":", 1)[1].replace("_", " ")
        elif action.startswith("hunt:"):
            label = "hunted with " + {"trap": "a trap", "bow": "a bow", "spear": "a spear"}[
                action.split(":", 1)[1]]
        elif action.startswith("mine:"):
            label = f"mined {action.split(':', 1)[1]} ore"
        elif action.startswith("forge:"):
            label = f"forged the {action.split(':', 1)[1]} pickaxe"
        elif action.startswith("cure:"):
            label = f"cured {action.split(':', 1)[1]} with salt"
        elif action.startswith("smoke:"):
            label = f"smoked {action.split(':', 1)[1]} over the fire"
        elif action.startswith("build_shelter:"):
            label = "worked on the " + action.split(":", 1)[1]
        elif action.startswith("gather:"):
            event = GATHERINGS.get(action.split(":", 1)[1])
            label = f"held the {event['name']}" if event else "held a gathering"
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
        self._write_snapshot_tx()
        self.sdb.commit()
        self._write_settings()

    def run(self, days: int | None = None, brain: "HeuristicBrain | None" = None, pace: float = 0.0) -> Villager:
        """Run until stopped. days=None means no limit; pace is real seconds per virtual minute."""
        brain = brain or ModelBrain()
        end = None if days is None else self.time_min + days * MINUTES_PER_DAY
        try:
            while end is None or self.time_min < end:
                command = self._handle_control()
                if command == "stop":
                    break
                if not self._rotate_to_alive():
                    if end is not None:
                        break
                    # Stay up after death so a reset from the dashboard can start a new world.
                    time.sleep(1)
                    continue
                if self.paused:
                    time.sleep(1)
                    continue
                self._maybe_reload_config()
                started = time.monotonic()
                record = self.act(brain.decide(self))
                effective = pace / self.speed if pace > 0 else 0
                if effective > 0 and record:
                    delay = record["minutes"] * effective - (time.monotonic() - started)
                    if delay > 0:
                        time.sleep(delay)
        finally:
            self._snapshot()
        return self.villager


class Brain:
    """A brain picks one engine action for the active Villager."""

    def decide(self, sim: Simulation) -> str:
        raise NotImplementedError

    def vital(self, sim: Simulation) -> str | None:
        """A survival action that overrides comfort choices, or None."""
        return None


class HeuristicBrain(Brain):
    """Zero-cost brain: a deterministic priority chain over engine actions."""

    def decide(self, sim: Simulation) -> str:
        action = self._decide(sim)
        return action if sim.action_known(action) else sim.learn_action(action)

    def vital(self, sim: Simulation) -> str | None:
        """Survival first: health, tolerable needs, night sleep, shelter, exhaustion."""
        villager = sim.villager
        inventory = villager.inventory
        # Health is the vital one. While hunger and thirst still have margin,
        # and energy is not spent, seek medicine before tending to them.
        if (min(villager.hunger, villager.thirst) > NEED_FLOOR
                and villager.energy > 15
                and (villager.sickness > 0 or villager.health <= 25)):
            action = self._sickness_action(sim)
            if action:
                return action
        threshold = self._need_threshold(villager)
        if villager.thirst < threshold:
            if inventory.get("clean_water", 0) > 0:
                return "drink"
            if inventory.get("water", 0) > 0 or inventory.get("salt_water", 0) > 0:
                if sim.near_fire and inventory.get("sticks", 0) >= sim.cfg["water"]["boil_sticks"]:
                    return "boil"
                return "drink"
            source = sim._water_source()
            if source:
                return "drink" if source == WELL_SOURCE or WATER_SOURCES[source][0] == "clean" else "fill"
            return "go:village"
        if villager.hunger < threshold:
            if any(inventory.get(item, 0) > 0 for item in FOOD_ITEMS):
                return "eat"
            # Spoiled food is a last resort: eat it only when starving or too
            # spent to make a proper meal, so cooking or gathering runs first.
            if (inventory.get(SPOILED_ITEM, 0) > 0
                    and (villager.hunger < NEED_TOLERANCE or villager.energy < 25)):
                return "eat"
            # Cook a carried ingredient (grain into porridge) rather than roam
            # for more food, once there is a fire or the means to light one.
            cook = next((recipe for recipe_id, recipe in sim.recipes.items()
                         if recipe["kind"] == "cook" and recipe.get("output")
                         and sim._affordable(recipe)
                         and sim.cook_allowed(recipe_id)), None)
            if cook:
                if sim.near_fire:
                    return "craft"
                if sim.place == "sea" or sim._on_water():
                    return "go:shore"
                if inventory.get("sticks", 0) >= sim.cfg["fire"]["sticks"]:
                    return "make_fire"
            fish_hits = len(sim.recall("fish"))
            gather_hits = len(sim.recall("gather"))
            if sim._has_boat(villager) and villager.fishing_rod and fish_hits > gather_hits:
                return "fish"
            if villager.zone == "forest":
                risky = villager.dna.get("risk", DNA_DEFAULT_WEIGHT) >= DNA_DEFAULT_WEIGHT
                can_hunt = any(sim._hunt_ready(method_id) for method_id in HUNT_ORDER)
                return "hunt" if can_hunt and villager.energy > 25 and risky else "gather"
            return "go:forest"
        if sim.is_night:
            # DNA habit: sociable villagers gather by a fire once before sleep.
            sociable = villager.dna.get("sociability", DNA_DEFAULT_WEIGHT) >= 0.3
            if villager.energy > 5 and sociable and villager.gathered_night != sim.day:
                if sim.near_fire:
                    return "gather_fire"
                if (sim._near_bonfire(villager)
                        and inventory.get("sticks", 0) >= sim.cfg["fire"]["sticks"]
                        and sim.place != "sea" and not sim._on_water()):
                    return "light_bonfire"
            # With no shelter and no camp, pitch one instead of sleeping exposed.
            if (villager.shelter is None and villager.camp is None
                    and villager.energy > 10):
                action = self._shelter_action(sim)
                if action:
                    return action
            return "sleep"
        # Shelter is vital for living: exposure, cold, wetness or sickness without one.
        action = self._shelter_action(sim)
        if action:
            return action
        if villager.energy < 15:
            return "nap" if sim.is_night else "rest"
        # Keep the load in hand: a cart beats dropping items far from the shelter.
        cart = sim.cart_build()
        if cart and sim.place != "sea":
            return cart
        return None

    @staticmethod
    def _need_threshold(villager: Villager) -> float:
        """Hunger and thirst are tolerable only while health and energy are high."""
        if villager.sickness > 0 or villager.health <= 50 or villager.energy <= 50:
            return NEED_URGENT
        return NEED_TOLERANCE

    def _sickness_action(self, sim: Simulation) -> str | None:
        """Medicine for sickness or low health, or None when it can wait."""
        villager = sim.villager
        if sim.carried_remedy():
            return "treat"
        if sim.brew_target():
            if villager.zone != "village":
                return "go:village"
            return "brew" if sim.place == "square" else "go:square"
        gather = sim.gather_action("herbs")
        if gather:
            return gather
        # Mild sickness keeps working; severe sickness or low health rests.
        if villager.sickness >= sim.cfg["needs"]["rest_sickness"] or villager.health <= 25:
            return "rest"
        return None

    def _shelter_vital(self, sim: Simulation) -> bool:
        """A shelter matters when exposed, and a camp covers being far from one."""
        villager = sim.villager
        exposed = (sim.is_night or villager.wetness >= 30 or "cold" in sim.conditions()
                   or villager.sickness > 0)
        if not exposed or sim.sheltered:
            return False
        # Far from the village shelter, pitch a camping tent before sleeping outside.
        return villager.shelter is None or villager.zone != "village"

    def _shelter_action(self, sim: Simulation) -> str | None:
        """Build or gather for a shelter when the villager needs one now."""
        if not self._shelter_vital(sim):
            return None
        villager = sim.villager
        project = sim.shelter_project
        if project:
            variant = SHELTER_BY_ID.get(project["variant"])
        else:
            camp = sim.best_camp_variant()
            # Pitch a camp only when it can be done here and now. Otherwise keep
            # one target (the main shelter): switching by zone made the villager
            # walk to the forest wanting camp materials and back to the village
            # wanting main-shelter ones, forever.
            variant = (camp if camp and villager.zone != "village" and sim._affordable(camp)
                       else sim.best_shelter_variant() or sim.best_shelter_variant(crude_only=True)
                       or camp)
        if not variant:
            return None
        if project or sim._affordable(variant):
            return "build_shelter"
        for item, count in variant["ingredients"].items():
            if villager.inventory.get(item, 0) < count:
                gather = sim.gather_action(item)
                if gather:
                    return gather
        return None

    def _decide(self, sim: Simulation) -> str:
        villager = sim.villager
        inventory = villager.inventory
        action = self.vital(sim)
        if action:
            return action
        # Someone in danger comes before comfort work: reach them, then rescue.
        target = sim.rescue_target()
        if target:
            place = target.place or DEFAULT_PLACE.get(target.zone, "")
            return "rescue" if place == sim.place else f"go:{place}"
        # Free a trapped animal while roaming the forest, when food is short.
        if (villager.zone == "forest" and villager.hunger < 60
                and sim.rng.random() < 0.05):
            return "rescue"
        # Head for the best cooling place when the heat is on: the one with the
        # most cooling per minute of travel, not just the nearest.
        if villager.energy > 20 and "hot" in sim.conditions():
            target = sim.cooling_place(villager)
            if target and target != sim.place:
                zone = PLACE_ZONE[target]
                return f"go:{zone}" if villager.zone != zone else f"go:{target}"
        # Repair a worn item in its repair period; gather what the repair costs if short.
        target = sim.repair_target((villager.dna.get("thrift", DNA_DEFAULT_WEIGHT) - 0.5) * 0.2)
        if target:
            tool = sim.repair_tool(target)
            cost = sim.repair_cost(target)
            if tool and not getattr(villager, tool):
                action = sim._tool_action(tool)
                if action:
                    return action
            elif sim._affordable({"ingredients": cost}):
                if villager.zone != "village":
                    return "go:village"
                return "repair" if sim.place == "square" else "go:square"
            else:
                for item, count in cost.items():
                    if inventory.get(item, 0) < count:
                        gather = sim.gather_action(item)
                        if gather:
                            return gather
        # Fertilize the crops with spoiled food, once the villager discovered how.
        crops = sim.resources.get("village.crops")
        if ("fertilize" in sim.actions and inventory.get(SPOILED_ITEM, 0) > 0
                and crops and crops["amount"] < crops["cap"]):
            if villager.zone != "village":
                return "go:village"
            return "fertilize" if sim.place == "square" else "go:square"
        # No crop can use the spoiled food and hunger is not pressing: toss one.
        if (inventory.get(SPOILED_ITEM, 0) > 0 and villager.hunger >= 35
                and not (crops and crops["amount"] < crops["cap"])):
            return "drop"
        # Cure carried meat or fish with salt before it spoils.
        if ("cure" in sim.actions and inventory.get("salt", 0) >= sim.cfg["mining"]["salt_per_cure"]
                and any(inventory.get(item, 0) > 0
                        and villager.freshness.get(item, 100.0) < 70 for item in CURE_MAP)):
            if villager.zone != "village":
                return "go:village"
            return "cure" if sim.place == "square" else "go:square"
        # Smoke carried meat or fish over a fire before it spoils.
        if ("smoke" in sim.actions and inventory.get("sticks", 0) >= sim.cfg["mining"]["smoke_sticks"]
                and any(inventory.get(item, 0) > 0
                        and villager.freshness.get(item, 100.0) < 70 for item in SMOKE_MAP)):
            if villager.zone != "village":
                return "go:village"
            if sim.place != "square":
                return "go:square"
            if not sim.near_fire:
                if inventory.get("sticks", 0) >= sim.cfg["fire"]["sticks"]:
                    return "make_fire"
                return sim.gather_action("sticks") or "rest"
            return "smoke"
        # Warm up when cold, or light/train a fire so a meal can be cooked.
        fire_cost = sim.cfg["fire"]["sticks"]
        cook_ready = any(recipe["kind"] == "cook" and recipe.get("output") and sim._affordable(recipe)
                         and (not sim._needs_sharp(recipe) or sim._can_sharpen())
                         and sim.cook_allowed(recipe_id)
                         for recipe_id, recipe in sim.recipes.items())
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
            if build_tool("boat") and not villager.hammer:
                action = sim._tool_action("hammer")
                if action:
                    return action
            else:
                return "build_boat" if villager.zone in ("beach", "village") else "go:beach"
        # Gather or craft the gear for hunting, fishing and processing.
        for tool in ("spear", "fishing_rod", "knife"):
            recipe = sim.recipes.get(tool)
            if getattr(villager, tool) or not recipe:
                continue
            if sim._affordable(recipe):
                return "craft" if villager.zone == "village" else "go:village"
            for item, count in recipe["ingredients"].items():
                if inventory.get(item, 0) < count:
                    gather = sim.gather_action(item)
                    if gather:
                        return gather
        variant = sim.best_shelter_variant()
        if variant:
            if sim.shelter_project or sim._affordable(variant):
                tier = (SHELTER_BY_ID[sim.shelter_project["variant"]]["tier"]
                        if sim.shelter_project else variant["tier"])
                if build_tool("shelter", tier) and not villager.hammer:
                    action = sim._tool_action("hammer")
                    if action:
                        return action
                else:
                    return "build_shelter" if villager.zone == "village" else "go:village"
            else:
                for item, count in variant["ingredients"].items():
                    if inventory.get(item, 0) < count:
                        gather = sim.gather_action(item)
                        if gather:
                            return gather
        # A project whose materials cannot be found anywhere should be dropped, not stalled.
        if sim.shelter_project and sim.shelter_project["phase"] == "gather":
            lead = sim._villager_named(sim.shelter_project["lead"])
            missing = [item for item, count in sim.shelter_project["need"].items()
                       if lead and lead.inventory.get(item, 0) < count]
            if missing and not any(sim.gather_action(item) for item in missing):
                return "abandon_shelter"
        # A village without a living leader elects one, once voting was discovered.
        if ("vote" in sim.actions and not (sim.leader and sim._villager_named(sim.leader))
                and sum(1 for v in sim.villagers if v.alive) >= 2):
            if villager.zone != "village":
                return "go:village"
            return "vote" if sim.place == "square" else "go:square"
        governed = sim.governance_action()
        if governed:
            return governed
        # Mining chain: smelt, burn charcoal, forge the pickaxe, then mine.
        industry = sim.industry_action()
        if industry:
            return industry
        curious = 1 + (villager.dna.get("curiosity", DNA_DEFAULT_WEIGHT) - DNA_DEFAULT_WEIGHT)
        if not sim.pending and villager.energy > 40 and sim.rng.random() < 0.1 * curious:
            if sum(1 for count in inventory.values() if count > 0) >= 2:
                return "experiment" if villager.zone == "village" else "go:village"
        if not sim.pending and villager.energy > 40 and sim.rng.random() < 0.15 * curious:
            if sim._material_candidates(villager.zone):
                return "explore"
        cookable = any(recipe["kind"] == "cook" and recipe.get("output") and sim._affordable(recipe)
                       and sim.near_fire and sim.cook_allowed(recipe_id)
                       and (not sim._needs_sharp(recipe) or sim._can_sharpen())
                       for recipe_id, recipe in sim.recipes.items())
        craftable = any(recipe["kind"] != "cook" and (recipe.get("output") or recipe.get("equipment"))
                        and sim._affordable(recipe)
                        and not (recipe.get("equipment") and getattr(villager, recipe["equipment"]))
                        for recipe in sim.recipes.values())
        if cookable:
            return "craft"
        if craftable:
            return "craft" if villager.zone == "village" else "go:village"
        if sim._has_boat(villager) and villager.fishing_rod:
            return "fish"
        if villager.zone != "forest":
            return "go:forest"
        return "chop" if inventory["wood"] < 10 else "gather"


def _post_json(url: str, payload: dict, timeout: float) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        # The server's body says why (unknown model, unsupported endpoint); keep it.
        body = exc.read().decode(errors="replace").strip()
        raise RuntimeError(f"HTTP {exc.code}: {body[:160]}") from None


def ollama_generate(url: str, model: str, prompt: str, timeout: float) -> str:
    data = _post_json(url.rstrip("/") + "/api/generate",
                      {"model": model, "prompt": prompt, "stream": False}, timeout)
    return (data.get("response") or "").strip()


class DecisionQueue:
    """Single-flight FIFO for decision model calls.

    One call runs at a time and the rest wait in arrival order. In the
    single-threaded engine this costs one lock and changes nothing; it is the
    seam for concurrent villagers sharing one local model server.
    """

    def __init__(self):
        self._turn = threading.Condition()
        self._waiting: deque[int] = deque()
        self._next_ticket = 0
        self._owner: int | None = None

    def submit(self, call):
        """Run call() once its turn comes, in submission order. Not re-entrant."""
        if self._owner == threading.get_ident():
            raise RuntimeError("DecisionQueue.submit is not re-entrant")
        with self._turn:
            ticket = self._next_ticket
            self._next_ticket += 1
            self._waiting.append(ticket)
            try:
                while self._waiting[0] != ticket:
                    self._turn.wait()
            except BaseException:
                # An interrupted wait must not leave its ticket blocking the queue.
                self._waiting.remove(ticket)
                self._turn.notify_all()
                raise
            self._owner = threading.get_ident()
            try:
                return call()
            finally:
                self._owner = None
                self._waiting.popleft()
                self._turn.notify_all()


class ModelBrain(Brain):
    """Decision model for teens and adults, generative help for learning moments.

    Without a selected model, or for a child, it is exactly HeuristicBrain.
    """

    def __init__(self, decision=None, generative=None, fallback: Brain | None = None):
        self.decision = decision or self._ollaya_decision
        self.generative = generative or self._ollama_generative
        self.fallback = fallback or HeuristicBrain()
        self._gen_day = 0
        self._gen_count = 0

    def decide(self, sim: Simulation) -> str:
        villager = sim.villager
        cfg = sim.cfg["brain"]
        decision_model = sim.brain_models.get("decision")
        age = villager.age_days / 365
        if not decision_model or age < cfg["teen_age"]:
            sim.brain_status = {
                "decision": decision_model, "generative": sim.brain_models.get("generative"),
                "available": False,
                "reason": "no decision model" if not decision_model else "child"}
            return self.fallback.decide(sim)
        # Survival hands the turn to the heuristic: needs, night sleep, sickness, exhaustion.
        if self.fallback.vital(sim):
            sim.brain_status = {
                "decision": decision_model, "generative": sim.brain_models.get("generative"),
                "available": False, "reason": "vital need"}
            return self.fallback.decide(sim)
        full_menu = sim.deduction_menu() or sim.action_menu()
        menu = self._model_menu(full_menu)
        reason = ""
        try:
            answer = sim.decision_queue.submit(
                lambda: self.decision(sim, decision_model, menu, cfg)) or {}
        except Exception as exc:  # a model must never stop the village
            answer = {}
            reason = f"decision failed: {str(exc) or exc.__class__.__name__}"[:160]
        if not isinstance(answer, dict):
            answer = {}
        choice = answer.get("choice")
        if choice not in full_menu:
            sim.brain_status = {
                **sim.brain_status,
                "decision": decision_model, "generative": sim.brain_models.get("generative"),
                "available": False, "reason": reason or "no valid choice"}
            # The deduction's top action is still a feasible fallback.
            return menu[0] if menu else self.fallback.decide(sim)
        escalate = answer.get("escalate")
        if escalate is None:
            escalate = choice in CREATIVE_ACTIONS
        if escalate:
            self._maybe_generate(sim, choice, age, cfg)
        sim.brain_status = {
            **sim.brain_status,
            "decision": decision_model, "generative": sim.brain_models.get("generative"),
            "available": True, "reason": str(answer.get("reason") or "")[:120]}
        return choice

    @staticmethod
    def _model_menu(menu: list[str]) -> list[str]:
        """The shortlist the model sees: the top weights plus the basics."""
        short = menu[:MODEL_MENU_LIMIT]
        short += [action for action in MODEL_MENU_ALWAYS
                  if action in menu and action not in short]
        return short

    def _gen_chance(self, age: float, cfg: dict) -> float:
        grown = max(0.0, age - cfg["teen_age"])
        return cfg["gen_base_chance"] * 0.5 ** (grown / cfg["gen_half_life_years"])

    def _maybe_generate(self, sim: Simulation, action: str, age: float, cfg: dict) -> None:
        if sim.day != self._gen_day:
            self._gen_day, self._gen_count = sim.day, 0
        if self._gen_count >= cfg["gen_daily_budget"]:
            return
        model = sim.brain_models.get("generative")
        if not model or sim.rng.random() >= self._gen_chance(age, cfg):
            return
        self._gen_count += 1
        try:
            idea = self.generative(sim, model, action, cfg)
        except Exception:
            return
        if idea:
            sim.villager.creative_idea = str(idea).strip()[:280]
            sim._remember(f"idea: {sim.villager.creative_idea}")

    @staticmethod
    def _ollaya_decision(sim: Simulation, model: str, menu: list[str], cfg: dict) -> dict:
        payload = {
            "model": model,
            "state": sim.drive_summary(),
            "questions": {
                "q_action": {"type": "choice", "instructions": "Pick the next action.",
                             "criteria": list(menu)},
                "q_escalate": {
                    "type": "noul",
                    "instructions": "Is this a learning moment that needs creative help?",
                    "criteria": {}},
            },
        }
        data = _post_json(cfg["ollaya_url"].rstrip("/") + "/api/decide", payload, cfg["timeout_s"])
        return ModelBrain._parse_decision(data.get("answers") or {})

    @staticmethod
    def _parse_decision(answers: dict) -> dict:
        choice = (answers.get("q_action") or {}).get("choice")
        escalate = answers.get("q_escalate") or {}
        probability = escalate.get("noul")
        return {
            "choice": choice,
            "escalate": None if probability is None else probability >= 0.5,
            "reason": f"decision p={(answers.get('q_action') or {}).get('confidence', 0):.2f}",
        }

    @staticmethod
    def _ollama_generative(sim: Simulation, model: str, action: str, cfg: dict) -> str:
        prompt = (
            f"You are {sim.villager.name}, a villager about to {action}. "
            f"State: {json.dumps(sim.drive_summary())}\n"
            "Give one short open-minded idea (30 words max) that helps you learn or explore. "
            "Do not invent items that are not in the state.")
        return ollama_generate(cfg["ollama_url"], model, prompt, cfg["timeout_s"])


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
    print(f"state: {sim.state_db_path}\nsettings: {sim.settings_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
