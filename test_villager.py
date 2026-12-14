import io
import json
import math
import os
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from map_config import PLACE_CELLS, TOTEM_CELL
from options import MAX_OPTION_DEPTH, Option, deduce, deduce_all
from villager import (ARCHETYPE_SKILLS, CAMPING_SHELTER_DURABILITY, DAYS_PER_MONTH,
                      DNA_DEFAULT_WEIGHT, DNA_DIRECTIVES, DNA_WEIGHTS, HUNT_METHODS, MAX_HUNT_CHANCE,
                      MINUTES_PER_DAY,
                      NAMES, PICKAXE_TIERS, PLACES, RECIPES, SHELTER_BY_ID, SHELTER_DURABILITY, SKILLS,
                      TOOL_DURABILITY, TRAITS, TRAITS_PER_VILLAGER, WATER_RESOURCES, DecisionQueue,
                      HeuristicBrain,
                      ModelBrain, Simulation, Villager, _post_json, level_for, load_config, month_of,
                      next_shelter, weather_at)


def read_snapshot(root: Path) -> dict:
    """Legacy-shaped snapshot dict from state.db + settings.json."""
    import sqlite3 as _sq
    conn = _sq.connect(root / "state.db")
    meta = dict(conn.execute("SELECT key, value FROM meta"))
    villagers = [json.loads(r[0]) for r in conn.execute("SELECT data FROM villagers ORDER BY id")]
    conn.close()
    data = dict(json.loads(meta.get("world_json") or "{}"))
    time_min = int(meta.get("time_min") or 0)
    settings = json.loads((root / "settings.json").read_text()) if (root / "settings.json").exists() else {}
    active = int(meta.get("active") or 0)
    data.update({
        "day": time_min // 1440 + 1, "clock": f"{(time_min % 1440) // 60:02d}:{time_min % 60:02d}",
        "time_min": time_min, "temperature": float(meta["temperature"]) if meta.get("temperature") else None,
        "weather": meta.get("weather"), "conditions": json.loads(meta.get("conditions") or "[]"),
        "villagers": villagers, "villager": villagers[active] if villagers else None, "active": active,
        "leader": json.loads(meta.get("leader") or "null"),
        "rng_state": json.loads(meta["rng_state"]) if meta.get("rng_state") else None,
        "speed": settings.get("speed", 1), "spawn_monthly": settings.get("spawn_monthly", False),
        "spawned_month": settings.get("spawned_month"), "auto_approve": settings.get("auto_approve", False),
        "brain_models": settings.get("brain_models"),
    })
    data["achievements"] = data.get("villager", {}).get("achievements", [])
    return data


def read_event_lines(root: Path) -> list:
    import sqlite3 as _sq
    conn = _sq.connect(root / "state.db")
    rows = [r[0] for r in conn.execute("SELECT payload FROM events ORDER BY id")]
    conn.close()
    return rows


def read_notes_text(root: Path) -> str:
    import sqlite3 as _sq
    conn = _sq.connect(root / "state.db")
    lines = []
    for day, clock, place, text in conn.execute("SELECT day, clock, place, text FROM notes ORDER BY id"):
        lines.append(text if day is None else f"[day {day} {clock} \u00b7 {place}] {text}")
    conn.close()
    return "\n".join(lines)


def write_legacy(root: Path, data: dict) -> None:
    """Write a legacy state.json and clear DB stores so resume re-migrates it."""
    for path in list(root.glob("state.db*")) + [root / "settings.json"]:
        path.unlink(missing_ok=True)
    (root / "state.json").write_text(json.dumps(data))



class VillagerMVPTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_level_curve(self):
        self.assertEqual(level_for(0), 0)
        self.assertEqual(level_for(10), 1)
        self.assertEqual(level_for(40), 2)
        self.assertEqual(level_for(90), 3)
        self.assertEqual(level_for(10**6), 100)

    def test_two_days_survive_and_write_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            villager = sim.run(days=2)
            self.assertTrue(villager.alive)
            self.assertGreaterEqual(sim.time_min, 2 * 1440)
            state = read_snapshot(root)
            self.assertIn("villager", state)
            self.assertIn("resources", state)
            events = read_event_lines(root)
            self.assertGreater(len(events), 10)
            for line in events:
                json.loads(line)

    def test_temperature_follows_the_day(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            self.assertEqual(sim.temperature_c, 29.5)  # January mean 25.5 + 4
            sim.time_min = 2 * 60
            self.assertEqual(sim.temperature_c, 21.5)
            sim._snapshot()
            state = read_snapshot(Path(folder))
            self.assertEqual(state["temperature"], 21.5)
            self.assertEqual(state["weather"], sim.weather)

    def test_temperature_follows_the_month(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60  # day 1, January, 14:00
            january = sim.temperature_c
            sim.time_min = 180 * 1440 + 14 * 60  # day 181, July, 14:00
            self.assertGreater(sim.temperature_c, january)

    def test_month_mapping(self):
        self.assertEqual(month_of(1), 1)    # January
        self.assertEqual(month_of(31), 2)   # February
        self.assertEqual(month_of(181), 7)  # July
        self.assertEqual(month_of(301), 11)  # November
        self.assertEqual(month_of(361), 1)  # next year's January

    def test_weather_at_is_deterministic(self):
        self.assertEqual(weather_at(1, 12), "rain")
        self.assertEqual(weather_at(1, 9), "clear")
        self.assertEqual(weather_at(1, 6), "clear")
        self.assertEqual(weather_at(1, 12), weather_at(1, 13))  # same 3-hour block

    def test_weather_is_wetter_in_the_rainy_season(self):
        def rainy_days(start: int) -> int:
            return sum(weather_at(day, hour) == "rain"
                       for day in range(start, start + 30) for hour in range(0, 24, 3))
        self.assertGreater(rainy_days(181), rainy_days(1))  # July vs January

    def test_climate_config_merges(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "world.json"
            path.write_text(json.dumps({"climate": {"heat_c": 20}}))
            cfg = load_config(path)
            self.assertEqual(cfg["climate"]["heat_c"], 20)
            self.assertEqual(cfg["climate"]["cold_c"], 24.0)

    def test_heat_and_cold_affect_needs(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.cfg["climate"]["weather_cooling"] = {"rain": 0.0, "fog": 0.0, "clear": 0.0}
            sim.time_min = 14 * 60
            sim.villager.thirst = 100
            sim._advance(60)
            hot_thirst = sim.villager.thirst
            sim.time_min = 8 * 60
            sim.villager.thirst = 100
            sim._advance(60)
            self.assertLess(hot_thirst, sim.villager.thirst)  # heat drains more
            sim.time_min = 2 * 60  # January, 02:00: cold
            sim.villager.energy = 100
            sim._advance(60)
            self.assertLess(sim.villager.energy, 100)  # cold costs energy

    def test_heat_multiplier_is_stronger(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.cfg["climate"]["weather_cooling"] = {"rain": 0.0, "fog": 0.0, "clear": 0.0}
            sim.time_min = 14 * 60
            sim.villager.traits = []
            sim.villager.thirst = 100
            sim._advance(60)
            self.assertAlmostEqual(sim.villager.thirst, 100 - 4.0 * 2.0)

    def test_shade_and_water_cool_the_heat(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.cfg["climate"]["weather_cooling"] = {"rain": 0.0, "fog": 0.0, "clear": 0.0}
            sim.time_min = 14 * 60
            sim.villager.zone = "village"
            sim.villager.place = "square"
            open_air = sim.felt_temperature_c()
            sim.villager.shelter = "tent"
            sim.villager.place = "shelter"
            shelter = sim.felt_temperature_c()
            sim.villager.zone = "coast"
            sim.villager.place = "shore"
            water = sim.felt_temperature_c()
            self.assertEqual(open_air, sim.temperature_c)
            self.assertLess(shelter, open_air)
            self.assertLess(water, open_air)

    def test_shade_only_cools_when_the_sun_is_up(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.time_min = 14 * 60
            noon = sim.shade_cooling()
            sim.time_min = 2 * 60
            self.assertGreater(noon, 0)
            self.assertEqual(sim.shade_cooling(), 0.0)

    def test_weather_cools_the_felt_temperature(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.time_min = 12 * 60
            self.assertEqual(sim.weather, "rain")
            rainy = sim.felt_temperature_c()
            sim.cfg["climate"]["weather_cooling"] = {"rain": 0.0, "fog": 0.0, "clear": 0.0}
            self.assertLess(rainy, sim.felt_temperature_c())

    def test_drawn_trees_shade_the_place(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.cfg["climate"]["weather_cooling"] = {"rain": 0.0, "fog": 0.0, "clear": 0.0}
            sim.time_min = 14 * 60
            sim.villager.zone = "village"
            sim.villager.place = "square"
            self.assertEqual(sim.shade_cooling(), 0.0)
            path = root / "map.db"
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE map_cells (x INTEGER, y INTEGER, terrain TEXT)")
            conn.execute("INSERT INTO map_cells VALUES (2, 0, 'tree')")  # radius 2 of the square
            conn.commit()
            conn.close()
            sim.map_db_path = path
            sim._tree_shade_cache = {}
            self.assertGreater(sim.shade_cooling(), 0.0)

    def test_hot_and_shaded_conditions(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.cfg["climate"]["weather_cooling"] = {"rain": 0.0, "fog": 0.0, "clear": 0.0}
            sim.time_min = 14 * 60
            sim.villager.zone = "village"
            sim.villager.place = "square"
            self.assertIn("hot", sim.conditions())
            sim.villager.shelter = "tent"
            sim.villager.place = "shelter"
            self.assertIn("shaded", sim.conditions())
            self.assertNotIn("hot", sim.conditions())

    def test_brain_seeks_the_best_cooling_place_when_hot(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.cfg["climate"]["weather_cooling"] = {"rain": 0.0, "fog": 0.0, "clear": 0.0}
            sim.time_min = 14 * 60
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.shelter = "tent"  # also keeps the shelter-building vital quiet
            sim.villager.thirst = 100
            sim.villager.hunger = 100
            sim.villager.energy = 100
            self.assertEqual(sim.cooling_place(), "shelter")  # close and cool beats a far cave
            self.assertEqual(HeuristicBrain().decide(sim), "go:shelter")

    def test_cooling_place_trades_distance_against_cooling(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.cfg["climate"]["weather_cooling"] = {"rain": 0.0, "fog": 0.0, "clear": 0.0}
            sim.time_min = 14 * 60
            sim.villager.zone = "beach"
            sim.villager.place = "sand"
            sim.villager.shelter = "tent"
            # The waterline is near; the cave cools more but is a long walk away.
            self.assertEqual(sim.cooling_place(), "waterline")
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            self.assertEqual(sim.cooling_place(), "clearing")  # already best for the effort

    def test_water_heightens_wetness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60  # rain block
            sim.villager.zone = "beach"
            sim.villager.place = "sand"
            sim._advance(60)
            on_land = sim.villager.wetness
            sim.villager.wetness = 0
            sim.villager.zone = "coast"
            sim.villager.place = "shore"
            sim._advance(60)
            self.assertGreater(sim.villager.wetness, on_land)

    def test_rain_slows_walking_without_inflating_distance(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.traits = []  # isolate walking from persona effects
            sim.time_min = 12 * 60
            self.assertEqual(sim.weather, "rain")
            record = sim.act("go:forest")
            self.assertEqual(record["minutes"], 3)  # 2 base minutes * 1.5 rain, rounded up
            self.assertEqual(record["distance"], 40.0)
            self.assertEqual(record["weather"], "rain")

    def test_arrival_event_carries_walker_name(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            walker = sim.villager.name
            sim.act("go:forest")
            row = sim.sdb.execute(
                "SELECT payload FROM events WHERE event='arrival' ORDER BY id DESC LIMIT 1").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(json.loads(row[0])["name"], walker)

    def test_drink_restores_thirst(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.thirst = 10
            sim.act("drink")
            self.assertGreater(sim.villager.thirst, 95)

    def test_consecutive_raw_food_causes_mild_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["meat"] = 10
            for _ in range(3):
                sim.act("eat")
            self.assertGreater(sim.villager.sickness, 0)
            self.assertEqual(sim.villager.raw_streak, 0)

    def test_seven_raw_plants_cause_mild_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["wild_food"] = 10
            for _ in range(6):
                sim.act("eat")
            self.assertEqual(sim.villager.sickness, 0)
            self.assertEqual(sim.villager.plant_streak, 6)
            sim.act("eat")
            self.assertGreater(sim.villager.sickness, 0)
            self.assertEqual(sim.villager.plant_streak, 0)

    def test_meat_and_plant_streaks_are_independent(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["wild_food"] = 2
            sim.act("eat")
            sim.act("eat")
            self.assertEqual((sim.villager.raw_streak, sim.villager.plant_streak), (0, 2))
            sim.villager.inventory["meat"] = 1
            sim.act("eat")
            self.assertEqual((sim.villager.raw_streak, sim.villager.plant_streak), (1, 2))
            sim.villager.inventory["meal"] = 1
            sim.act("eat")
            self.assertEqual((sim.villager.raw_streak, sim.villager.plant_streak), (0, 0))

    def _sick_events(self, root):
        return [json.loads(line) for line in read_event_lines(root) if json.loads(line).get("event") == "sick"]

    def test_sickness_onset_events_cover_each_cause_once(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim._dirty_water()
            sim._dirty_water()  # already sick: no second event
            sim._drink_salt()  # still sick: no second event
            events = self._sick_events(root)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["cause"], "drinking untreated water")
            self.assertEqual(events[0]["name"], sim.villager.name)
            self.assertGreater(events[0]["sickness"], 0)
            self.assertIn("health", events[0])
            # Recovery to 0 then a new onset (sea water) notifies again.
            sim.villager.sickness = 0
            sim._drink_salt()
            events = self._sick_events(root)
            self.assertEqual(len(events), 2)
            self.assertEqual(events[1]["cause"], "drinking sea water")

    def test_spoiled_and_raw_food_sickness_onset_events(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.inventory["spoiled_food"] = 2
            sim.act("eat")
            sim.act("eat")  # already sick: no second event
            events = self._sick_events(root)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["cause"], "eating spoiled food")
            sim.villager.sickness = 0
            sim.villager.inventory["spoiled_food"] = 0
            sim.villager.inventory["meat"] = 10
            sim.villager.raw_streak = 2
            sim.act("eat")
            events = self._sick_events(root)
            self.assertEqual(len(events), 2)
            self.assertEqual(events[1]["cause"], "eating raw food")

    def test_meal_resets_raw_food_streak(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["meat"] = 2
            sim.act("eat")
            sim.act("eat")
            self.assertEqual(sim.villager.raw_streak, 2)
            sim.villager.inventory["meal"] = 1
            sim.act("eat")
            self.assertEqual(sim.villager.raw_streak, 0)

    def test_sickness_does_not_stack_and_fades_with_time(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["meat"] = 10
            for _ in range(3):
                sim.act("eat")
            first = sim.villager.sickness
            for _ in range(5):
                sim.act("eat")
            self.assertLessEqual(sim.villager.sickness, first)
            sim._advance(360)  # 6 h: mild sickness (10) at 2/h fades in 5 h
            self.assertEqual(sim.villager.sickness, 0)

    def test_mild_sickness_keeps_working_and_severe_sickness_seeks_medicine(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.energy = 100
            sim.villager.hunger = 100
            sim.villager.thirst = 100
            brain = HeuristicBrain()
            sim.villager.sickness = 10
            self.assertNotIn(brain.decide(sim), ("rest", "sleep"))
            sim.villager.inventory["poultice"] = 1
            self.assertEqual(brain.vital(sim), "treat")  # mild sickness also seeks medicine
            del sim.villager.inventory["poultice"]
            sim.villager.sickness = sim.cfg["needs"]["rest_sickness"]
            self.assertEqual(brain.decide(sim), "explore")  # looks for herbs first
            for zone in PLACES:  # with every herb patch dismissed there is nothing to seek
                sim.dismissed.append(f"material_{zone}_herbs")
            self.assertEqual(brain.decide(sim), "rest")

    def test_low_health_is_vital(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.energy = 100
            sim.villager.hunger = 100
            sim.villager.thirst = 100
            sim.villager.health = 20
            brain = HeuristicBrain()
            sim.villager.inventory["poultice"] = 1
            self.assertEqual(brain.vital(sim), "treat")
            del sim.villager.inventory["poultice"]
            for zone in PLACES:
                sim.dismissed.append(f"material_{zone}_herbs")
            self.assertEqual(brain.vital(sim), "rest")

    def test_rescue_heals_a_dangerous_villager(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            other = sim._spawn()
            sim.villagers.append(other)
            sim._activate(0)
            other.health = 10
            other.sickness = 40
            other.energy = 5
            minutes, performed, energy = sim._resolve("rescue")
            self.assertEqual(performed, f"rescue:sick:{other.name}")
            self.assertIn(other.name, sim._describe(performed, minutes, {}, sim.villager.zone))
            self.assertGreater(other.health, 10)
            self.assertLess(other.sickness, 40)
            self.assertGreater(other.energy, 5)
            self.assertEqual(minutes, sim.cfg["rescue"]["minutes"])
            self.assertLess(energy, 0)
            events = read_event_lines(Path(folder))
            self.assertTrue(any(json.loads(e).get("event") == "rescue" for e in events))

    def test_rescue_moves_a_stranded_villager_ashore(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            other = sim._spawn()
            sim.villagers.append(other)
            sim._activate(0)
            sim.villager.boat = True
            sim.villager.zone = "coast"
            sim.villager.place = "sea"
            other.zone = "coast"
            other.place = "sea"
            other.health = 90
            _, performed, _ = sim._resolve("rescue")
            self.assertEqual(performed, f"rescue:drowning:{other.name}")
            self.assertEqual((other.zone, other.place), ("coast", "shore"))

    def test_rescue_target_skips_sea_without_a_boat(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            other = sim._spawn()
            sim.villagers.append(other)
            sim._activate(0)
            other.zone = "coast"
            other.place = "sea"
            self.assertIsNone(sim.rescue_target())

    def test_rescue_target_includes_a_starving_or_parched_villager(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            other = sim._spawn()
            sim.villagers.append(other)
            sim._activate(0)
            other.health = 90
            other.hunger = 0
            other.thirst = 50
            self.assertIs(sim.rescue_target(), other)
            other.hunger = 50
            other.thirst = 0
            self.assertIs(sim.rescue_target(), other)

    def test_rescue_target_skips_a_villager_above_the_need_gates(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            other = sim._spawn()
            sim.villagers.append(other)
            sim._activate(0)
            other.health = 90
            other.hunger = sim.cfg["rescue"]["danger_hunger"] + 1
            other.thirst = sim.cfg["rescue"]["danger_thirst"] + 1
            self.assertIsNone(sim.rescue_target())

    def test_rescue_target_prefers_the_lower_need(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            hungry, parched = sim._spawn(), sim._spawn()
            sim.villagers.extend([hungry, parched])
            sim._activate(0)
            hungry.health = parched.health = 90
            hungry.sickness = parched.sickness = 0
            hungry.energy = parched.energy = 100
            hungry.hunger, hungry.thirst = 8, 50
            parched.hunger, parched.thirst = 50, 0
            self.assertIs(sim.rescue_target(), parched)

    def test_animal_rescue_yields_food_in_the_forest(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            before = sim.villager.inventory["wild_food"]
            _, performed, _ = sim._resolve("rescue")
            self.assertEqual(performed, "rescue:animal")
            self.assertEqual(sim.villager.inventory["wild_food"], before + sim.cfg["rescue"]["animal_food"])

    def test_exposed_night_rest_and_sleep_add_mosquito_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60
            sim.villager.energy = 50
            for action in ("rest", "sleep"):
                sim.villager.sickness = 20
                sim._resolve(action)
                self.assertAlmostEqual(sim.villager.sickness, 22.5)

    def test_mosquito_sickness_event_logs_once(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60
            sim.villager.sickness = 0
            sim._resolve("sleep")
            sim._resolve("sleep")
            rows = sim.sdb.execute(
                "SELECT COUNT(*) FROM events WHERE event = 'sick'").fetchone()[0]
            self.assertEqual(rows, 1)

    def test_night_sleep_goes_to_the_nearer_camp(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.shelter = "cabin"
            sim.villager.camp = {"variant": "tent", "place": "trail"}
            _, performed, _ = sim._resolve("sleep")
            self.assertEqual(performed, "go:trail")

    def test_night_sleep_goes_to_the_nearer_house(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60
            sim.villager.zone = "beach"
            sim.villager.place = "sand"
            sim.villager.shelter = "cabin"
            sim.villager.camp = {"variant": "tent", "place": "trail"}
            _, performed, _ = sim._resolve("sleep")
            self.assertEqual(performed, "go:village")
            self.assertEqual(sim.villager.zone, "village")

    def test_night_sleep_prefers_the_house_inside_the_village(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.shelter = "tent"
            sim.villager.camp = {"variant": "tent", "place": "square"}
            _, performed, _ = sim._resolve("sleep")
            self.assertEqual(performed, "go:shelter")
            self.assertEqual(sim.place, "shelter")

    def test_night_sleep_ignores_an_inaccessible_camp(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.camp = {"variant": "tent", "place": "sea"}  # needs a boat
            _, performed, _ = sim._resolve("sleep")
            self.assertEqual(performed, "sleep")

    def test_night_sleep_stays_when_the_walk_does_not_fit_the_night(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 5 * 60 + 57
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.shelter = "cabin"
            sim.villager.energy = 80
            _, performed, _ = sim._resolve("sleep")
            self.assertEqual(performed, "sleep")

    def test_night_sleep_stays_when_too_tired_to_walk(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.shelter = "cabin"
            sim.villager.energy = 5
            _, performed, _ = sim._resolve("sleep")
            self.assertEqual(performed, "sleep")

    def test_sheltered_sleep_relieves_sickness_by_tier(self):
        for variant, relief in (("tent", 0.1), ("cottage", 0.3), ("clay_house", 0.5)):
            with tempfile.TemporaryDirectory() as folder:
                sim = self.make_sim(Path(folder))
                sim.time_min = 22 * 60
                sim.villager.zone = "village"
                sim.villager.place = "shelter"
                sim.villager.shelter = variant
                sim.villager.sickness = 20
                sim._resolve("sleep")
                self.assertAlmostEqual(sim.villager.sickness, 20 - relief)

    def test_daytime_sheltered_rest_relieves_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60
            sim.villager.zone = "village"
            sim.villager.place = "shelter"
            sim.villager.shelter = "tent"
            sim.villager.sickness = 20
            sim._resolve("rest")
            self.assertAlmostEqual(sim.villager.sickness, 19.9)

    def test_nap_gets_no_shelter_relief(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60
            sim.villager.zone = "village"
            sim.villager.place = "shelter"
            sim.villager.shelter = "tent"
            sim.villager.sickness = 20
            sim._resolve("nap")
            self.assertEqual(sim.villager.sickness, 20)

    def test_shelter_relief_crossing_zero_rebounds_and_clears_damage(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60
            sim.villager.zone = "village"
            sim.villager.place = "shelter"
            sim.villager.shelter = "clay_house"
            sim.villager.sickness = 0.2
            sim.villager.sickness_damage = 10
            sim.villager.health = 50
            sim._resolve("sleep")
            self.assertEqual(sim.villager.sickness, 0)
            self.assertEqual(sim.villager.sickness_damage, 0)
            self.assertGreater(sim.villager.health, 50)

    def test_night_rest_becomes_sleep_and_reaches_the_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.shelter = "tent"
            sim.villager.energy = 50
            record = None
            for _ in range(5):
                record = sim.act("rest")
                if sim.place == "shelter" and "slept" in record["detail"]:
                    break
            self.assertEqual(sim.place, "shelter")
            self.assertIn("slept", record["detail"])

    def test_night_menu_offers_sleep_instead_of_rest_and_nap(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60
            day = sim.action_menu()
            self.assertIn("rest", day)
            self.assertIn("nap", day)
            self.assertNotIn("sleep", day)
            sim.time_min = 22 * 60
            night = sim.action_menu()
            self.assertIn("sleep", night)
            self.assertNotIn("rest", night)
            self.assertNotIn("nap", night)

    def test_sleep_heals_and_shelter_tier_scales_it(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 2 * 60
            sim.villager.zone = "village"
            sim.villager.place = "shelter"
            sim.villager.energy = 50
            sim.villager.health = 50
            sim.villager.shelter = "tent"
            sim._resolve("sleep")
            tent = sim.villager.health
            sim.villager.health = 50
            sim.villager.shelter = "cottage"
            sim._resolve("sleep")
            self.assertGreater(tent, 50)
            self.assertGreater(sim.villager.health, tent)

    def test_rest_and_meal_heal(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.health = 50
            sim._resolve("rest")
            self.assertAlmostEqual(sim.villager.health, 50 + sim.cfg["healing"]["rest_hour"])
            sim.villager.inventory["meal"] = 1
            sim._resolve("eat")
            self.assertAlmostEqual(sim.villager.health,
                                   50 + sim.cfg["healing"]["rest_hour"] + sim.cfg["healing"]["meal"])

    def test_fire_warmth_heals_when_cold(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 2 * 60
            sim.villager.health = 50
            sim.villager.wetness = 100
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_place = ""
            sim.villager.fire_until = sim.time_min + 120
            sim._advance(60)
            self.assertGreater(sim.villager.health, 50)

    def test_sickness_rebound_restores_a_share(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60
            sim.villager.health = 50
            sim.villager.sickness = 1
            sim.villager.sickness_damage = 10
            sim._advance(60)
            damage = 1 * sim.cfg["needs"]["sickness_health_per_hour"] \
                * sim.villager.trait_effect("health_loss")
            expected = 50 - damage + (10 + damage) * sim.cfg["healing"]["rebound_share"]
            self.assertAlmostEqual(sim.villager.health, expected, places=6)
            self.assertEqual(sim.villager.sickness_damage, 0)

    def test_herbalism_scales_remedy_health(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.skills["herbalism"] = 10  # level 1
            sim.villager.inventory["salve"] = 1
            sim.villager.health = 50
            sim._resolve("treat")
            bonus = 1 + sim.cfg["healing"]["herbalism_health_per_level"]
            self.assertAlmostEqual(sim.villager.health, 50 + 5 * bonus)

    def test_herbal_tea_needs_a_fire(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.skills["herbalism"] = 10
            sim.villager.inventory["herbs"] = 1
            sim.villager.inventory["clean_water"] = 1
            self.assertEqual(sim.brew_target(), "poultice")
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_place = ""
            sim.villager.fire_until = sim.time_min + 60
            self.assertEqual(sim.brew_target(), "herbal_tea")

    def test_bandage_is_brewable_from_fiber(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["fiber"] = 2
            self.assertEqual(sim.brew_target(), "bandage")

    def test_hunger_still_wins_over_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.hunger = 10  # at the floor: the need wins over sickness
            sim.villager.inventory["wild_food"] = 1
            sim.villager.sickness = 10
            self.assertEqual(HeuristicBrain().decide(sim), "eat")

    def test_needs_are_tolerated_while_healthy(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.health = sim.villager.energy = 100
            sim.villager.thirst = sim.villager.hunger = 25
            sim.villager.inventory["clean_water"] = 1
            sim.villager.inventory["wild_food"] = 1
            self.assertNotIn(HeuristicBrain().vital(sim), ("drink", "eat"))

    def test_need_floor_still_acts_while_healthy(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.health = sim.villager.energy = 100
            sim.villager.thirst = 9  # below the floor
            sim.villager.inventory["clean_water"] = 1
            self.assertEqual(HeuristicBrain().vital(sim), "drink")

    def test_hungry_villager_cooks_grain_instead_of_roaming(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.skills["firemaking"] = 10  # cooking unlocked
            sim.villager.hunger = 10
            sim.villager.inventory["grain"] = 2
            sim.villager.inventory["sticks"] = 2
            self.assertEqual(HeuristicBrain().vital(sim), "make_fire")
            # Anywhere that is not water: light a fire where it stands.
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            self.assertEqual(HeuristicBrain().vital(sim), "make_fire")
            sim.villager.fire_zone = "forest"
            sim.villager.fire_place = "clearing"
            sim.villager.fire_until = sim.time_min + 120
            self.assertEqual(HeuristicBrain().vital(sim), "craft")

    def test_grain_porridge_needs_no_cooking_skill(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.fire_zone = "village"
            sim.villager.fire_place = "square"
            sim.villager.fire_until = sim.time_min + 120
            sim.villager.inventory["grain"] = 2
            self.assertTrue(sim.cook_allowed("grain_meal"))
            self.assertFalse(sim.cook_allowed("cooked_fish"))
            record = sim.act("craft")
            self.assertEqual(record["action"], "craft:grain_meal")
            self.assertEqual(sim.villager.inventory["meal"], 1)

    def test_a_fire_is_shared_with_anyone_at_its_place(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            lighter = sim.villagers[0]
            lighter.zone, lighter.place = "village", "square"
            other = Villager(name="Other", gender="male", weight_kg=70)
            other.zone, other.place = "village", "square"
            sim.villagers.append(other)
            sim.active = len(sim.villagers) - 1
            sim.villager = other
            self.assertFalse(sim.near_fire)
            lighter.fire_zone, lighter.fire_place = "village", "square"
            lighter.fire_until = sim.time_min + 120
            self.assertTrue(sim.near_fire)  # lit by someone else
            self.assertTrue(sim.fire_lit)

    def test_one_villager_can_keep_several_fires(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.time_min = 14 * 60
            sim.villager.inventory["sticks"] = 8
            sim.villager.zone, sim.villager.place = "village", "square"
            sim.act("make_fire")
            sim.villager.zone, sim.villager.place = "forest", "clearing"
            sim.act("make_fire")
            self.assertEqual(len(sim.fires), 2)
            self.assertTrue(sim._fire_near("village", "square"))
            self.assertTrue(sim._fire_near("forest", "clearing"))
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertEqual(len(resumed.fires), 2)

    def test_exhausted_villager_eats_before_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.health = sim.villager.energy = 5  # spent: needs come first
            sim.villager.thirst = 100
            sim.villager.hunger = 14
            sim.villager.sickness = 30
            sim.villager.inventory["wild_food"] = 1
            self.assertEqual(HeuristicBrain().vital(sim), "eat")

    def test_low_energy_restores_the_urgent_threshold(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.energy = 30
            sim.villager.thirst = 25
            sim.villager.inventory["clean_water"] = 1
            self.assertEqual(HeuristicBrain().vital(sim), "drink")

    def test_sickness_outranks_tolerable_thirst(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.health = sim.villager.energy = 100
            sim.villager.thirst = 25
            sim.villager.sickness = 30
            sim.villager.inventory["poultice"] = 1
            self.assertEqual(HeuristicBrain().vital(sim), "treat")

    def test_thirst_at_the_floor_outranks_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.health = sim.villager.energy = 100
            sim.villager.thirst = 5
            sim.villager.sickness = 30
            sim.villager.inventory["poultice"] = 1
            sim.villager.inventory["clean_water"] = 1
            self.assertEqual(HeuristicBrain().vital(sim), "drink")

    def test_farm_harvests_when_crops_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.resources["village.crops"]["amount"] = 10
            sim.act("farm")
            self.assertEqual(sim.villager.inventory["crop"], 5)

    def test_eating_fruit_yields_seeds_and_a_plant_streak(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["fruit"] = 1
            sim.villager.plant_streak = 2
            sim.villager.hunger = 50
            sim.act("eat")
            self.assertEqual(sim.villager.inventory["fruit"], 0)
            self.assertEqual(sim.villager.inventory["seeds"], 1)
            self.assertEqual(sim.villager.plant_streak, 3)
            self.assertAlmostEqual(sim.villager.hunger, 70, delta=1)

    def test_farm_plants_seeds_then_grain(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["seeds"] = 1
            sim.act("farm")
            self.assertEqual(sim.villager.inventory["seeds"], 0)
            self.assertEqual(sim.resources["village.crops"]["amount"], 3)
            sim.resources["village.crops"]["amount"] = 0
            sim.villager.inventory["grain"] = 1
            sim.act("farm")
            self.assertEqual(sim.villager.inventory["grain"], 0)
            self.assertEqual(sim.resources["village.crops"]["amount"], 4)

    def test_farm_harvests_before_planting_and_clamps_to_cap(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.resources["village.crops"]["amount"] = 10
            sim.villager.inventory["seeds"] = 1
            sim.act("farm")
            self.assertEqual(sim.villager.inventory["crop"], 5)
            self.assertEqual(sim.villager.inventory["seeds"], 1)  # harvest wins
            sim.resources["village.crops"]["cap"] = 5
            sim.resources["village.crops"]["amount"] = 4
            sim.villager.inventory["grain"] = 1
            sim.act("farm")
            self.assertEqual(sim.resources["village.crops"]["amount"], 5)

    def test_notes_seed_skills(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "notes.txt").write_text("foraging: wild plants regrow fast\n")
            sim = self.make_sim(root)
            self.assertGreater(sim.villager.skills["foraging"], 0)

    def test_notes_do_not_seed_locked_skill(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "notes.txt").write_text("engineering: bridges and mills\n")
            sim = self.make_sim(root)
            self.assertEqual(sim.villager.skills["engineering"], 0)

    def test_note_records_the_place_it_was_written(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "forest"
            sim._write_note("saw tracks in the mud")
            self.assertIn("· clearing] saw tracks in the mud", read_notes_text(root))

    def test_forest_note_is_only_read_in_the_forest(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "notes.txt").write_text("[day 1 10:00 · forest] foraging: berries grow fast\n")
            sim = self.make_sim(root)
            self.assertEqual(sim.villager.skills["foraging"], 0)
            sim.villager.zone = "forest"
            sim._discover_notes()
            self.assertGreater(sim.villager.skills["foraging"], 0)

    def test_boat_note_needs_the_boat_at_the_coast(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "notes.txt").write_text("[day 1 10:00 · boat] fishing: cast near the rocks\n")
            sim = self.make_sim(root)
            sim.villager.zone = "coast"
            sim._discover_notes()
            self.assertEqual(sim.villager.skills["fishing"], 0)
            sim.villager.boat = True
            sim._discover_notes()
            self.assertGreater(sim.villager.skills["fishing"], 0)

    def test_shelter_note_is_read_at_the_village_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "notes.txt").write_text("[day 1 10:00 · shelter] building: brace the roof\n")
            sim = self.make_sim(root)
            self.assertEqual(sim.villager.skills["building"], 0)
            sim.villager.shelter = "tent"
            sim.villager.place = "shelter"
            sim._discover_notes()
            self.assertGreater(sim.villager.skills["building"], 0)

    def test_note_is_read_once(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "forest"
            sim._write_note("foraging: ferns")
            sim._discover_notes()
            first = sim.villager.skills["foraging"]
            sim._discover_notes()
            self.assertEqual(sim.villager.skills["foraging"], first)

    def test_locked_skill_gains_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim._gain_skill("engineering", 50)
            self.assertEqual(sim.villager.skills["engineering"], 0)

    def test_engineering_levels_from_chopping_once_unlocked(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.survival_xp_multiplier = lambda: 1.0  # isolate the skill tree from survival scaling
            sim.villager.skills["building"] = 40  # building level 2 unlocks engineering
            sim.approved_skills.add("engineering")
            sim.villager.zone = "forest"
            for _ in range(12):
                sim.act("chop")
                sim.villager.inventory["wood"] = 0  # keep the carry capacity from ending the run
            self.assertGreaterEqual(sim.villager.skill_level("engineering"), 1)

    def test_state_without_new_skill_still_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = self.make_sim(root)
            first.act("rest")
            state = read_snapshot(root)
            state["villager"]["skills"].pop("engineering", None)
            write_legacy(root, state)
            resumed = Simulation(load_config(), root)
            resumed.villager.skills["building"] = 40
            resumed.approved_skills.add("engineering")
            resumed._gain_skill("engineering", 5)
            self.assertGreater(resumed.villager.skills["engineering"], 0)

    def test_rain_wets_and_clear_dries(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60  # day 1, 12:00: rain block
            self.assertEqual(sim.weather, "rain")
            sim._advance(60)
            wet = sim.villager.wetness
            self.assertGreater(wet, 0)
            sim.time_min = 6 * 60  # clear block
            self.assertEqual(sim.weather, "clear")
            sim._advance(60)
            self.assertLess(sim.villager.wetness, wet)

    def test_shelter_slows_wetting_but_still_gets_wet(self):
        wetness = {}
        for tier in (None, "tent", "cabin"):
            with tempfile.TemporaryDirectory() as folder:
                sim = self.make_sim(Path(folder))
                sim.time_min = 12 * 60
                sim.villager.shelter = tier
                sim.villager.place = "shelter" if tier else ""
                sim._advance(180)  # a full 3-hour rain block
                wetness[tier] = sim.villager.wetness
        self.assertLess(wetness["tent"], wetness[None])
        self.assertLess(wetness["cabin"], wetness["tent"])
        self.assertGreaterEqual(wetness["tent"], 50)  # a tent still leaves you wet
        self.assertGreaterEqual(wetness["cabin"], 50)

    def test_rain_wets_across_a_block_boundary(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 11 * 60 + 36  # dry block, rain starts at 12:00
            self.assertEqual(sim.weather, "clear")
            sim._advance(48)  # 24 minutes of rain
            self.assertAlmostEqual(sim.villager.wetness, 16.0)

    def test_shelter_only_covers_the_village(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60  # rain block
            sim.villager.shelter = "cabin"
            sim.villager.zone = "beach"
            sim.villager.place = "sand"
            sim._advance(60)
            self.assertAlmostEqual(sim.villager.wetness, 40.0)

    def test_rain_reads_wet_before_soaking(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60  # rain block, warm
            self.assertIn("wet", sim.conditions())
            self.assertNotIn("cold", sim.conditions())
            sim.time_min = 6 * 60  # clear block
            self.assertIn("dry", sim.conditions())

    def test_wet_villager_is_cold_even_on_a_warm_day(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60  # 29.5 C, above cold_c
            sim.villager.wetness = 60
            self.assertIn("wet", sim.conditions())
            self.assertIn("cold", sim.conditions())
            sim.villager.wetness = 10
            self.assertIn("wet", sim.conditions())  # damp still reads wet
            self.assertNotIn("cold", sim.conditions())

    def test_conditions_report_sickness_and_low_temperature(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.sickness = 5
            self.assertIn("sick", sim.conditions())
            sim.time_min = 2 * 60  # January 02:00: cold
            self.assertIn("cold", sim.conditions())

    def test_wetness_drains_energy_and_slows_walking(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 6 * 60  # clear
            sim.villager.wetness = 100
            sim.villager.energy = 100
            sim._advance(60)
            self.assertLess(sim.villager.energy, 100)
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 6 * 60
            self.assertEqual(sim.weather, "clear")
            sim.villager.traits = []  # isolate walking from persona effects
            sim.villager.wetness = 100
            record = sim.act("go:forest")
            self.assertEqual(record["minutes"], 3)  # 2 base minutes * 1.4 wet, rounded up

    def test_old_state_without_wetness_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = read_snapshot(root)
            state["villager"].pop("wetness", None)
            state.pop("conditions", None)
            write_legacy(root, state)
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.wetness, 0.0)

    def test_shelter_wet_multiplier_merges(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "world.json"
            path.write_text(json.dumps({"climate": {"shelter_wet_multiplier": {"tent": 0.5}}}))
            cfg = load_config(path)
            self.assertEqual(cfg["climate"]["shelter_wet_multiplier"]["tent"], 0.5)
            self.assertEqual(cfg["climate"]["shelter_wet_multiplier"]["cabin"], 0.6)

    def test_resources_regrow(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.resources["forest.wood"]["amount"] = 0
            sim._advance(1440)
            self.assertGreater(sim.resources["forest.wood"]["amount"], 0)


    def test_resume_continues_from_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = self.make_sim(root)
            first.run(days=1)
            saved_time = first.time_min
            saved_name = first.villager.name
            resumed = Simulation(load_config(), root, seed=999)
            self.assertEqual(resumed.time_min, saved_time)
            self.assertEqual(resumed.villager.name, saved_name)
            resumed.run(days=1)
            self.assertGreater(resumed.time_min, saved_time)

    def test_reset_starts_a_new_world(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = self.make_sim(root)
            first.run(days=1)
            fresh = Simulation(load_config(), root, seed=1, resume=False)
            self.assertLess(fresh.time_min, first.time_min)


    def test_config_reload_applies_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config_path = root / "world.json"
            config_path.write_text(json.dumps({"resources": {"forest.wood": {"amount": 10, "cap": 10, "regrow_per_day": 1}}}))
            sim = Simulation(load_config(config_path), root, seed=1, config_path=config_path)
            self.assertEqual(sim.resources["forest.wood"]["regrow_per_day"], 1)
            config_path.write_text(json.dumps({"resources": {"forest.wood": {"amount": 10, "cap": 10, "regrow_per_day": 50}}}))
            os.utime(config_path, None)
            sim._maybe_reload_config()
            self.assertEqual(sim.resources["forest.wood"]["regrow_per_day"], 50)
            self.assertEqual(sim.cfg["resources"]["forest.wood"]["regrow_per_day"], 50)


    def test_events_pruned_past_retention(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = load_config()
            sim = Simulation(config, root, seed=1)
            sim._append_log({"day": 1, "clock": "06:00", "event": "old_event"})
            sim._append_log({"day": 150, "clock": "06:00", "event": "recent_event"})
            sim.time_min = 199 * 1440
            sim._compact_memory()
            days = [r[0] for r in sim.sdb.execute("SELECT day FROM events ORDER BY id")]
            self.assertNotIn(1, days)
            self.assertIn(150, days)


    def test_state_snapshot_is_batched(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = load_config()
            config["snapshot_every"] = 100
            sim = Simulation(config, root, seed=1)
            for _ in range(5):
                sim.act("rest")
            saved = read_snapshot(root)
            self.assertLess(saved["time_min"], sim.time_min)
            sim._snapshot()
            saved = read_snapshot(root)
            self.assertEqual(saved["time_min"], sim.time_min)


    def test_control_commands(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            (root / "control").write_text("pause")
            sim._handle_control()
            self.assertTrue(sim.paused)
            (root / "control").write_text("resume")
            sim._handle_control()
            self.assertFalse(sim.paused)
            self.assertFalse((root / "control").exists())

    def test_speed_control_persists(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.assertEqual(sim.speed, 1)
            (root / "control").write_text("speed:3\n")
            sim._handle_control()
            self.assertEqual(sim.speed, 3)
            resumed = Simulation(load_config(), root, seed=1)
            self.assertEqual(resumed.speed, 3)

    def test_control_queue_handles_every_command(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            (root / "control").write_text("pause\nresume\n")
            sim._handle_control()
            self.assertTrue(sim.paused)
            sim._handle_control()
            self.assertFalse(sim.paused)
            self.assertFalse((root / "control").exists())

    def test_two_queued_approvals_are_both_applied(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.pending["recipe_a"] = {"name": "a", "kind": "recipe", "ingredients": {}, "output": {}}
            sim.pending["recipe_b"] = {"name": "b", "kind": "recipe", "ingredients": {}, "output": {}}
            (root / "control").write_text("approve:recipe_a\napprove:recipe_b\n")
            sim._handle_control()
            sim._handle_control()
            self.assertIn("recipe_a", sim.recipes)
            self.assertIn("recipe_b", sim.recipes)
            self.assertEqual(sim.pending, {})

    def test_control_dir_queues_every_command(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            queued = root / "control.d"
            queued.mkdir()
            (queued / "00000000000000000001-a.cmd").write_text("pause\n")
            (queued / "00000000000000000002-b.cmd").write_text("resume\n")
            sim._handle_control()
            self.assertTrue(sim.paused)
            sim._handle_control()
            self.assertFalse(sim.paused)
            self.assertEqual(list(queued.glob("*.cmd")), [])

    def test_remove_villager_buries_only_the_dead(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            extra = sim._spawn()
            extra.alive = False
            sim.villagers.append(extra)
            # Control commands arrive lowercased; the match must ignore case.
            (root / "control").write_text(f"remove_villager:{extra.name.upper()}\n")
            sim._handle_control()
            self.assertNotIn(extra, sim.villagers)
            self.assertIn(f"{extra.name} was buried", sim.highlights)
            self.assertTrue(sim.villager.alive)
            # The snapshot rewrites the roster table, so the row is really gone.
            rows = sim.sdb.execute(
                "SELECT COUNT(*) FROM villagers WHERE name=?", (extra.name,)).fetchone()[0]
            self.assertEqual(rows, 0)

    def test_remove_villager_refuses_the_living_and_the_last(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            extra = sim._spawn()
            sim.villagers.append(extra)
            (root / "control").write_text(f"remove_villager:{extra.name}\n")
            sim._handle_control()
            self.assertIn(extra, sim.villagers)  # alive: stays
            solo = self.make_sim(Path(folder) / "solo")
            solo.villager.alive = False
            (solo.out / "control").write_text(f"remove_villager:{solo.villager.name}\n")
            solo._handle_control()
            self.assertEqual(len(solo.villagers), 1)  # never the last row

    def test_remove_villager_prunes_kin_and_crew(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            dead = sim._spawn()
            dead.alive = False
            keeper = sim.villagers[0]
            keeper.partner = dead.name
            keeper.parents.append(dead.name)
            sim.villagers.append(dead)
            sim.mine_crew = {"lead": keeper.name, "helpers": [dead.name],
                             "joiners": {dead.name: 3}}
            (root / "control").write_text(f"remove_villager:{dead.name}\n")
            sim._handle_control()
            self.assertIsNone(keeper.partner)
            self.assertNotIn(dead.name, keeper.parents)
            self.assertEqual(sim.mine_crew["helpers"], [])
            self.assertEqual(sim.mine_crew["joiners"], {})

    def test_control_reset_rolls_a_new_villager(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            seen = set()
            for _ in range(5):
                (root / "control").write_text("reset")
                sim._handle_control()
                seen.add((sim.villager.name, sim.villager.gender, sim.villager.weight_kg, tuple(sim.villager.traits)))
            self.assertGreater(len(seen), 1)

    def test_run_keeps_reset_working_after_death(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.alive = False
            (root / "control").write_text("reset")
            sim.run(days=1)
            self.assertTrue(sim.villager.alive)

    def test_control_reset_restores_world(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.time_min = 5000
            sim.resources["forest.wood"]["amount"] = 1
            (root / "control").write_text("reset")
            sim._handle_control()
            self.assertEqual(sim.time_min, sim.cfg["day_start_hour"] * 60)
            self.assertEqual(sim.resources["forest.wood"]["amount"], sim.cfg["resources"]["forest.wood"]["amount"])

    def test_control_stop_halts_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            start = sim.time_min
            (root / "control").write_text("stop")
            sim.run(days=1)
            self.assertEqual(sim.time_min, start)


    def test_memory_indexes_and_recalls(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            self.assertGreaterEqual(len(sim.recall("rest")), 1)

    def test_recall_tolerates_bad_query(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.act("rest")
            self.assertEqual(sim.recall('" - * AND'), [])

    def test_memory_uses_wal(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.assertEqual(sim.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_compaction_is_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = load_config()
            config["memory"] = {"month_days": 1, "retention_days": 1}
            sim = Simulation(config, root, seed=1)
            sim.act("rest")
            sim._advance(3 * 1440)
            sim.act("rest")
            sim._compact_memory()
            sim._compact_memory()
            summaries = sim.db.execute(
                "SELECT count(*) FROM memory WHERE kind='summary' AND day=1"
            ).fetchone()[0]
            self.assertEqual(summaries, 1)
            events = sim.db.execute(
                "SELECT count(*) FROM memory WHERE kind='event' AND day=1"
            ).fetchone()[0]
            self.assertEqual(events, 0)


    def test_event_records_include_name_and_detail(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            record = sim.act("rest")
            self.assertEqual(record["name"], sim.villager.name)
            self.assertIn("rested", record["detail"])
            self.assertGreaterEqual(len(sim.recall("rested")), 1)

    def test_walk_logs_minutes_and_meters(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.traits = []  # isolate walking from persona effects
            self.assertEqual(sim.weather, "clear")  # pinned: the walk test needs clear weather
            record = sim.act("go:forest")
            self.assertEqual(record["minutes"], 2)
            self.assertIn("(2 min)", record["detail"])
            self.assertEqual(record["distance"], 40.0)


class RecipeTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_collect_gathers_zone_materials(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.act("collect")
            self.assertGreater(sim.villager.inventory["sticks"], 0)
            sim.villager.zone = "beach"
            sim.act("collect")  # stones on the sand
            self.assertGreater(sim.villager.inventory["stones"], 0)
            sim.villager.place = "waterline"
            sim.act("collect")  # shells at the waterline
            self.assertGreater(sim.villager.inventory["shells"], 0)

    def test_axe_recipe_consumes_new_materials(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"wood": 2, "sticks": 2, "stones": 1})
            sim.act("craft_axe")
            self.assertTrue(sim.villager.axe)
            self.assertEqual(sim.villager.inventory["wood"], 0)
            self.assertEqual(sim.villager.inventory["sticks"], 0)
            self.assertEqual(sim.villager.inventory["stones"], 0)

    def test_crafted_axe_starts_with_full_durability(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"wood": 2, "sticks": 2, "stones": 1})
            sim.act("craft_axe")
            self.assertEqual(sim.villager.durability["axe"], TOOL_DURABILITY["axe"])

    def test_chop_wears_the_axe_and_it_breaks_at_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.axe = True
            sim.villager.durability["axe"] = 4
            sim.act("chop")
            self.assertEqual(sim.villager.durability["axe"], 2)
            sim.act("chop")
            self.assertFalse(sim.villager.axe)
            self.assertNotIn("axe", sim.villager.durability)
            self.assertIn("the axe broke", sim.highlights)

    def test_repair_restores_axe_in_its_repair_period(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.axe = True
            sim.villager.durability["axe"] = 2
            sim.villager.inventory.update({"wood": 2, "sticks": 2, "stones": 1})
            self.assertEqual(sim.repair_target(), "axe")
            sim.act("repair")
            self.assertEqual(sim.villager.durability["axe"], TOOL_DURABILITY["axe"])
            self.assertEqual(sim.villager.inventory["wood"], 0)
            self.assertEqual(sim.villager.inventory["stones"], 0)

    def test_repair_cost_scales_with_damage(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.axe = True
            sim.villager.durability["axe"] = 10  # half worn
            self.assertEqual(sim.repair_cost("axe"), {"wood": 1, "sticks": 1, "stones": 1})
            sim.villager.durability["axe"] = 2  # nearly broken
            self.assertEqual(sim.repair_cost("axe"), {"wood": 2, "sticks": 2, "stones": 1})

    def test_brain_repairs_a_worn_axe(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.axe = True
            sim.villager.boat = sim.villager.spear = True
            sim.villager.fishing_rod = sim.villager.knife = True
            sim.villager.shelter = "tent"
            sim.villager.durability["axe"] = 2
            sim.villager.inventory.update({"wood": 2, "sticks": 2, "stones": 1})
            self.assertEqual(HeuristicBrain().decide(sim), "repair")

    def test_repair_target_is_none_above_the_repair_period(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.axe = True
            sim.villager.durability["axe"] = TOOL_DURABILITY["axe"]
            self.assertIsNone(sim.repair_target())

    def test_old_state_equips_durability_on_load(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.axe = True
            sim._snapshot()
            data = read_snapshot(root)
            data["villager"].pop("durability")
            write_legacy(root, data)
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.durability["axe"], TOOL_DURABILITY["axe"])

    def test_craft_cooks_meal(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.skills["firemaking"] = 10  # firemaking level 1 unlocks cooking
            sim.villager.fire_zone = "village"
            sim.villager.fire_until = sim.time_min + 60
            sim.villager.inventory.update({"fish": 1, "sticks": 1})
            sim.villager.knife = True
            sim.act("craft")
            self.assertEqual(sim.villager.inventory["meal"], 1)
            self.assertEqual(sim.villager.inventory["fish"], 0)
            self.assertEqual(sim.villager.meals_cooked, 1)

    def test_grain_cooks_into_meal(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.skills["firemaking"] = 10
            sim.villager.fire_zone = "village"
            sim.villager.fire_until = sim.time_min + 60
            sim.villager.inventory.update({"grain": 2})
            sim.act("craft")
            self.assertEqual(sim.villager.inventory["meal"], 1)
            self.assertEqual(sim.villager.inventory["grain"], 0)

    def test_craft_does_not_cook_without_fire_or_cooking_skill(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"fish": 1, "sticks": 1})
            sim.act("craft")  # no fire, no firemaking
            self.assertEqual(sim.villager.inventory["meal"], 0)
            self.assertEqual(sim.villager.inventory["fish"], 1)
            sim.villager.fire_zone = "village"
            sim.villager.fire_until = sim.time_min + 60
            sim.act("craft")  # fire but cooking still locked
            self.assertEqual(sim.villager.inventory["meal"], 0)

    def test_make_fire_lights_and_grants_firemaking(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.inventory["sticks"] = 2
            sim.act("make_fire")
            self.assertEqual(sim.villager.inventory["sticks"], 0)
            self.assertTrue(sim.near_fire)
            self.assertGreater(sim.villager.skills["firemaking"], 0)

    def test_make_fire_refused_at_sea(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "coast"
            sim.villager.place = "sea"
            sim.villager.boat = True
            sim.villager.inventory["sticks"] = 2
            sim.act("make_fire")
            self.assertFalse(sim.fire_lit)
            self.assertEqual(sim.villager.inventory["sticks"], 2)

    def test_make_fire_refused_on_water_terrain(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            conn = sqlite3.connect(root / "map.db")
            conn.execute("CREATE TABLE map_cells (x INTEGER, y INTEGER, terrain TEXT, PRIMARY KEY(x, y))")
            conn.execute("INSERT INTO map_cells VALUES (?, ?, ?)", (*PLACE_CELLS["sand"], "fresh_water"))
            conn.commit()
            conn.close()
            sim.villager.zone = "beach"
            sim.villager.place = "sand"
            sim.villager.inventory["sticks"] = 2
            sim.act("make_fire")
            self.assertFalse(sim.fire_lit)
            self.assertEqual(sim.villager.inventory["sticks"], 2)

    def test_fire_expires(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_until = sim.time_min + 10
            self.assertTrue(sim.fire_lit)
            sim.act("rest")  # 60 minutes
            self.assertFalse(sim.fire_lit)
            self.assertEqual(sim.villager.fire_zone, "")

    def test_fire_warms_and_dries(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.wetness = 80
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_until = sim.time_min + 600
            self.assertNotIn("cold", sim.conditions())
            sim.act("rest")
            self.assertLess(sim.villager.wetness, 80)

    def test_cook_achievement_requires_cooking(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["meal"] = 1
            sim._check_achievements()
            self.assertNotIn("Cook", sim.villager.achievements)
            sim.villager.meals_cooked = 1
            sim._check_achievements()
            self.assertIn("Cook", sim.villager.achievements)

    def test_old_state_without_fire_fields_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = self.make_sim(root)
            first.act("rest")
            state = read_snapshot(root)
            for key in ("fire_zone", "fire_until", "meals_cooked"):
                state["villager"].pop(key, None)
            write_legacy(root, state)
            resumed = Simulation(load_config(), root)
            self.assertEqual(resumed.villager.fire_zone, "")
            self.assertFalse(resumed.fire_lit)

    def test_decide_does_not_relight_a_lit_fire(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.wetness = 80  # cold if there were no fire
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_until = sim.time_min + 600
            sim.villager.inventory["sticks"] = 2
            self.assertNotEqual(HeuristicBrain().decide(sim), "make_fire")

    def test_eat_prefers_meal(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.hunger = 10
            sim.villager.inventory.update({"meal": 1, "wild_food": 1})
            sim.act("eat")
            self.assertEqual(sim.villager.inventory["meal"], 0)
            self.assertEqual(sim.villager.inventory["wild_food"], 1)
            self.assertGreater(sim.villager.hunger, 60)

    def test_experiment_proposes_without_consuming(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"wild_food": 2, "sticks": 2})
            before = dict(sim.villager.inventory)
            record = sim.act("experiment")
            self.assertEqual(record["action"], "experiment")
            self.assertEqual(len(sim.pending), 1)
            self.assertEqual(sim.villager.inventory, before)
            recipe = next(iter(sim.pending.values()))
            self.assertEqual(recipe["kind"], "cook")
            self.assertIn("meal", recipe["output"])

    def test_experiment_does_not_duplicate(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"wild_food": 2, "sticks": 2})
            sim.act("experiment")
            recipe_ids = [key for key in sim.pending if key.startswith("recipe_")]
            sim.act("experiment")
            self.assertEqual([key for key in sim.pending if key.startswith("recipe_")], recipe_ids)

    def test_approve_and_reject_via_control(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "village"
            sim.villager.inventory.update({"wild_food": 1, "sticks": 1})
            sim.act("experiment")
            approved = next(iter(sim.pending))
            (root / "control").write_text(f"approve:{approved}")
            sim._handle_control()
            self.assertIn(approved, sim.recipes)
            self.assertEqual(sim.pending, {})
            for item in sim.villager.inventory:
                sim.villager.inventory[item] = 0
            sim.villager.inventory.update({"shells": 1, "wood": 1})
            sim.act("experiment")
            rejected = next(iter(sim.pending))
            (root / "control").write_text(f"reject:{rejected}")
            sim._handle_control()
            self.assertNotIn(rejected, sim.recipes)
            self.assertEqual(sim.pending, {})

    def test_reset_clears_recipes_and_pending(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "village"
            sim.villager.inventory.update({"wild_food": 1, "sticks": 1})
            sim.act("experiment")
            (root / "control").write_text("reset")
            sim._handle_control()
            self.assertEqual(sim.pending, {})
            self.assertEqual(set(sim.recipes), set(RECIPES))

    def test_resume_keeps_recipes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "village"
            sim.villager.inventory.update({"wild_food": 1, "sticks": 1})
            sim.act("experiment")
            approved = next(iter(sim.pending))
            (root / "control").write_text(f"approve:{approved}")
            sim._handle_control()
            resumed = self.make_sim(root)
            self.assertIn(approved, resumed.recipes)

    def test_old_food_item_migrates_to_wild_food(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = read_snapshot(root)
            villager = state["villager"]
            villager["inventory"].pop("wild_food", None)
            villager["inventory"]["food"] = 3
            villager["freshness"]["food"] = 40.0
            villager["storage"]["food"] = 2
            villager["storage_freshness"]["food"] = 60.0
            state["recipes"]["keepsake"] = {"name": "keepsake", "kind": "cook",
                                            "ingredients": {"food": 1}, "output": {"meal": 1}}
            write_legacy(root, state)
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.inventory["wild_food"], 3)
            self.assertNotIn("food", resumed.villager.inventory)
            self.assertEqual(resumed.villager.freshness["wild_food"], 40.0)
            self.assertEqual(resumed.villager.storage["wild_food"], 2)
            self.assertNotIn("food", resumed.villager.storage_freshness)
            self.assertEqual(resumed.recipes["keepsake"]["ingredients"], {"wild_food": 1})
            self.assertEqual(resumed.recipes["keepsake"]["output"], {"meal": 1})

    def test_old_state_without_recipe_fields_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = read_snapshot(root)
            state.pop("recipes", None)
            state.pop("pending", None)
            state.pop("materials", None)
            state.pop("dismissed", None)
            for key in ("forest.sticks", "beach.stones", "beach.shells"):
                state["resources"].pop(key, None)
                state["config"]["resources"].pop(key, None)
            for item in ("sticks", "stones", "shells", "meal"):
                state["villager"]["inventory"].pop(item, None)
            state["villager"].pop("raw_streak", None)
            state["villager"].pop("plant_streak", None)
            state["villager"].pop("sickness", None)
            write_legacy(root, state)
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.raw_streak, 0)
            self.assertEqual(resumed.villager.plant_streak, 0)
            self.assertEqual(resumed.villager.sickness, 0.0)
            resumed.villager.zone = "forest"
            resumed.act("collect")
            self.assertGreater(resumed.villager.inventory["sticks"], 0)

    def test_achievement_set_and_history_cap(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            for i in range(25):
                sim.set_achievement(f"a{i}")
            self.assertEqual(sim.villager.achievement, "a24")
            self.assertEqual(len(sim.villager.achievements), 20)
            self.assertEqual(sim.villager.achievements[0], "a5")

    def test_achievement_persistence_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.set_achievement("first")
            sim._snapshot()
            state = read_snapshot(root)
            self.assertEqual(state["villager"]["achievement"], "first")
            self.assertIn("first", state["villager"]["achievements"])
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.achievement, "first")
            self.assertIn("first", resumed.villager.achievements)


class HuntFishToolTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_hunt_needs_a_method_and_spear_wins_over_chance(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "trail"
            sim.act("hunt")
            self.assertEqual(sim.villager.inventory["meat"], 0)
            sim.villager.spear = True
            for _ in range(5):
                sim.act("hunt")
                if sim.villager.inventory["meat"] > 0:
                    break
            self.assertGreater(sim.villager.inventory["meat"], 0)
            self.assertLess(sim.villager.durability["spear"], TOOL_DURABILITY["spear"])

    def test_trap_hunt_spends_materials_without_a_tool(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "trail"
            sim.villager.inventory["sticks"] = 2
            sim.villager.inventory["fiber"] = 2
            sim.rng.random = lambda: 0.0  # force the kill
            sim.act("hunt:trap")
            self.assertGreater(sim.villager.inventory["meat"], 0)
            self.assertEqual(sim.villager.inventory["sticks"], 1)
            self.assertEqual(sim.villager.inventory["fiber"], 1)

    def test_hunt_chance_rises_with_hunting_skill(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            low = sim._hunt_chance("trap")
            self.assertEqual(low, HUNT_METHODS["trap"]["base"])
            sim.villager.skills["hunting"] = 10 ** 7  # level 100, the cap
            self.assertEqual(sim._hunt_chance("trap"), MAX_HUNT_CHANCE)
            self.assertGreater(sim._hunt_chance("trap"), low)

    def test_fish_needs_a_rod_and_wears_both_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "coast"
            sim.villager.place = "sea"
            sim.villager.boat = True
            sim.act("fish")  # no rod
            self.assertEqual(sim.villager.inventory["fish"], 0)
            sim.villager.fishing_rod = True
            sim.act("fish")
            self.assertGreater(sim.villager.inventory["fish"], 0)
            self.assertLess(sim.villager.durability["boat"], TOOL_DURABILITY["boat"])
            self.assertLess(sim.villager.durability["fishing_rod"], TOOL_DURABILITY["fishing_rod"])

    def test_fish_without_a_rod_does_not_walk_to_the_sea(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "coast"
            sim.villager.place = "shore"
            sim.villager.boat = True
            sim.act("fish")
            self.assertEqual(sim.villager.place, "shore")

    def paint(self, sim: Simulation, root: Path, place: str, terrain: str) -> None:
        import sqlite3
        path = root / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE IF NOT EXISTS map_cells "
                     "(x INTEGER, y INTEGER, terrain TEXT, PRIMARY KEY(x, y))")
        conn.execute("INSERT OR REPLACE INTO map_cells VALUES (?, ?, ?)",
                     (*PLACE_CELLS[place], terrain))
        conn.commit()
        conn.close()
        sim.map_db_path = path

    def fisher(self, root: Path, zone: str, place: str, terrain: str | None = None) -> Simulation:
        sim = self.make_sim(root)
        sim.villager.traits = []  # yield 1.0: exact catches
        sim.villager.boat = sim.villager.fishing_rod = True
        sim.villager.zone, sim.villager.place = zone, place
        if terrain:
            self.paint(sim, root, place, terrain)
        return sim

    def test_shallow_water_yields_one_fish(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.fisher(Path(folder), "beach", "sand", "fresh_water")
            sim.act("fish")
            self.assertEqual(sim.villager.inventory["fish"], 1)

    def test_river_yields_two_fish(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.fisher(Path(folder), "forest", "trail", "river")
            sim.act("fish")
            self.assertEqual(sim.villager.inventory["fish"], 2)

    def test_deep_water_yields_three_fish(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.fisher(Path(folder), "beach", "sand", "sea")
            sim.act("fish")
            self.assertEqual(sim.villager.inventory["fish"], 3)

    def test_sea_place_stays_deep_without_a_map(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.fisher(Path(folder), "coast", "sea")
            sim.act("fish")
            self.assertEqual(sim.villager.inventory["fish"], 3)

    def test_fish_menu_follows_water_not_the_coast_zone(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.fisher(Path(folder), "beach", "sand", "fresh_water")
            self.assertIn("fish", sim.action_menu())

    def test_no_fish_menu_on_dry_land(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.fisher(Path(folder), "beach", "waterline")
            self.assertNotIn("fish", sim.action_menu())

    def test_dry_place_walks_to_water_instead_of_catching(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.fisher(Path(folder), "village", "square")
            sim.act("fish")
            self.assertEqual(sim.villager.inventory.get("fish", 0), 0)
            self.assertEqual(sim.villager.zone, "coast")

    def test_hungry_brain_chooses_fish_not_a_coast_walk(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.fisher(Path(folder), "forest", "clearing")
            sim.villager.hunger = 10
            sim.villager.thirst = 100
            sim.db.execute("INSERT INTO memory(text, day, kind) VALUES ('fish', 1, 'event')")
            sim.db.commit()
            self.assertEqual(HeuristicBrain().vital(sim), "fish")

    def _cook_setup(self, sim):
        sim.villager.zone = "village"
        sim.villager.skills["firemaking"] = 10  # cooking unlocked
        sim.villager.fire_zone = "village"
        sim.villager.fire_until = sim.time_min + 60
        sim.villager.inventory.update({"meat": 1, "sticks": 1})

    def test_cooking_meat_needs_a_sharp_tool(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self._cook_setup(sim)
            sim.act("craft")
            self.assertEqual(sim.villager.inventory["meal"], 0)
            self.assertEqual(sim.villager.inventory["meat"], 1)

    def test_sharp_stone_is_spent_to_cook(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self._cook_setup(sim)
            sim.villager.inventory["stones"] = 2
            sim.act("craft")
            self.assertEqual(sim.villager.inventory["meal"], 1)
            self.assertEqual(sim.villager.inventory["stones"], 1)

    def test_sharp_stone_is_not_spent_when_there_is_no_fire(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.skills["firemaking"] = 10
            sim.villager.spear = sim.villager.fishing_rod = sim.villager.knife = True
            sim.villager.inventory.update({"meat": 1, "sticks": 1, "stones": 2})
            sim.act("craft")  # no fire: the sharp check comes after the fire skip
            self.assertEqual(sim.villager.inventory["meal"], 0)
            self.assertEqual(sim.villager.inventory["stones"], 2)
            self.assertNotIn("knife", sim.villager.durability)  # the knife was not used

    def test_knife_wears_when_cooking(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self._cook_setup(sim)
            sim.villager.knife = True
            sim.act("craft")
            self.assertEqual(sim.villager.inventory["meal"], 1)
            self.assertLess(sim.villager.durability["knife"], TOOL_DURABILITY["knife"])

    def test_knife_breaking_on_its_last_use_still_cooks(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self._cook_setup(sim)
            sim.villager.knife = True
            sim.villager.durability["knife"] = 1  # exactly one use left
            sim.act("craft")
            self.assertEqual(sim.villager.inventory["meal"], 1)
            self.assertFalse(sim.villager.knife)

    def test_craft_makes_the_new_gear(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory.update({"wood": 1, "sticks": 4, "stones": 2, "shells": 1})
            sim.act("craft")
            self.assertTrue(sim.villager.spear)
            sim.act("craft")
            self.assertTrue(sim.villager.fishing_rod)
            sim.act("craft")
            self.assertTrue(sim.villager.knife)

    def test_brain_crafts_a_missing_spear(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60  # warm midday
            sim.villager.zone = "village"
            sim.villager.inventory.update({"wood": 1, "sticks": 2, "stones": 1, "shells": 1})
            sim.actions.add("craft")
            self.assertEqual(HeuristicBrain().decide(sim), "craft")

    def test_raw_meat_is_still_edible_without_a_knife(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.hunger = 20
            sim.villager.inventory["meat"] = 1
            sim.act("eat")
            self.assertEqual(sim.villager.inventory["meat"], 0)
            self.assertEqual(sim.villager.raw_streak, 1)


class AchievementTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_achievement_unlocks_when_condition_holds(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.axe = True
            sim.act("rest")
            self.assertIn("Axe in hand", sim.villager.achievements)
            self.assertTrue(sim.villager.achievement.startswith("Axe in hand"))

    def test_achievement_unlocks_only_once(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.axe = True
            sim._check_achievements()
            sim._check_achievements()
            self.assertEqual(sim.villager.achievements.count("Axe in hand"), 1)

    def test_achievement_persists_and_does_not_retrigger(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.axe = True
            sim.act("rest")
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertIn("Axe in hand", resumed.villager.achievements)
            resumed._check_achievements()
            self.assertEqual(resumed.villager.achievements.count("Axe in hand"), 1)

    def test_survivor_after_a_week(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 8 * 1440
            sim.act("rest")
            self.assertIn("Survivor", sim.villager.achievements)

    def test_achievement_is_logged_as_event(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.axe = True
            sim.act("rest")
            events = [json.loads(line) for line in read_event_lines(root)]
            self.assertTrue(any(e.get("event") == "achievement" and e.get("achievement") == "Axe in hand"
                                for e in events))

    def test_inventor_unlocks_on_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "village"
            sim.villager.inventory.update({"wild_food": 1, "sticks": 1})
            sim.act("experiment")
            proposal_id = next(iter(sim.pending))
            (root / "control").write_text(f"approve:{proposal_id}")
            sim._handle_control()
            self.assertIn("Inventor", sim.villager.achievements)


class MaterialTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def explore(self, sim: Simulation) -> tuple[str, dict]:
        sim.act("explore")
        proposal_id = next(iter(sim.pending))
        return proposal_id, dict(sim.pending[proposal_id])

    def test_explore_proposes_without_collecting(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            before = dict(sim.villager.inventory)
            record = sim.act("explore")
            self.assertEqual(record["action"], "explore")
            proposal = next(iter(sim.pending.values()))
            self.assertEqual(proposal["kind"], "material")
            self.assertEqual(proposal["zone"], "forest")
            self.assertNotIn(proposal["resource"], [key for key, _ in sim.materials["forest"]])
            self.assertEqual(sim.villager.inventory, before)

    def test_approve_adds_material_and_collect_gathers_it(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "forest"
            proposal_id, proposal = self.explore(sim)
            (root / "control").write_text(f"approve:{proposal_id}")
            sim._handle_control()
            self.assertIn(proposal["resource"], [key for key, _ in sim.materials["forest"]])
            self.assertEqual(sim.pending, {})
            sim.resources[proposal["resource"]]["amount"] = 10
            before = sim.villager.inventory.get(proposal["item"], 0)
            sim.act("collect")
            self.assertGreater(sim.villager.inventory.get(proposal["item"], 0), before)

    def test_reject_dismisses_and_is_not_reproposed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "forest"
            proposal_id, _ = self.explore(sim)
            (root / "control").write_text(f"reject:{proposal_id}")
            sim._handle_control()
            self.assertIn(proposal_id, sim.dismissed)
            self.assertNotIn(proposal_id, [pid for pid, _, _ in sim._material_candidates("forest")])

    def test_explore_does_not_repropose_pending_or_approved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "forest"
            proposal_id, proposal = self.explore(sim)
            sim.act("explore")
            self.assertEqual(sim.pending[proposal_id], proposal)
            (root / "control").write_text(f"approve:{proposal_id}")
            sim._handle_control()
            sim.act("explore")
            self.assertNotIn(proposal_id, sim.pending)

    def test_materials_and_dismissed_persist(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "forest"
            approved_id, approved = self.explore(sim)
            (root / "control").write_text(f"approve:{approved_id}")
            sim._handle_control()
            sim.villager.zone = "beach"
            sim.villager.place = "waterline"
            rejected_id, _ = self.explore(sim)
            (root / "control").write_text(f"reject:{rejected_id}")
            sim._handle_control()
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertIn(approved["resource"], [key for key, _ in resumed.materials["forest"]])
            self.assertIn(rejected_id, resumed.dismissed)

    def test_reset_restores_baseline_materials(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.materials["forest"].append(["forest.fiber", "fiber"])
            sim.dismissed.append("material_forest_fiber")
            (root / "control").write_text("reset")
            sim._handle_control()
            self.assertNotIn("forest.fiber", [key for key, _ in sim.materials["forest"]])
            self.assertEqual(sim.dismissed, [])

    def test_harvest_resources_are_not_material_candidates(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            resources = {key for _, key, _ in sim._material_candidates("forest")}
            self.assertNotIn("forest.wood", resources)
            self.assertNotIn("forest.wild_food", resources)
            self.assertIn("forest.fiber", resources)


class ShelterTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def build_until_done(self, sim: Simulation, limit: int = 20) -> None:
        for _ in range(limit):
            if sim.villager.shelter:
                return
            sim.act("build_shelter")

    def test_build_tent_consumes_materials(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            self.build_until_done(sim)
            self.assertEqual(sim.villager.shelter, "tent")
            self.assertEqual(sim.villager.inventory["sticks"], 0)
            self.assertEqual(sim.villager.inventory["stones"], 0)
            self.assertAlmostEqual(sim.villager.durability["shelter"], SHELTER_DURABILITY["tent"], delta=1)

    def test_villager_explores_for_materials_then_builds_a_cabin(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60  # warm midday: weather does not steer the brain
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.skills["building"] = 10  # building level 1
            sim.villager.hammer = True
            sim.villager.cart = True  # so the cart build does not preempt the shelter
            sim.villager.axe = sim.villager.boat = True
            sim.villager.spear = sim.villager.fishing_rod = sim.villager.knife = True
            sim.known_shelters.add("cabin")
            sim.actions.add("build_shelter")
            # Short of the cabin's materials: it works toward them instead of idling.
            sim.villager.inventory["wood"] = 0
            first = HeuristicBrain().decide(sim)
            self.assertNotEqual(first, "build_shelter")
            self.assertTrue(first.startswith(("go:", "chop", "gather", "collect", "explore")),
                            first)
            # With the materials in hand it starts the cabin project and works on it.
            sim.villager.inventory.update({"wood": 10, "sticks": 4})
            self.assertEqual(HeuristicBrain().decide(sim), "build_shelter")
            sim.act("build_shelter")
            self.assertEqual(sim.shelter_project["variant"], "cabin")
            self.assertEqual(sim.shelter_project["phase"], "build")
            self.assertEqual(sim.shelter_project["progress_min"], 60)

    def test_camping_shelter_lasts_three_days(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.shelter_project = {"variant": "bush_tent", "name": "bush tent", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 120, "lead": sim.villager.name,
                                   "helpers": [], "camping": True}
            sim._finish_shelter()
            self.assertAlmostEqual(sim.villager.durability["shelter"],
                                   CAMPING_SHELTER_DURABILITY)
            self.assertAlmostEqual(CAMPING_SHELTER_DURABILITY,
                                   3 * sim.cfg["wear"]["shelter_per_day"])

    def test_main_shelter_keeps_variant_durability(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.shelter_project = {"variant": "tent", "name": "tent", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 240, "lead": sim.villager.name,
                                   "helpers": []}
            sim._finish_shelter()
            self.assertEqual(sim.villager.durability["shelter"], SHELTER_DURABILITY["tent"])

    def test_shelter_durability_decays_per_day_and_camping_lasts_three_days(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.shelter_project = {"variant": "tent", "name": "tent", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 240, "lead": sim.villager.name,
                                   "helpers": []}
            sim._finish_shelter()
            self.assertEqual(sim.villager.durability["shelter"], SHELTER_DURABILITY["tent"])
            sim._wear_shelter(sim.villager, 24)  # one in-game day of exposure
            self.assertAlmostEqual(
                sim.villager.durability["shelter"],
                SHELTER_DURABILITY["tent"] - sim.cfg["wear"]["shelter_per_day"])
            # A camping shelter lasts exactly three days, then collapses.
            sim.villager.shelter = "bush_tent"
            sim.villager.durability["shelter"] = CAMPING_SHELTER_DURABILITY
            sim._wear_shelter(sim.villager, 72)
            self.assertIsNone(sim.villager.shelter)
            self.assertNotIn("shelter", sim.villager.durability)

    def test_shelter_wears_and_collapses_at_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.shelter = "tent"
            sim.villager.durability["shelter"] = 0.01
            sim.villager.place = "shelter"
            sim.act("rest")
            self.assertIsNone(sim.villager.shelter)
            self.assertNotIn("shelter", sim.villager.durability)
            self.assertEqual(sim.villager.place, "square")
            self.assertIn("the tent shelter collapsed", sim.highlights)

    def test_collapsed_shelter_clears_the_household_cell(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.shelter = "tent"
            sim.villager.durability["shelter"] = 0.01
            sim.villager.shelter_cell = (5, 5)
            helper = sim._spawn()
            helper.shelter_cell = (5, 5)  # same household cell
            sim.villagers.append(helper)
            outsider = sim._spawn()
            outsider.shelter_cell = (9, 9)
            sim.villagers.append(outsider)
            sim._wear_shelter(sim.villager, 24)
            # A collapsed shelter leaves no cell behind: the map must not keep
            # drawing a shelter nobody has.
            self.assertIsNone(sim.villager.shelter_cell)
            self.assertIsNone(helper.shelter_cell)
            self.assertEqual(outsider.shelter_cell, (9, 9))

    def test_old_save_shelter_gets_durability_on_load(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.shelter = "cabin"
            sim._snapshot()
            data = read_snapshot(root)
            for entry in [data["villager"], *data["villagers"]]:
                entry.pop("durability", None)
            write_legacy(root, data)
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.durability["shelter"], SHELTER_DURABILITY["cabin"])

    def test_stale_shelter_cell_is_dropped_on_load(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.shelter_cell = (5, 5)  # no shelter variant: stale
            sim._snapshot()
            self.assertIsNone(self.make_sim(root).villager.shelter_cell)
            # A helper's shared cell survives while an occupant holds the shelter.
            sim.villager.shelter = "tent"
            sim.villager.shelter_cell = (5, 5)
            helper = sim._spawn()
            helper.shelter_cell = (5, 5)
            sim.villagers.append(helper)
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.shelter_cell, (5, 5))
            self.assertEqual(next(v for v in resumed.villagers
                                  if v.name == helper.name).shelter_cell, (5, 5))

    def test_repair_restores_the_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.shelter = "tent"
            sim.villager.durability["shelter"] = 1
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            sim.act("repair")
            self.assertAlmostEqual(sim.villager.durability["shelter"], SHELTER_DURABILITY["tent"], delta=1)
            self.assertEqual(sim.villager.inventory["sticks"], 0)
            self.assertEqual(sim.villager.inventory["stones"], 0)

    def test_repairing_a_hut_needs_a_hammer(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.shelter = "driftwood_hut"
            self.assertEqual(sim.repair_tool("shelter"), "hammer")
            sim.villager.shelter = "tent"
            self.assertIsNone(sim.repair_tool("shelter"))  # small shelters need none
            sim.villager.shelter = "driftwood_hut"
            sim.villager.durability["shelter"] = 1
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory.update({"driftwood": 8, "sticks": 5})
            sim.act("repair")
            self.assertLess(sim.villager.durability["shelter"], SHELTER_DURABILITY["driftwood_hut"])
            sim.villager.hammer = True
            sim.villager.durability["shelter"] = 1
            sim.act("repair")
            self.assertAlmostEqual(sim.villager.durability["shelter"],
                                   SHELTER_DURABILITY["driftwood_hut"], delta=1)

    def test_brain_crafts_a_hammer_before_repairing_a_hut(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.zone = "village"
            sim.villager.axe = sim.villager.boat = sim.villager.spear = True
            sim.villager.fishing_rod = sim.villager.knife = True
            sim.villager.shelter = "driftwood_hut"
            sim.villager.durability["shelter"] = 1
            sim.villager.inventory.update({"wood": 2, "stones": 2})
            sim.actions.add("craft")
            self.assertEqual(HeuristicBrain().decide(sim), "craft")

    def test_build_event_names_the_tier(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            record = sim.act("build_shelter")
            self.assertEqual(record["action"], "build_shelter:tent")
            self.assertIn("worked on the tent", record["detail"])

    def test_cabin_needs_building_level(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.shelter = "tent"
            sim.villager.inventory.update({"wood": 10, "sticks": 4})
            sim.act("build_shelter")
            self.assertEqual(sim.villager.shelter, "tent")

    def test_upgrade_to_cabin_with_skill(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.shelter = "tent"
            sim.villager.skills["building"] = 10  # building level 1
            sim.villager.hammer = True
            sim.villager.inventory.update({"wood": 10, "sticks": 4})
            sim.known_shelters.add("cabin")
            for _ in range(20):
                if sim.villager.shelter == "cabin":
                    break
                sim.act("build_shelter")
            self.assertEqual(sim.villager.shelter, "cabin")

    def test_tiers_cannot_be_skipped(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.skills["building"] = 10
            sim.villager.inventory.update({"wood": 10, "sticks": 4})
            sim.act("build_shelter")
            self.assertIsNone(sim.villager.shelter)

    def test_sleep_energy_varies_by_shelter(self):
        energies = {}
        for tier in (None, "tent", "cabin", "cottage"):
            with tempfile.TemporaryDirectory() as folder:
                sim = self.make_sim(Path(folder))
                sim.time_min = 22 * 60
                sim.villager.energy = 30
                sim.villager.shelter = tier
                sim.villager.place = "shelter" if tier else ""
                sim.act("sleep")
                energies[tier] = sim.villager.energy
        self.assertLess(energies[None], energies["tent"])
        self.assertLess(energies["tent"], energies["cabin"])
        self.assertLess(energies["cabin"], energies["cottage"])

    def test_sleep_rate_is_config_driven(self):
        config = load_config()
        config["energy"]["sleep_shelter_hour"]["tent"] = config["energy"]["sleep_hour"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sheltered = Simulation(config, root / "a", seed=1)
            plain = Simulation(config, root / "b", seed=1)
            for sim, tier in ((sheltered, "tent"), (plain, None)):
                sim.time_min = 22 * 60
                sim.villager.energy = 30
                sim.villager.shelter = tier
                sim.villager.place = "shelter" if tier else ""
                sim.act("sleep")
        self.assertEqual(sheltered.villager.energy, plain.villager.energy)

    def test_cottage_needs_clay_discovery(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60  # warm midday, so cold does not steer the brain
            sim.villager.axe = True
            sim.villager.boat = True
            sim.villager.spear = True
            sim.villager.fishing_rod = True
            sim.villager.knife = True
            sim.villager.hammer = True
            sim.villager.shelter = "cabin"
            sim.villager.skills["building"] = 40  # building level 2
            sim.villager.zone = "beach"
            sim.villager.inventory["wood"] = 16
            sim.known_shelters.add("cottage")
            sim._know_zone("beach")
            brain = HeuristicBrain()
            self.assertEqual(brain.decide(sim), "go:waterline")  # clay lives at the waterline
            sim.villager.place = "waterline"
            self.assertEqual(brain.decide(sim), "explore")  # clay not approved yet
            sim.materials["beach"].append(["beach.clay", "clay"])  # dashboard approve writes this
            self.assertEqual(brain.decide(sim), "collect")
            sim.villager.inventory["clay"] = 4
            sim.villager.zone = "village"
            sim.actions.add("build_shelter")
            self.assertEqual(brain.decide(sim), "build_shelter")

    def test_rejected_clay_falls_back_to_normal_work(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.axe = True
            sim.villager.boat = True
            sim.villager.spear = True
            sim.villager.fishing_rod = True
            sim.villager.knife = True
            sim.villager.shelter = "cabin"
            sim.villager.skills["building"] = 40
            sim.villager.zone = "beach"
            sim.dismissed.append("material_beach_clay")
            self.assertEqual(HeuristicBrain().decide(sim), "go:forest")

    def test_brain_routes_missing_wood_to_chop(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60  # warm midday, so cold does not steer the brain
            sim.villager.axe = True
            sim.villager.boat = True
            sim.villager.shelter = "tent"
            sim.villager.skills["building"] = 10
            sim.villager.inventory.update({"sticks": 4})
            sim.villager.zone = "forest"
            self.assertEqual(HeuristicBrain().decide(sim), "chop")

    def test_brain_builds_when_affordable(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60  # warm midday, so cold does not steer the brain
            sim.villager.zone = "village"
            sim.villager.spear = True
            sim.villager.fishing_rod = True
            sim.villager.knife = True
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            sim.actions.add("build_shelter")
            self.assertEqual(HeuristicBrain().decide(sim), "build_shelter")

    def test_state_without_shelter_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = read_snapshot(root)
            state["villager"].pop("shelter", None)
            write_legacy(root, state)
            resumed = self.make_sim(root)
            self.assertIsNone(resumed.villager.shelter)


class LearningTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_action_is_learned_then_approved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.time_min = 14 * 60  # warm midday, so cold does not steer the brain
            sim.villager.inventory.update({"wood": 2, "sticks": 2, "stones": 1})
            brain = HeuristicBrain()
            self.assertEqual(brain.decide(sim), "explore")  # craft_axe unknown: learn it
            sim.act("explore")
            self.assertIn("action_craft_axe", sim.pending)
            (root / "control").write_text("approve:action_craft_axe")
            sim._handle_control()
            self.assertTrue(sim.action_known("craft_axe"))
            self.assertEqual(brain.decide(sim), "craft_axe")

    def test_rejected_action_is_not_proposed_again(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("explore")
            proposal_id = next(iter(sim.pending))
            (root / "control").write_text(f"reject:{proposal_id}")
            sim._handle_control()
            self.assertIn(proposal_id, sim.dismissed)
            for _ in range(5):
                sim.act("explore")
            self.assertNotIn(proposal_id, sim.pending)

    def test_experiment_falls_back_to_learning(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory.update({"wild_food": 2, "sticks": 2})
            sim.act("experiment")  # proposes a recipe
            sim.act("experiment")  # same signature: offers an action or skill instead
            self.assertTrue(any(key.startswith(("action_", "skill_")) for key in sim.pending))

    def test_child_skill_needs_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.skills["building"] = 40  # building level 2 unlocks engineering
            sim._gain_skill("engineering", 5)
            self.assertEqual(sim.villager.skills["engineering"], 0)
            self.assertIn("skill_engineering", sim.pending)
            sim.approved_skills.add("engineering")
            sim._gain_skill("engineering", 5)
            self.assertGreater(sim.villager.skills["engineering"], 0)

    def test_old_state_keeps_the_actions_its_skills_imply(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.skills["fishing"] = 10
            sim.villager.skills["building"] = 10
            sim._snapshot()
            state = read_snapshot(root)
            state.pop("actions")
            state.pop("approved_skills")
            write_legacy(root, state)
            resumed = self.make_sim(root)
            self.assertTrue(resumed.action_known("fish"))
            self.assertTrue(resumed.action_known("craft_axe"))
            self.assertFalse(resumed.action_known("hunt"))
            self.assertIn("fishing", resumed.approved_skills)


class PlaceTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_zone_move_lands_at_the_default_place(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.act("go:forest")
            self.assertEqual(sim.villager.zone, "forest")
            self.assertEqual(sim.place, "clearing")

    def test_place_move_within_the_zone(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            record = sim.act("go:trail")
            self.assertEqual(sim.place, "trail")
            self.assertEqual(record["place"], "trail")

    def test_sea_needs_the_boat(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "coast"
            sim.act("go:sea")
            self.assertEqual(sim.place, "shore")
            sim.villager.boat = True
            sim.act("go:sea")
            self.assertEqual(sim.place, "sea")

    def test_shelter_place_needs_a_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.act("go:shelter")
            self.assertEqual(sim.place, "square")
            sim.villager.shelter = "tent"
            sim.act("go:shelter")
            self.assertEqual(sim.place, "shelter")

    def test_place_survives_a_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "forest"
            sim.villager.place = "trail"
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertEqual(resumed.place, "trail")


class WaterTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def light_fire(self, sim: Simulation) -> None:
        sim.villager.fire_zone = sim.villager.zone
        sim.villager.fire_until = sim.time_min + 60

    def test_sources_exist_with_stock(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            for key in ("village.well", "forest.stream", "coast.sea", "village.rainwater"):
                self.assertIn(key, sim.resources)
                self.assertIn("amount", sim.resources[key])
            self.assertEqual(sim.resources["village.rainwater"]["amount"], 0)

    def test_well_drink_is_clean_and_restores_thirst(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.thirst = 10
            sim.act("drink")
            self.assertGreater(sim.villager.thirst, 95)
            self.assertEqual(sim.villager.sickness, 0)

    def test_stream_drink_causes_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "trail"
            sim.villager.thirst = 10
            sim.act("drink")
            self.assertGreater(sim.villager.thirst, 95)
            self.assertGreater(sim.villager.sickness, 0)

    def test_sea_water_is_partial_and_costs_health(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "coast"
            sim.villager.thirst = 20
            sim.villager.health = 100
            sim.act("drink")
            self.assertLess(sim.villager.thirst, 50)  # 20 + 15, not a full drink
            self.assertLess(sim.villager.health, 100)
            self.assertGreater(sim.villager.sickness, 0)

    def test_fill_carries_and_drink_uses_the_carry(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "trail"
            sim.act("fill")
            self.assertGreater(sim.villager.inventory["water"], 0)
            sim.villager.zone = "beach"  # no source here
            sim.villager.thirst = 10
            sim.act("drink")
            self.assertGreater(sim.villager.thirst, 95)

    def test_sea_fill_gives_salt_water(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "coast"
            sim.act("fill")
            self.assertGreater(sim.villager.inventory["salt_water"], 0)
            self.assertEqual(sim.villager.inventory["water"], 0)

    def test_fill_with_a_full_pack_drinks_instead_of_resting(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "trail"
            sim.villager.thirst = 10
            # Wood weighs 2 kg: this loads the pack past its carry capacity.
            sim.villager.inventory["wood"] = int(sim.villager.carry_capacity() / 2) + 1
            _, performed, _ = sim._resolve("fill")
            self.assertEqual(performed, "drink")
            self.assertGreater(sim.villager.thirst, 95)

    def test_boil_purifies_raw_water_at_a_fire(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory.update({"water": 1, "sticks": 1})
            self.light_fire(sim)
            sim.act("boil")
            self.assertEqual(sim.villager.inventory["clean_water"], 1)
            self.assertEqual(sim.villager.inventory["water"], 0)
            self.assertEqual(sim.villager.inventory["sticks"], 0)

    def test_boil_distills_salt_water(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory.update({"salt_water": 1, "sticks": 1})
            self.light_fire(sim)
            sim.act("boil")
            self.assertEqual(sim.villager.inventory["clean_water"], 1)
            self.assertEqual(sim.villager.inventory["salt_water"], 0)

    def test_boil_needs_a_fire(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory.update({"water": 1, "sticks": 1})
            sim.act("boil")
            self.assertEqual(sim.villager.inventory["clean_water"], 0)
            self.assertEqual(sim.villager.inventory["water"], 1)

    def test_source_depletes_and_regrows(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "trail"
            sim.resources["forest.stream"]["amount"] = 1
            sim.act("fill")
            self.assertLess(sim.resources["forest.stream"]["amount"], 1)  # drained
            sim._advance(1440)
            self.assertGreater(sim.resources["forest.stream"]["amount"], 20)  # regrown

    def test_rain_fills_the_rainwater_store(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60  # day 1, 12:00: a rain block
            self.assertEqual(sim.weather, "rain")
            before = sim.resources["village.rainwater"]["amount"]
            sim._advance(60)
            self.assertGreater(sim.resources["village.rainwater"]["amount"], before)

    def test_dehydrated_condition(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.thirst = 0
            self.assertIn("dehydrated", sim.conditions())

    def test_water_resources_are_not_material_candidates(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            for zone in ("village", "forest", "coast"):
                keys = {key for _, key, _ in sim._material_candidates(zone)}
                self.assertFalse(keys & WATER_RESOURCES)

    def test_brain_drinks_clean_water_first(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.thirst = 10
            sim.villager.inventory["clean_water"] = 1
            self.assertEqual(HeuristicBrain().decide(sim), "drink")

    def test_brain_boils_raw_water_at_a_fire(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.thirst = 10
            sim.villager.inventory.update({"water": 1, "sticks": 1})
            sim.actions.add("boil")
            self.light_fire(sim)
            self.assertEqual(HeuristicBrain().decide(sim), "boil")

    def test_brain_drinks_at_a_clean_source(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.thirst = 10
            self.assertEqual(HeuristicBrain().decide(sim), "drink")

    def test_old_state_without_water_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = read_snapshot(root)
            for key in ("village.well", "forest.stream", "coast.sea", "village.rainwater"):
                state["resources"].pop(key, None)
                state["config"]["resources"].pop(key, None)
            for item in ("water", "clean_water", "salt_water"):
                state["villager"]["inventory"].pop(item, None)
            state["config"].pop("water", None)
            write_legacy(root, state)
            resumed = self.make_sim(root)
            self.assertIn("village.well", resumed.resources)
            self.assertEqual(resumed.villager.inventory["water"], 0)
            self.assertIn("water", resumed.cfg)


class PositionTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_every_place_has_coordinates(self):
        for places in PLACES.values():
            for place in places:
                self.assertIn(place, PLACE_CELLS)

    def test_position_follows_place(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            self.assertEqual(sim.position, {"x": -30, "y": 25})

    def test_event_and_snapshot_carry_position(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            record = sim.act("rest")
            self.assertIn("position", record)
            sim._snapshot()
            saved = read_snapshot(root)
            self.assertEqual(saved["position"], sim.position)
            self.assertEqual(saved["places"], json.loads(json.dumps(PLACE_CELLS)))


class PersonaTraitTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_spawn_rolls_at_most_three_distinct_traits(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            traits = sim.villager.traits
            self.assertLessEqual(len(traits), TRAITS_PER_VILLAGER)
            self.assertEqual(len(traits), len(set(traits)))
            self.assertTrue(set(traits) <= set(TRAITS))

    def test_traits_randomize_per_persona(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            rolls = {tuple(sim._roll_traits()) for _ in range(20)}
            self.assertGreater(len(rolls), 1)

    def test_skill_trait_only_speeds_its_own_skill(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.traits = ["angler", "quick learner"]
            self.assertAlmostEqual(sim.villager.trait_effect("skill", "fishing"), 1.25 * 1.25)
            self.assertAlmostEqual(sim.villager.trait_effect("skill", "farming"), 1.25)

    def test_every_skill_is_covered_by_an_archetype(self):
        covered = {skill for skills in ARCHETYPE_SKILLS.values() for skill in skills}
        self.assertEqual(covered, set(SKILLS))
        self.assertTrue(all(entry.get("archetype") in ARCHETYPE_SKILLS
                            for entry in TRAITS.values() if "archetype" in entry))

    def test_traits_persist_in_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim._snapshot()
            saved = read_snapshot(root)
            self.assertEqual(saved["villager"]["traits"], sim.villager.traits)
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.traits, sim.villager.traits)

    def test_old_state_rolls_traits_on_load(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim._snapshot()
            data = read_snapshot(root)
            data["villager"].pop("traits")
            write_legacy(root, data)
            resumed = self.make_sim(root)
            self.assertTrue(resumed.villager.traits)
            self.assertLessEqual(len(resumed.villager.traits), TRAITS_PER_VILLAGER)

    def test_trait_effects_stack(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.traits = ["high health resistance", "forager"]
            self.assertEqual(sim.villager.trait_effect("health_loss"), 0.5)
            self.assertEqual(sim.villager.trait_effect("yield"), 1.25)
            self.assertEqual(sim.villager.trait_effect("walk"), 1.0)

    def test_health_resistance_reduces_starvation_damage(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plain = self.make_sim(root / "plain")
            hardy = self.make_sim(root / "hardy")
            for sim in (plain, hardy):
                sim.time_min = 12 * 60
                sim.villager.hunger = 0
                sim.villager.thirst = 100
                sim.villager.energy = 100
            plain.villager.traits = []
            hardy.villager.traits = ["high health resistance"]
            plain._advance(60)
            hardy._advance(60)
            self.assertAlmostEqual(100 - hardy.villager.health, (100 - plain.villager.health) * 0.5)

    def test_explorer_walks_faster(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60  # rain
            # forest -> coast is 4 base minutes, so rain and the trait still
            # change the rounded result (short routes round them away).
            sim.villager.zone = "forest"
            sim.villager.traits = []
            plain = sim._resolve("go:coast")[0]
            sim.villager.zone = "forest"
            sim.villager.traits = ["explorer"]
            fast = sim._resolve("go:coast")[0]
            self.assertEqual(plain, 6)
            self.assertLess(fast, plain)


    def test_monthly_spawn_is_off_by_default(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = DAYS_PER_MONTH * 1440 - 10
            sim._advance(20)
            self.assertEqual(len(sim.villagers), 1)
            self.assertFalse(sim.spawn_monthly)

    def test_monthly_spawn_adds_one_villager_per_month(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.spawn_monthly = True
            sim.spawned_month = sim.village_month
            sim.time_min = DAYS_PER_MONTH * 1440 - 10
            sim._advance(20)  # crosses into month 2
            self.assertEqual(len(sim.villagers), 2)
            sim.time_min = 2 * DAYS_PER_MONTH * 1440 - 10
            sim._advance(20)  # crosses into month 3
            self.assertEqual(len(sim.villagers), 3)


class SpoilageTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_perishable_spoils_into_spoiled_food(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["wild_food"] = 3
            sim.villager.freshness["wild_food"] = 1.0
            sim._advance(60)
            self.assertEqual(sim.villager.inventory["wild_food"], 0)
            self.assertEqual(sim.villager.inventory["spoiled_food"], 3)
            self.assertNotIn("wild_food", sim.villager.freshness)

    def test_merging_a_stack_averages_freshness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["wild_food"] = 2
            sim.villager.freshness["wild_food"] = 50.0
            sim._gain("wild_food", 2)
            self.assertEqual(sim.villager.inventory["wild_food"], 4)
            self.assertEqual(sim.villager.freshness["wild_food"], 75.0)

    def test_collect_tracks_food_freshness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.materials["forest"].append(["forest.wild_food", "wild_food"])
            sim.resources["forest.wild_food"]["amount"] = 10
            sim.act("collect")
            self.assertGreater(sim.villager.inventory["wild_food"], 0)
            # 30 minutes pass during the action, so freshness is just under 100 (48 h life).
            self.assertGreater(sim.villager.freshness["wild_food"], 98)
            self.assertLess(sim.villager.freshness["wild_food"], 100)

    def test_eating_spoiled_food_sickens(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["spoiled_food"] = 1
            sim.act("eat")
            self.assertEqual(sim.villager.inventory["spoiled_food"], 0)
            self.assertAlmostEqual(sim.villager.sickness, sim.cfg["needs"]["spoiled_sickness_gain"], delta=1)
            self.assertGreater(sim.villager.sickness, sim.cfg["needs"]["raw_sickness_gain"])

    def test_brain_keeps_spoiled_food_for_a_proper_meal(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.hunger = 20
            sim.villager.energy = 60
            sim.villager.inventory["spoiled_food"] = 1
            self.assertNotEqual(HeuristicBrain().decide(sim), "eat")

    def test_brain_eats_spoiled_food_when_starving_or_spent(self):
        for hunger, energy in ((10, 60), (20, 10)):
            with tempfile.TemporaryDirectory() as folder:
                sim = self.make_sim(Path(folder))
                sim.time_min = 14 * 60
                sim.villager.hunger = hunger
                sim.villager.energy = energy
                sim.villager.inventory["spoiled_food"] = 1
                self.assertEqual(HeuristicBrain().decide(sim), "eat")

    def test_brain_drops_spoiled_food_no_crop_can_use(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.hunger = 80
            sim.villager.inventory["spoiled_food"] = 1
            crops = sim.resources["village.crops"]
            crops["amount"] = crops["cap"]
            self.assertEqual(HeuristicBrain().decide(sim), "drop")

    def test_dropping_spoiled_food_spends_one(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["spoiled_food"] = 2
            sim.act("drop")
            self.assertEqual(sim.villager.inventory["spoiled_food"], 1)

    def test_fertilize_is_discovered_only_with_spoiled_food(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.assertFalse(sim._propose_action("fertilize"))
            sim.villager.inventory["spoiled_food"] = 1
            self.assertTrue(sim._propose_action("fertilize"))
            self.assertIn("action_fertilize", sim.pending)

    def test_fertilize_spends_spoiled_food_for_crops(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.actions.add("fertilize")
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory["spoiled_food"] = 1
            sim.resources["village.crops"]["amount"] = 0
            sim.act("fertilize")
            self.assertEqual(sim.villager.inventory["spoiled_food"], 0)
            self.assertEqual(sim.resources["village.crops"]["amount"], 4)

    def test_reenabling_spawn_does_not_backfill(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.time_min = 2 * DAYS_PER_MONTH * 1440 + 60  # month 3
            (root / "control").write_text("spawn_monthly:on\n")
            sim._handle_control()
            self.assertTrue(sim.spawn_monthly)
            self.assertEqual(sim.spawned_month, 3)
            sim._advance(20)
            self.assertEqual(len(sim.villagers), 1)
            (root / "control").write_text("spawn_monthly:off\n")
            sim._handle_control()
            self.assertFalse(sim.spawn_monthly)

    def test_roster_and_toggle_persist(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.spawn_monthly = True
            sim.spawned_month = sim.village_month
            sim.time_min = DAYS_PER_MONTH * 1440 - 10
            sim._advance(20)
            self.assertEqual(len(sim.villagers), 2)
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertEqual(len(resumed.villagers), 2)
            self.assertTrue(resumed.spawn_monthly)

    def test_old_state_without_roster_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim._snapshot()
            data = read_snapshot(root)
            for key in ("villagers", "active", "spawn_monthly", "spawned_month", "auto_approve"):
                data.pop(key)
            write_legacy(root, data)
            resumed = self.make_sim(root)
            self.assertEqual(len(resumed.villagers), 1)
            self.assertFalse(resumed.spawn_monthly)
            self.assertFalse(resumed.auto_approve)

    def test_auto_approve_approves_pending_and_new_proposals(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.pending["action_fertilize"] = {"name": "fertilize", "kind": "action",
                                               "action": "fertilize"}
            (root / "control").write_text("auto_approve:on\n")
            sim._handle_control()
            self.assertTrue(sim.auto_approve)
            self.assertNotIn("action_fertilize", sim.pending)
            self.assertIn("fertilize", sim.actions)
            sim._propose("recipe_keepsake", {"name": "keepsake", "kind": "recipe",
                                             "ingredients": ["wild_food", "sticks"]})
            self.assertNotIn("recipe_keepsake", sim.pending)
            self.assertIn("recipe_keepsake", sim.recipes)
            (root / "control").write_text("auto_approve:off\n")
            sim._handle_control()
            self.assertFalse(sim.auto_approve)
            sim._propose("recipe_other", {"name": "other", "kind": "recipe", "ingredients": ["wood"]})
            self.assertIn("recipe_other", sim.pending)

    def test_auto_approve_persists(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.auto_approve = True
            sim._snapshot()
            self.assertTrue(self.make_sim(root).auto_approve)

    def test_round_robin_hands_the_action_to_the_next_villager(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villagers.append(sim._spawn())
            sim._activate(0)
            first = sim.villager
            sim.act("rest")
            self.assertIsNot(sim.villager, first)
            self.assertEqual(sim.villagers[sim.active], sim.villager)

    def test_dead_active_villager_rotates_to_a_living_peer(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villagers.append(sim._spawn())
            sim._activate(0)
            sim.villager.alive = False
            self.assertTrue(sim._rotate_to_alive())
            self.assertTrue(sim.villager.alive)
            self.assertEqual(sim.active, 1)

    def test_non_active_villagers_still_decay(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            other = sim._spawn()
            sim.villagers.append(other)
            hunger = other.hunger
            sim._advance(60)
            self.assertLess(other.hunger, hunger)


class CarryCapacityTest(unittest.TestCase):
    def make_sim(self, root: Path) -> Simulation:
        sim = Simulation(load_config(), root, seed=7)
        sim.villager.weight_kg = 60
        sim.villager.strength = 0
        return sim

    def test_gain_stops_at_carry_capacity(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["wood"] = 30  # 30 * 2.0 kg = the full 60 kg capacity
            self.assertEqual(sim._free_capacity("wild_food"), 0)
            sim._gain("wild_food", 5)
            self.assertEqual(sim.villager.inventory["wild_food"], 0)

    def test_gain_fills_only_the_remaining_room(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["wood"] = 29  # 58 kg, 2 kg left
            sim._gain("wild_food", 10)  # 0.5 kg each, so only 4 fit
            self.assertEqual(sim.villager.inventory["wild_food"], 4)

    def test_gathering_keeps_the_resource_when_full(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.inventory["wood"] = 30
            amount = sim.resources["forest.wild_food"]["amount"]
            sim.act("gather")
            self.assertEqual(sim.resources["forest.wild_food"]["amount"], amount)

    def test_overload_drops_excess_away_from_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["wood"] = 40  # 80 kg against the 60 kg capacity
            sim.act("rest")
            self.assertLessEqual(sim.villager.carried_weight(), sim.villager.carry_capacity())
            rows = sim.sdb.execute(
                "SELECT payload FROM events WHERE event = 'dropped'").fetchall()
            self.assertTrue(rows)

    def test_overload_stores_excess_at_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "shelter"
            sim.villager.shelter = "tent"  # 40 kg of storage
            sim.villager.inventory["wood"] = 36  # 72 kg, 12 kg over capacity
            sim.act("rest")
            self.assertLessEqual(sim.villager.carried_weight(), sim.villager.carry_capacity())
            self.assertEqual(sim.villager.stored_weight(), 12)


class CartTest(unittest.TestCase):
    def make_sim(self, root: Path) -> Simulation:
        sim = Simulation(load_config(), root, seed=7)
        sim.villager.weight_kg = 60
        sim.villager.strength = 0
        sim.villager.traits = []
        return sim

    def test_cart_types_add_capacity(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            base = sim.villager.carry_capacity()
            sim.villager.cart = True
            sim.villager.cart_type = "sled"
            self.assertEqual(sim.villager.carry_capacity(), base + 20)
            self.assertEqual(sim.durability_max().get("cart"), 12)
            sim.villager.cart_type = "wheeled"
            self.assertEqual(sim.villager.carry_capacity(), base + 40)
            self.assertEqual(sim.durability_max().get("cart"), 40)

    def test_sled_drags_and_wheels_do_not(self):
        def walk_minutes(cart_type=None) -> int:
            with tempfile.TemporaryDirectory() as folder:
                sim = self.make_sim(Path(folder))
                # coast -> forest is about 69 cells: 2 base minutes, so a sled's
                # slowdown still shows (on 1-minute walks it rounds away).
                sim.villager.zone = "coast"
                if cart_type:
                    sim.villager.cart = True
                    sim.villager.cart_type = cart_type
                    sim.villager.durability["cart"] = 40
                return sim.act("go:forest")["minutes"]
        plain = walk_minutes()
        self.assertGreater(walk_minutes("sled"), plain)
        self.assertEqual(walk_minutes("wheeled"), plain)

    def test_wheeled_cart_needs_hammer(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory.update({"wood": 12, "sticks": 4, "stones": 2})
            self.assertEqual(sim.cart_build(), "build_sled")
            sim.villager.hammer = True
            sim.villager.durability["hammer"] = 80
            self.assertEqual(sim.cart_build(), "build_cart")
            sim.act("build_cart")
            self.assertTrue(sim.villager.cart)
            self.assertEqual(sim.villager.cart_type, "wheeled")
            self.assertEqual(sim.villager.durability["cart"], 40)

    def test_build_sled_keeps_the_overload(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["wood"] = 32  # 64 kg over the 60 kg capacity
            sim.villager.inventory["sticks"] = 2
            sim.act("rest")
            # A cart is craftable, so the excess is deferred instead of dropped.
            self.assertEqual(sim.villager.inventory["wood"], 32)
            self.assertEqual(sim.sdb.execute(
                "SELECT count(*) FROM events WHERE event='dropped'").fetchone()[0], 0)
            sim.act("build_sled")
            self.assertTrue(sim.villager.cart)
            self.assertEqual(sim.villager.cart_type, "sled")
            self.assertEqual(sim.villager.durability["cart"], 12)
            self.assertLessEqual(sim.villager.carried_weight(), sim.villager.carry_capacity())

    def test_broken_cart_is_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.cart = True
            sim.villager.cart_type = "sled"
            sim.villager.durability["cart"] = 1
            sim._wear_tool("cart")
            self.assertFalse(sim.villager.cart)
            self.assertNotIn("cart", sim.villager.durability)


class StorageTest(unittest.TestCase):
    def make_sim(self, root: Path) -> Simulation:
        sim = Simulation(load_config(), root, seed=7)
        sim.villager.weight_kg = 60
        sim.villager.strength = 0
        sim.villager.zone = "village"
        sim.villager.shelter = "tent"
        sim.villager.place = "shelter"
        return sim

    def test_capacity_follows_the_shelter_footprint(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = Simulation(load_config(), Path(folder), seed=7)
            self.assertEqual(sim.villager.storage_capacity(), 0)  # no shelter
            sim.villager.shelter = "tent"  # 1x2 cells
            self.assertEqual(sim.villager.storage_capacity(), 40)
            sim.villager.shelter = "cabin"  # 3x2 cells
            self.assertEqual(sim.villager.storage_capacity(), 120)

    def test_overflow_goes_to_storage_at_the_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["wood"] = 30  # 60 kg, the full carry capacity
            sim._gain("wild_food", 10)
            self.assertEqual(sim.villager.inventory["wild_food"], 0)
            self.assertEqual(sim.villager.storage["wild_food"], 10)

    def test_overflow_is_dropped_away_from_the_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.place = "square"
            sim.villager.inventory["wood"] = 30
            sim._gain("wild_food", 10)
            self.assertEqual(sim.villager.inventory["wild_food"], 0)
            self.assertEqual(sim.villager.storage, {})

    def test_spend_withdraws_from_storage_at_the_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.storage["wild_food"] = 2
            self.assertEqual(sim._held("wild_food"), 2)
            sim._spend("wild_food")
            self.assertEqual(sim.villager.inventory["wild_food"], 0)
            self.assertEqual(sim.villager.storage["wild_food"], 1)

    def test_stored_perishable_freshness_survives_a_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim._store("wild_food", 2, 40.0)
            self.assertEqual(sim.villager.storage_freshness["wild_food"], 40.0)
            sim._withdraw("wild_food", 2)
            self.assertEqual(sim.villager.freshness["wild_food"], 40.0)
            self.assertNotIn("wild_food", sim.villager.storage)

    def test_over_capacity_storage_keeps_items_and_refuses_deposits(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.shelter = "cottage"  # 180 kg
            sim.villager.storage["wood"] = 80  # 160 kg
            sim.villager.shelter = "tent"  # 40 kg, now over capacity
            self.assertEqual(sim.villager.storage["wood"], 80)
            self.assertEqual(sim._store("wood", 1), 0)
            self.assertEqual(sim.villager.storage["wood"], 80)

    def test_storage_survives_a_save_load_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.storage["wild_food"] = 3
            sim.villager.storage_freshness["wild_food"] = 50.0
            sim._snapshot()
            resumed = Simulation(load_config(), root, seed=999)
            self.assertEqual(resumed.villager.storage["wild_food"], 3)
            self.assertEqual(resumed.villager.storage_freshness["wild_food"], 50.0)


class DNATest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_default_dna_and_directives(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.assertEqual(set(sim.villager.dna), set(DNA_WEIGHTS))
            self.assertTrue(all(v == DNA_DEFAULT_WEIGHT for v in sim.villager.dna.values()))
            self.assertIn("find a way to survive", DNA_DIRECTIVES)
            self.assertIn("aim to make good and comfortable living", DNA_DIRECTIVES)

    def test_gather_directive_applied_once_to_current_villagers(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.dna_directives, ["gather before sleep"])
            resumed._snapshot()
            again = self.make_sim(root)
            self.assertEqual(again.villager.dna_directives, ["gather before sleep"])
            self.assertEqual(again._spawn().dna_directives, [])  # later villagers get none
            again._reset_world()
            self.assertEqual(again.villager.dna_directives, [])

    def test_repeated_action_drifts_its_weight(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            for _ in range(3):
                sim._drift_dna(sim.villager, "hunt")
            self.assertEqual(sim.villager.dna["risk"], 0.51)

    def test_unmapped_action_does_not_drift(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            for _ in range(3):
                sim._drift_dna(sim.villager, "rest")
            self.assertTrue(all(v == DNA_DEFAULT_WEIGHT for v in sim.villager.dna.values()))

    def test_day_reinforces_a_preserved_habit_without_decay(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            for _ in range(3):
                sim._drift_dna(sim.villager, "hunt")
            sim._drift_dna_day(sim.villager, 1)
            self.assertEqual(sim.villager.dna["risk"], 0.515)
            self.assertEqual(sim.villager.dna_day_hits, {})

    def test_idle_weight_decays_absolutely_toward_default(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.dna["risk"] = 0.6
            sim._drift_dna_day(sim.villager, 1)
            self.assertEqual(sim.villager.dna["risk"], 0.598)

    def test_season_nudges_the_dominant_weight(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.dna_season_hits = {"curiosity": 5}
            sim._drift_dna_day(sim.villager, sim.cfg["dna"]["season_days"])
            self.assertEqual(sim.villager.dna["curiosity"], 0.52)
            self.assertEqual(sim.villager.dna_season_hits, {})

    def test_dna_stays_bounded(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            for _ in range(200):
                sim._nudge_dna(sim.villager, "curiosity", 0.01)
            self.assertEqual(sim.villager.dna["curiosity"], 1.0)
            for _ in range(400):
                sim._nudge_dna(sim.villager, "curiosity", -0.01)
            self.assertEqual(sim.villager.dna["curiosity"], 0.0)

    def test_old_state_without_dna_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = read_snapshot(root)
            for key in ("dna", "dna_repeats", "dna_day_hits", "dna_season_hits",
                        "dna_day", "dna_last", "dna_pending"):
                state["villager"].pop(key, None)
            write_legacy(root, state)
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.dna["risk"], DNA_DEFAULT_WEIGHT)
            self.assertEqual(resumed.villager.dna_day, resumed.day)

    def test_drive_summary_threat_levels(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60  # warm midday: isolate hunger from cold
            sim.villager.hunger = 5
            self.assertEqual(sim.drive_summary()["threat"]["level"], 3)
            sim.villager.hunger = 20
            self.assertEqual(sim.drive_summary()["threat"]["level"], 2)
            sim.villager.hunger = 45
            self.assertEqual(sim.drive_summary()["threat"]["level"], 1)

    def test_drive_summary_reports_dna_and_comfort(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            summary = sim.drive_summary()
            self.assertEqual(summary["dna"]["weights"], {w: 0.5 for w in DNA_WEIGHTS})
            self.assertIn("threat", summary)
            self.assertIn("comfort", summary)
            self.assertIn("opportunity", summary)
            self.assertTrue(all(0 <= gap["severity"] <= 1 for gap in summary["comfort"]))

    def test_override_is_logged_and_its_consequence_settles(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            villager = sim.villager
            sim._note_dna_override(villager, "experiment", 3,
                                   {"hunger": 100, "thirst": 100, "energy": 100, "health": 100})
            self.assertTrue(villager.dna_pending)
            villager.hunger = 90
            sim._settle_dna_override(villager)
            self.assertIn("hunger -10", villager.dna_last)
            self.assertFalse(villager.dna_pending)
            events = [json.loads(line) for line in read_event_lines(root)]
            kinds = {event.get("event") for event in events}
            self.assertIn("dna_override", kinds)
            self.assertIn("dna_consequence", kinds)

    def test_survival_action_is_not_an_override(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim._note_dna_override(sim.villager, "eat", 3,
                                   {"hunger": 100, "thirst": 100, "energy": 100, "health": 100})
            self.assertFalse(sim.villager.dna_pending)


class ShelterProjectTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_crude_variant_needs_no_blueprint(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.known_shelters = set()
            sim.villager.inventory.update({"sticks": 4, "fiber": 2})
            self.assertEqual(sim.best_shelter_variant()["id"], "bush_tent")

    def test_camping_shelter_builds_at_clearing(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.inventory.update({"sticks": 4, "fiber": 2})
            self.assertIn("build_shelter", sim.action_menu())
            record = sim.act("build_shelter")  # materials ready, then the work
            # The camping tent takes 1 hour: one work action finishes it.
            self.assertEqual(record["action"], "build_shelter:bush_tent")
            self.assertEqual(record["minutes"], 60)
            self.assertIsNone(sim.shelter_project)
            self.assertEqual(sim.villager.shelter, "bush_tent")
            self.assertAlmostEqual(sim.villager.durability["shelter"],
                                   CAMPING_SHELTER_DURABILITY, delta=1)
            cell = sim.villager.shelter_cell
            self.assertIsNotNone(cell)
            anchor = PLACE_CELLS["clearing"]
            self.assertLessEqual(max(abs(cell[0] - anchor[0]), abs(cell[1] - anchor[1])), 2)
            self.assertNotEqual(cell, (0, 0))

    def test_camping_keeps_a_better_village_shelter(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.shelter = "cabin"
            sim.villager.durability["shelter"] = SHELTER_DURABILITY["cabin"]
            main_cell = (4, 4)
            sim.villager.shelter_cell = main_cell
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.inventory.update({"sticks": 4, "fiber": 2})
            sim.act("build_shelter")
            # The camp is pitched at the clearing without downgrading the cabin.
            self.assertEqual(sim.villager.shelter, "cabin")
            self.assertEqual(sim.villager.shelter_cell, main_cell)
            self.assertEqual(sim.villager.camp,
                             {"variant": "bush_tent", "place": "clearing"})
            self.assertTrue(sim.sheltered)
            # Sleeping in the camp uses the camp's rate, not the cabin's.
            self.assertEqual(sim.shelter_variant, "bush_tent")

    def test_main_shelter_redirected_away_from_square_without_crude(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.known_resources = {}
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            sim.villager.inventory["fiber"] = 0
            self.assertEqual(sim.best_shelter_variant()["id"], "tent")
            self.assertIsNone(sim.best_shelter_variant(crude_only=True))
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            self.assertNotIn("build_shelter", sim.action_menu())
            record = sim.act("build_shelter")
            self.assertEqual(record["action"], "go:village")  # existing fallback
            self.assertIsNone(sim.shelter_project)
            self.assertIsNone(sim.villager.shelter)
            # Within the village but off the square, the fallback is go:square.
            # (The shelter place is only accessible with a shelter already.)
            sim.villager.shelter = "tent"
            sim.villager.zone = "village"
            sim.villager.place = "shelter"
            self.assertEqual(sim.place, "shelter")
            record = sim.act("build_shelter")
            self.assertEqual(record["action"], "go:square")
            self.assertIsNone(sim.shelter_project)

    def test_efficient_variant_needs_blueprint(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.known_shelters = set()
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            sim.villager.inventory["fiber"] = 0
            sim.villager.known_resources = {}
            self.assertIsNone(sim.best_shelter_variant())
            sim.known_shelters.add("tent")
            self.assertEqual(sim.best_shelter_variant()["id"], "tent")

    def test_shelter_proposal_is_one_per_family(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.known_shelters = set()
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            self.assertTrue(sim._propose_shelter())
            self.assertIn("shelter_0", sim.pending)
            self.assertEqual(sim.pending["shelter_0"]["kind"], "shelter")
            self.assertFalse(sim._propose_shelter())

    def test_shelter_rejection_is_remembered(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            sim.dismissed.append("shelter_0")
            self.assertFalse(sim._propose_shelter())

    def test_progress_accumulates_and_persists(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            sim.act("build_shelter")  # gather the carried materials, then 60 min of work
            self.assertEqual(sim.shelter_project["phase"], "build")
            self.assertEqual(sim.shelter_project["progress_min"], 60)
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertEqual(resumed.shelter_project["progress_min"], 60)

    def test_missing_hammer_does_not_stall_a_gathered_project(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.hammer = False
            sim.villager.inventory.update({"wood": 10, "sticks": 4})
            sim.shelter_project = {"variant": "cabin", "name": "cabin", "tier": 1,
                                   "phase": "gather", "need": {"wood": 10, "sticks": 4},
                                   "progress_min": 0, "total_min": 720,
                                   "lead": sim.villager.name, "helpers": []}
            sim.act("build_shelter")
            self.assertEqual(sim.shelter_project["phase"], "build")

    def test_helper_adds_fixed_fraction_once_and_caps(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            other = sim._spawn()
            other.traits = []  # isolate project work from persona effects
            sim.villagers.append(other)
            sim.shelter_project = {"variant": "tent", "name": "tent", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 240, "lead": sim.villager.name, "helpers": []}
            self.assertEqual(sim._project_work(other), 15)  # 25% of 60
            self.assertEqual(sim._project_work(other), 0)   # already counted
            other.hunger = 5
            third = sim._spawn()
            third.traits = []  # isolate project work from persona effects
            third.hunger = 5
            sim.villagers.append(third)
            self.assertEqual(sim._project_work(third), 0)  # needs are not safe

    def test_lead_death_transfers_to_a_relative(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            relative = sim._spawn()
            relative.partner = sim.villager.name
            sim.villager.partner = relative.name
            sim.villagers.append(relative)
            sim.shelter_project = {"variant": "tent", "name": "tent", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 240, "lead": sim.villager.name, "helpers": []}
            sim.villager.alive = False
            sim._shelter_lead_died(sim.villager)
            self.assertEqual(sim.shelter_project["lead"], relative.name)

    def test_lead_death_without_relatives_resets(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.shelter_project = {"variant": "tent", "name": "tent", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 240, "lead": sim.villager.name, "helpers": []}
            sim.villager.alive = False
            sim._shelter_lead_died(sim.villager)
            self.assertIsNone(sim.shelter_project)

    def test_old_state_without_shelter_fields_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = read_snapshot(root)
            state.pop("known_shelters", None)
            state.pop("shelter_project", None)
            write_legacy(root, state)
            resumed = self.make_sim(root)
            self.assertEqual(resumed.known_shelters, {"tent"})
            self.assertIsNone(resumed.shelter_project)

    def test_skill_gate_blocks_even_when_affordable(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.shelter = "tent"
            sim.villager.skills["building"] = 0
            sim.villager.inventory.update({"wood": 10, "sticks": 4})
            sim.known_shelters.add("cabin")
            self.assertIsNone(sim.best_shelter_variant())  # building level 0 blocks the cabin

    def test_abandon_clears_the_project(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.shelter_project = {"variant": "tent", "name": "tent", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 60,
                                   "total_min": 240, "lead": sim.villager.name, "helpers": []}
            record = sim.act("abandon_shelter")
            self.assertEqual(record["action"], "abandon_shelter")
            self.assertIsNone(sim.shelter_project)

    def test_next_shelter_maps_a_crude_variant_to_its_tier(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.assertEqual(next_shelter("bush_tent")[0], "tent")
            self.assertEqual(next_shelter("driftwood_hut")[0], "cabin")


class ObjectCellTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_shelter_finish_assigns_lead_and_helpers_share(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            helper = sim._spawn()
            sim.villagers.append(helper)
            sim.shelter_project = {"variant": "driftwood_hut", "name": "driftwood hut", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 240, "lead": sim.villager.name,
                                   "helpers": [helper.name]}
            sim._finish_shelter()
            cell = sim.villager.shelter_cell
            self.assertIsNotNone(cell)
            self.assertIsInstance(cell, tuple)
            self.assertNotEqual(cell, (0, 0))
            self.assertTrue(-50 <= cell[0] <= 49 and -50 <= cell[1] <= 49)
            self.assertEqual(helper.shelter_cell, cell)

    def test_shelter_capacity_caps_shared_owners(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            helper = sim._spawn()
            sim.villagers.append(helper)
            # A 1x2 bush tent houses only one villager: the helper gets no cell.
            sim.shelter_project = {"variant": "bush_tent", "name": "bush tent", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 120, "lead": sim.villager.name,
                                   "helpers": [helper.name]}
            sim._finish_shelter()
            self.assertIsNotNone(sim.villager.shelter_cell)
            self.assertIsNone(helper.shelter_cell)

    def test_shelter_capacity_is_half_the_footprint(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            helpers = [sim._spawn(), sim._spawn()]
            sim.villagers.extend(helpers)
            # A 2x2 driftwood hut houses two: the lead plus the first helper only.
            sim.shelter_project = {"variant": "driftwood_hut", "name": "driftwood hut", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 240, "lead": sim.villager.name,
                                   "helpers": [helper.name for helper in helpers]}
            sim._finish_shelter()
            cell = sim.villager.shelter_cell
            self.assertIsNotNone(cell)
            self.assertEqual(helpers[0].shelter_cell, cell)
            self.assertIsNone(helpers[1].shelter_cell)

    def test_main_shelter_claims_only_village_cells(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.shelter = "tent"
            self.plant_zone_cells(sim, root, [((4, 4), "village")])
            cell = sim._claim_object_cell(sim.villager, "shelter_cell")
            self.assertEqual(cell, (4, 4))
            self.assertEqual(sim.villager.shelter_cell, (4, 4))

    def test_main_shelter_claim_none_without_village_zone(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.shelter = "tent"
            self.plant_zone_cells(sim, root, [((20, 0), "forest"), ((30, 0), "water")])
            self.assertIsNone(sim._claim_object_cell(sim.villager, "shelter_cell"))

    def test_camping_shelter_claims_outside_village(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.shelter = "bush_tent"
            self.plant_zone_cells(sim, root, [((20, 0), "forest")])
            cell = sim._claim_object_cell(sim.villager, "shelter_cell")
            self.assertEqual(cell, (-1, 1))  # first free habitable cell spiralling from the square

    def test_claim_skips_known_non_habitable_cells(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            anchor = PLACE_CELLS["clearing"]
            sim._terrain_at = lambda cell: "sea" if tuple(cell) == anchor else None
            cell = sim._claim_object_cell(sim.villager, "shelter_cell", anchor=anchor)
            self.assertNotEqual(cell, anchor)
            self.assertEqual(max(abs(cell[0] - anchor[0]), abs(cell[1] - anchor[1])), 1)

    def test_farm_assigns_cell_once_and_snapshot_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.inventory["seeds"] = 2
            sim.act("farm")
            cell = sim.villager.farm_cell
            self.assertIsNotNone(cell)
            self.assertNotEqual(cell, (0, 0))
            sim.act("farm")
            self.assertEqual(sim.villager.farm_cell, cell)
            sim._snapshot()
            state = read_snapshot(root)
            self.assertEqual(state["villagers"][0]["farm_cell"], list(cell))
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villagers[0].farm_cell, cell)
            self.assertIsInstance(resumed.villagers[0].farm_cell, tuple)

    def plant_zone_cells(self, sim: Simulation, root: Path, rows: list) -> Path:
        import sqlite3
        path = root / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE IF NOT EXISTS drawn_zones (x INTEGER, y INTEGER, template TEXT, PRIMARY KEY(x, y))")
        conn.executemany("INSERT OR REPLACE INTO drawn_zones(x, y, template) VALUES (?, ?, ?)",
                         [(x, y, t) for (x, y), t in rows])
        conn.commit()
        conn.close()
        sim.map_db_path = path
        return path

    def test_farm_claim_inside_village_zone(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.plant_zone_cells(sim, root, [((x, y), "village")
                                              for x in range(-2, 3) for y in range(-2, 3) if (x, y) != (0, 0)])
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory["seeds"] = 2
            sim.act("farm")
            cell = sim.villager.farm_cell
            self.assertIsNotNone(cell)
            self.assertTrue(-2 <= cell[0] <= 2 and -2 <= cell[1] <= 2, cell)

    def test_farm_claim_allowed_in_farm_zone_near_anchor(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.plant_zone_cells(sim, root, [((6, 6), "farm")])
            cell = sim._claim_object_cell(sim.villager, "farm_cell", anchor=(5, 5))
            self.assertEqual(cell, (6, 6))
            self.assertEqual(sim.villager.farm_cell, (6, 6))

    def test_farm_claim_skips_no_build_cells(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            rows = [((x, y), "no_build") for x in range(-2, 3) for y in range(-2, 3)]
            rows.append(((3, 3), "village"))
            self.plant_zone_cells(sim, root, rows)
            cell = sim._claim_object_cell(sim.villager, "farm_cell", anchor=(0, 0))
            self.assertEqual(cell, (3, 3))
            self.assertEqual(sim.villager.farm_cell, (3, 3))

    def test_move_cell_moves_every_shelter_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            helper = sim._spawn()
            sim.villagers.append(helper)
            sim.villager.shelter_cell = (5, 5)
            helper.shelter_cell = (5, 5)
            sim._move_object_cell("move_cell:shelter:5:5:7:7")
            self.assertEqual(sim.villager.shelter_cell, (7, 7))
            self.assertEqual(helper.shelter_cell, (7, 7))

    def test_move_cell_refuses_an_occupied_target(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            other = sim._spawn()
            sim.villagers.append(other)
            sim.villager.shelter_cell = (5, 5)
            other.farm_cell = (7, 7)
            sim._move_object_cell("move_cell:shelter:5:5:7:7")
            self.assertEqual(sim.villager.shelter_cell, (5, 5))

    def test_move_cell_respects_full_shelter_footprints(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            other = sim._spawn()
            sim.villagers.append(other)
            sim.villager.shelter = "bush_tent"  # 1x2
            sim.villager.shelter_cell = (5, 5)
            other.shelter = "tent"  # 2x2 covers 7..8 x 7..8
            other.shelter_cell = (7, 7)
            sim._move_object_cell("move_cell:shelter:5:5:7:8")  # overlaps the tent
            self.assertEqual(sim.villager.shelter_cell, (5, 5))
            sim._move_object_cell("move_cell:shelter:5:5:9:9")
            self.assertEqual(sim.villager.shelter_cell, (9, 9))

    def test_move_cell_respects_plotted_asset_footprint(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            conn = sqlite3.connect(root / "map.db")
            conn.execute("CREATE TABLE map_objects (kind TEXT, x INTEGER, y INTEGER, rot TEXT)")
            conn.execute("INSERT INTO map_objects VALUES ('well', 7, 8, '')")  # 2x2
            conn.commit()
            conn.close()
            sim.map_db_path = root / "map.db"
            sim.villager.shelter = "bush_tent"
            sim.villager.shelter_cell = (5, 5)
            sim._move_object_cell("move_cell:shelter:5:5:9:9")
            self.assertEqual(sim.villager.shelter_cell, (9, 9))
            sim._move_object_cell("move_cell:shelter:9:9:7:9")  # under the well
            self.assertEqual(sim.villager.shelter_cell, (9, 9))

    def test_farm_claim_none_without_village_or_farm_zone(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.plant_zone_cells(sim, root, [((20, 0), "forest"), ((30, 0), "water")])
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory["seeds"] = 1
            before = sim.resources["village.crops"]["amount"]
            sim.act("farm")
            self.assertIsNone(sim.villager.farm_cell)
            self.assertGreater(sim.resources["village.crops"]["amount"], before)

    def test_farm_claim_legacy_when_map_db_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.map_db_path = root / "missing.db"
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory["seeds"] = 1
            sim.act("farm")
            self.assertIsNotNone(sim.villager.farm_cell)

    def test_shelter_cell_snapshot_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.shelter_project = {"variant": "tent", "name": "tent", "tier": 0,
                                   "phase": "build", "need": {}, "progress_min": 0,
                                   "total_min": 240, "lead": sim.villager.name,
                                   "helpers": []}
            sim._finish_shelter()
            cell = sim.villager.shelter_cell
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villagers[0].shelter_cell, cell)
            self.assertIsInstance(resumed.villagers[0].shelter_cell, tuple)

    def test_old_save_without_object_cells_loads_none(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = read_snapshot(root)
            for entry in state.get("villagers", []):
                entry.pop("shelter_cell", None)
                entry.pop("farm_cell", None)
            if isinstance(state.get("villager"), dict):
                state["villager"].pop("shelter_cell", None)
                state["villager"].pop("farm_cell", None)
            write_legacy(root, state)
            resumed = self.make_sim(root)
            self.assertIsNone(resumed.villagers[0].shelter_cell)
            self.assertIsNone(resumed.villagers[0].farm_cell)


class MedicineTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def approve_herbs(self, sim: Simulation, root: Path, zone: str) -> None:
        """Discover and approve a zone's herb patch."""
        sim.villager.zone = zone
        sim.villager.place = sim.resources[f"{zone}.herbs"]["place"]
        proposal_id = f"material_{zone}_herbs"
        sim.pending[proposal_id] = {"name": "herbs", "kind": "material", "zone": zone,
                                   "resource": f"{zone}.herbs", "item": "herbs"}
        (root / "control").write_text(f"approve:{proposal_id}")
        sim._handle_control()

    def test_every_zone_has_discoverable_herbs(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            for zone in PLACES:
                key = f"{zone}.herbs"
                self.assertIn(key, sim.resources)
                sim.villager.zone = zone
                sim.villager.place = sim.resources[key]["place"]
                ids = [pid for pid, _, _ in sim._material_candidates(zone)]
                self.assertIn(f"material_{zone}_herbs", ids)

    def test_collect_herbs_grants_herbs_and_herbalism_xp(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.approve_herbs(sim, root, "forest")
            sim.resources["forest.herbs"]["amount"] = 10
            before = sim.villager.inventory.get("herbs", 0)
            sim.act("collect")
            self.assertGreater(sim.villager.inventory.get("herbs", 0), before)
            self.assertGreater(sim.villager.skills.get("herbalism", 0), 0)

    def test_brew_is_gated_by_herbalism_level(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone, sim.villager.place = "village", "square"
            sim.villager.inventory.update({"herbs": 10, "clean_water": 5})
            self.assertEqual(sim.brew_target(), "poultice")
            sim.villager.skills["herbalism"] = 10  # level 1
            self.assertEqual(sim.brew_target(), "salve")
            sim.villager.skills["herbalism"] = 40  # level 2
            self.assertEqual(sim.brew_target(), "tonic")

    def test_brew_consumes_herbs_and_treat_cures(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone, sim.villager.place = "village", "square"
            sim.villager.inventory["herbs"] = 4
            sim.villager.sickness = 20
            record = sim.act("brew")
            self.assertTrue(record["action"].startswith("brew:"))
            self.assertEqual(sim.villager.inventory.get("poultice"), 1)
            self.assertLess(sim.villager.inventory.get("herbs", 0), 4)
            record = sim.act("treat")
            self.assertTrue(record["action"].startswith("treat:"))
            self.assertEqual(sim.villager.inventory.get("poultice", 0), 0)
            self.assertLess(sim.villager.sickness, 20)

    def test_brew_routes_to_the_square(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone, sim.villager.place = "forest", "clearing"
            sim.villager.inventory["herbs"] = 2
            record = sim.act("brew")
            self.assertTrue(record["action"].startswith("go:"))

    def test_brain_treats_severe_sickness_with_a_remedy(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.energy = 100
            sim.villager.hunger = 100
            sim.villager.thirst = 100
            sim.villager.sickness = sim.cfg["needs"]["rest_sickness"]
            sim.villager.inventory["salve"] = 1
            sim.actions.add("treat")  # learned and approved from the dashboard
            self.assertEqual(HeuristicBrain().decide(sim), "treat")


class LeadershipTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def add_villager(self, sim: Simulation):
        newcomer = sim._spawn()
        sim.villagers.append(newcomer)
        return newcomer

    def test_vote_elects_the_most_skilled_candidate(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            rival = self.add_villager(sim)
            rival.skills["leadership"] = 100
            sim.actions.add("vote")
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.act("vote")
            self.assertEqual(sim.leader, rival.name)

    def test_lone_villager_leads_without_a_vote(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.act("vote")
            self.assertEqual(sim.leader, sim.villager.name)

    def test_leader_is_cleared_on_death(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.leader = sim.villager.name
            sim.villager.health = 0.01
            sim.villager.hunger = 0
            sim.villager.thirst = 0
            sim.act("rest")
            self.assertFalse(sim.villager.alive)
            self.assertIsNone(sim.leader)

    def test_leader_survives_a_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.leader = sim.villager.name
            sim._snapshot()
            resumed = Simulation(load_config(), root, seed=7)
            self.assertEqual(resumed.leader, sim.villager.name)

    def test_leader_takes_over_a_shelter_project(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            heir = self.add_villager(sim)
            sim.leader = heir.name
            sim.shelter_project = {"variant": "tent", "name": "tent", "lead": sim.villager.name,
                                   "helpers": [], "phase": "gather", "need": {}, "progress_min": 0,
                                   "total_min": 60}
            sim._shelter_lead_died(sim.villager)
            self.assertEqual(sim.shelter_project["lead"], heir.name)


class MiningTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def light_fire(self, sim: Simulation, zone: str = "forest", place: str = "cave"):
        sim.villager.fire_zone = zone
        sim.villager.fire_place = place
        sim.villager.fire_until = sim.time_min + 240

    def at_cave(self, sim: Simulation, tier: str = "stone"):
        sim.villager.zone = "forest"
        sim.villager.place = "cave"
        sim.villager.pickaxe = True
        sim.villager.pickaxe_tier = tier
        sim.villager.durability["pickaxe"] = PICKAXE_TIERS[tier]["durability"]

    def test_visiting_the_cave_is_remembered(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            self.assertNotIn("cave", sim.visited_places)
            sim._resolve("go:cave")
            self.assertIn("cave", sim.visited_places)
            sim._snapshot()
            self.assertIn("cave", read_snapshot(root)["visited_places"])

    def test_cave_is_explorable_without_a_pickaxe(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.assertTrue(sim._place_accessible("cave"))
            sim.villager.zone = "forest"
            sim.villager.place = "cave"
            self.assertEqual(sim.place, "cave")

    def test_mining_still_needs_a_pickaxe(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.actions.add("mine")
            sim.villager.zone = "forest"
            sim.villager.place = "cave"
            sim.resources["forest.copper_ore"]["amount"] = 10
            self.assertIsNone(sim._reachable_vein())
            self.assertNotIn("mine", sim.action_menu())
            self.assertEqual(sim.act("mine")["action"], "rest")
            self.assertEqual(sim.villager.inventory.get("copper_ore", 0), 0)
            sim.villager.pickaxe = True
            self.assertIsNotNone(sim._reachable_vein())
            self.assertIn("mine", sim.action_menu())

    def test_forge_ladder_upgrades_the_pickaxe(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory.update({"stones": 3, "sticks": 2})
            sim.act("forge_pickaxe")
            self.assertTrue(sim.villager.pickaxe)
            self.assertEqual(sim.villager.pickaxe_tier, "stone")
            sim.villager.inventory.update({"copper_ingot": 2, "sticks": 2})
            sim.act("forge_pickaxe")
            self.assertEqual(sim.villager.pickaxe_tier, "copper")
            self.assertEqual(sim.villager.durability["pickaxe"], 50)

    def test_copper_vein_yields_ore_and_wears_the_pickaxe(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.at_cave(sim)
            sim.resources["forest.copper_ore"]["amount"] = 10
            record = sim.act("mine")
            self.assertGreater(sim.villager.inventory["copper_ore"], 0)
            self.assertLess(sim.resources["forest.copper_ore"]["amount"], 10)
            self.assertLess(sim.villager.durability["pickaxe"], 25)
            self.assertEqual(record["action"], "mine:copper")

    def test_iron_vein_needs_skill_tool_and_light(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.at_cave(sim, "copper")
            sim.villager.skills["mining"] = 90  # level 3
            sim.resources["forest.iron_ore"]["amount"] = 10
            sim.act("mine")  # no fire: only copper is reachable
            self.assertEqual(sim.villager.inventory["iron_ore"], 0)
            self.light_fire(sim)
            sim.villager.place = "cave"
            sim.act("mine")
            self.assertGreater(sim.villager.inventory["iron_ore"], 0)

    def test_charcoal_from_wood_and_driftwood(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            self.light_fire(sim, "village", "square")
            sim.villager.inventory["wood"] = 3
            sim.act("burn_charcoal")
            self.assertEqual(sim.villager.inventory["coal"], 1)
            self.assertEqual(sim.villager.inventory["wood"], 0)
            sim.villager.inventory["driftwood"] = 2
            sim.act("burn_charcoal")
            self.assertEqual(sim.villager.inventory["coal"], 2)
            self.assertEqual(sim.villager.inventory["driftwood"], 0)

    def test_smelt_turns_ore_and_coal_into_an_ingot(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            self.light_fire(sim, "village", "square")
            sim.villager.inventory.update({"copper_ore": 1, "coal": 1})
            sim.act("smelt")
            self.assertEqual(sim.villager.inventory["copper_ingot"], 1)
            self.assertEqual(sim.villager.inventory["coal"], 0)

    def test_crew_approves_a_joiner_after_the_trial(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            helper = sim._spawn()
            sim.villagers.append(helper)
            sim.mine_crew = {"lead": sim.villager.name, "joiners": {helper.name: sim.day}, "helpers": []}
            self.assertEqual(sim._mine_crew_tick(), 1.0)  # trial not over yet
            sim.mine_crew["joiners"][helper.name] = sim.day - sim.cfg["mining"]["trial_days"]
            self.assertEqual(sim._mine_crew_tick(), 1.25)
            self.assertIn(helper.name, sim.mine_crew["helpers"])

    def test_crew_survives_a_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.mine_crew = {"lead": sim.villager.name, "joiners": {}, "helpers": []}
            sim._snapshot()
            resumed = Simulation(load_config(), root, seed=7)
            self.assertEqual(resumed.mine_crew["lead"], sim.villager.name)

    def test_industry_picks_the_next_step(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.actions.add("mine")
            self.at_cave(sim)
            sim.resources["forest.copper_ore"]["amount"] = 10
            self.assertEqual(sim.industry_action(), "mine")

    def test_ore_is_not_a_collectable_material(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            keys = [key for _, key, _ in sim._material_candidates("forest")]
            self.assertNotIn("forest.copper_ore", keys)
            self.assertNotIn("forest.iron_ore", keys)
            self.assertNotIn("forest.gem", keys)
            self.assertNotIn("forest.tailings", keys)

    def test_gem_vein_needs_iron_pickaxe_and_mining_8(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.at_cave(sim, "iron")
            sim.villager.skills["mining"] = 640  # level 8
            self.light_fire(sim)
            sim.villager.place = "cave"
            record = sim.act("mine")
            self.assertEqual(record["action"], "mine:gem")
            self.assertGreater(sim.villager.inventory["gem"], 0)
            self.assertIn("Prospector", sim.villager.achievements)

    def test_mishap_halves_the_haul_or_spikes_wear(self):
        class Seq:
            def __init__(self, values):
                self.values = iter(values)

            def random(self):
                return next(self.values)

        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.cfg["mining"]["fail_chance"] = 1.0
            sim.cfg["mining"]["fail_floor"] = 1.0
            self.at_cave(sim)
            sim.resources["forest.copper_ore"]["amount"] = 10
            sim.rng = Seq([0.0, 0.0])  # mishap, then the partial-yield branch
            sim._mine()
            self.assertEqual(sim.villager.inventory["copper_ore"], 1)
            self.assertEqual(sim.villager.durability["pickaxe"], 23)
            sim.villager.inventory["copper_ore"] = 0
            sim.resources["forest.copper_ore"]["amount"] = 10
            sim.villager.durability["pickaxe"] = 25
            sim.rng = Seq([0.0, 0.9])  # mishap, then the wear-spike branch
            sim._mine()
            self.assertEqual(sim.villager.inventory["copper_ore"], 2)
            self.assertEqual(sim.villager.durability["pickaxe"], 21)

    def test_tailings_slow_forest_regrow(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.resources["forest.tailings"]["amount"] = 0
            sim.resources["forest.wood"]["amount"] = 10
            sim._advance(60)
            plain = sim.resources["forest.wood"]["amount"] - 10
            sim.resources["forest.tailings"]["amount"] = sim.resources["forest.tailings"]["cap"]
            sim.resources["forest.wood"]["amount"] = 10
            sim._advance(60)
            slowed = sim.resources["forest.wood"]["amount"] - 10
            self.assertGreater(plain, 0)
            self.assertAlmostEqual(slowed, plain * (1 - sim.cfg["mining"]["tailings_slow"]), places=3)

    def test_tailings_dirty_the_stream(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "trail"
            sim.resources["forest.tailings"]["amount"] = 0
            sim.villager.sickness = 0
            sim.act("drink")
            clean = sim.villager.sickness
            sim.villager.sickness = 0
            sim.villager.thirst = 50
            sim.resources["forest.tailings"]["amount"] = sim.resources["forest.tailings"]["cap"]
            sim.act("drink")
            self.assertGreater(sim.villager.sickness, clean)

    def test_salt_is_collectable_on_the_beach(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "beach"
            sim.villager.place = "waterline"
            sim.act("collect")
            self.assertGreater(sim.villager.inventory["salt"], 0)

    def test_cure_makes_salted_meat_that_keeps_longer(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory.update({"salt": 1, "meat": 2, "fish": 1})
            sim.villager.freshness["meat"] = 20.0
            record = sim.act("cure")
            self.assertEqual(record["action"], "cure:meat")
            self.assertEqual(sim.villager.inventory["salt"], 0)
            self.assertEqual(sim.villager.inventory["meat"], 0)
            self.assertEqual(sim.villager.inventory["salted_meat"], 2)
            self.assertGreater(sim.villager.freshness["salted_meat"], 99.0)
            sim.villager.freshness["salted_meat"] = 100.0
            sim._spoil(sim.villager, 12)  # 12 h: raw meat would lose a third
            self.assertAlmostEqual(sim.villager.freshness["salted_meat"], 100 - 100 * 12 / 144, places=3)
            sim.villager.inventory["salt"] = 1
            sim.act("cure")
            self.assertEqual(sim.villager.inventory["salted_fish"], 1)
            self.assertEqual(sim.villager.inventory["fish"], 0)
            # Salted food is eaten without the raw sickness streak.
            sim.villager.sickness = 0
            sim.villager.hunger = 50
            sim.act("eat")
            self.assertEqual(sim.villager.inventory["salted_meat"], 1)
            self.assertEqual(sim.villager.sickness, 0)

    def test_smoke_is_discoverable_and_preserves_fish(self):
        from villager import LEARNABLE_ACTIONS
        self.assertEqual(LEARNABLE_ACTIONS["smoke"], ("firemaking", 1, "square"))
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            self.light_fire(sim, "village", "square")
            sim.villager.inventory.update({"sticks": 2, "fish": 3})
            sim.villager.freshness["fish"] = 30.0
            record = sim.act("smoke")
            self.assertEqual(record["action"], "smoke:fish")
            self.assertEqual(sim.villager.inventory["fish"], 0)
            self.assertEqual(sim.villager.inventory["smoked_fish"], 3)
            self.assertEqual(sim.villager.inventory["sticks"], 0)
            sim.villager.freshness["smoked_fish"] = 100.0
            sim._spoil(sim.villager, 24)  # 24 h: raw fish would be gone
            self.assertAlmostEqual(sim.villager.freshness["smoked_fish"], 100 - 100 * 24 / 192, places=3)
            # Without a fire, smoking lights one first instead of converting.
            sim.villager.inventory.update({"sticks": 5, "meat": 1})
            sim.villager.fire_until = 0
            sim.act("smoke")
            self.assertEqual(sim.villager.inventory["meat"], 1)
            self.assertEqual(sim.villager.inventory["smoked_meat"], 0)


class OptionTest(unittest.TestCase):
    """The pure deduce() over a stub context: no Simulation needed."""

    class Ctx:
        def __init__(self, menu):
            self.menu = set(menu)

    def leaf(self, action, weight=1.0, goal="g"):
        return Option(id=action, goal=goal, action=action, weight=weight,
                      available=lambda ctx, a=action: a in ctx.menu)

    def test_unavailable_option_is_pruned_even_at_top_weight(self):
        ctx = self.Ctx({"rest"})
        options = (self.leaf("hunt", weight=99), self.leaf("rest", weight=1))
        self.assertEqual(deduce(options, ctx).action, "rest")

    def test_higher_weight_wins_and_ties_keep_declaration_order(self):
        ctx = self.Ctx({"a", "b", "c"})
        options = (self.leaf("a", 1), self.leaf("b", 5), self.leaf("c", 1))
        self.assertEqual(deduce(options, ctx).action, "b")
        self.assertEqual([found.action for found in deduce_all(options, ctx)], ["b", "a", "c"])

    def test_empty_branch_backtracks_to_the_next_sibling(self):
        ctx = self.Ctx({"rest"})
        dead = Option(id="shelter", goal="g", weight=10, children=(
            Option(id="build", goal="g", action="build", weight=5,
                   available=lambda ctx: "build" in ctx.menu),))
        options = (dead, self.leaf("rest", 1))
        self.assertEqual(deduce(options, ctx).action, "rest")

    def test_recursion_stops_at_the_depth_cap(self):
        ctx = self.Ctx({"deep"})
        node = Option(id="leaf", goal="g", action="deep", weight=1,
                      available=lambda ctx: True)
        for level in range(MAX_OPTION_DEPTH + 1):
            node = Option(id=f"b{level}", goal="g", weight=1, children=(node,))
        self.assertIsNone(deduce((node,), ctx))

    def test_inactive_goal_is_pruned(self):
        ctx = self.Ctx({"hunt"})
        options = (self.leaf("hunt", 10, goal="hunger"),)
        self.assertIsNone(deduce(options, ctx, {"work"}))
        self.assertEqual(deduce(options, ctx, {"hunger"}).action, "hunt")


class DeductionTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_active_goals_follow_state(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.sickness = 0
            goals = sim.active_goals()
            self.assertIn("basic", goals)
            self.assertIn("work", goals)
            self.assertNotIn("sickness", goals)
            self.assertNotIn("night", goals)
            sim.villager.sickness = 40
            self.assertIn("sickness", sim.active_goals())

    def test_deduction_menu_only_returns_engine_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            menu = sim.deduction_menu()
            self.assertTrue(menu)
            self.assertTrue(set(menu) <= set(sim.action_menu()))
            self.assertEqual(len(menu), len(set(menu)))

    def test_deduction_path_is_json_safe_and_round_trips(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.deduction_menu()
            path = sim.brain_status["deduction"]
            self.assertTrue(path)
            self.assertTrue(all(isinstance(weight, (int, float)) and math.isfinite(weight)
                                for _, weight in path))
            self.assertEqual(json.loads(json.dumps(path)), path)
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertEqual(resumed.brain_status.get("deduction"), path)

    def test_survive_goal_follows_the_dna(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            self.assertIn("survive", sim.active_goals())

            def survive_weights(dna):
                sim.villager.dna.update(dna)
                branch = next(option for option in sim.deduction_options()
                              if option.id == "survive")
                return {child.id: child.weight for child in branch.children}

            risky = survive_weights({"risk": 1.0, "thrift": 0.0})
            thrifty = survive_weights({"risk": 0.0, "thrift": 1.0})
            self.assertGreater(risky["hunt"], risky["gather"])
            self.assertGreater(thrifty["gather"], thrifty["hunt"])

    def test_circumstance_rises_with_pressure(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            calm = next(option for option in sim.deduction_options()
                        if option.id == "survive").weight
            sim.villager.hunger = sim.villager.thirst = 0
            urgent = next(option for option in sim.deduction_options()
                          if option.id == "survive").weight
            self.assertGreater(urgent, calm)

    def test_travel_weight_penalizes_distance_and_resolves_zones(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            # A place target, and a zone target resolved to DEFAULT_PLACE[zone].
            for action, place in (("go:square", "square"), ("go:forest", "clearing")):
                expected = 2.0 / (1 + sim._place_walk_minutes("square", place) / 60)
                self.assertAlmostEqual(sim._travel_weight(action, 2.0), expected)


class DecisionQueueTest(unittest.TestCase):
    def test_submit_returns_the_call_result(self):
        self.assertEqual(DecisionQueue().submit(lambda: "rest"), "rest")

    def test_a_failing_call_releases_the_slot(self):
        queue = DecisionQueue()
        with self.assertRaises(ValueError):
            queue.submit(lambda: (_ for _ in ()).throw(ValueError()))
        self.assertEqual(queue.submit(lambda: "ok"), "ok")

    def test_submissions_run_in_fifo_order(self):
        queue = DecisionQueue()
        order = []
        started, gate = threading.Event(), threading.Event()

        def first():
            order.append("first")
            started.set()
            self.assertTrue(gate.wait(5))

        one = threading.Thread(target=lambda: queue.submit(first))
        two = threading.Thread(target=lambda: queue.submit(lambda: order.append("second")))
        one.start()
        self.assertTrue(started.wait(5))
        two.start()
        two.join(0.1)
        self.assertTrue(two.is_alive())  # blocked behind the running call
        self.assertEqual(order, ["first"])
        gate.set()
        one.join(5)
        two.join(5)
        self.assertEqual(order, ["first", "second"])

    def test_interrupted_wait_releases_the_ticket(self):
        queue = DecisionQueue()
        queue._waiting.append(0)  # a ticket ahead of ours, so submit() really waits
        queue._next_ticket = 1
        with mock.patch.object(queue._turn, "wait", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                queue.submit(lambda: "never")
        self.assertEqual(list(queue._waiting), [0])  # our ticket is gone
        queue._waiting.clear()
        self.assertEqual(queue.submit(lambda: "ok"), "ok")

    def test_reentrant_submit_raises_instead_of_deadlocking(self):
        queue = DecisionQueue()
        with self.assertRaises(RuntimeError):
            queue.submit(lambda: queue.submit(lambda: "inner"))
        self.assertEqual(queue.submit(lambda: "ok"), "ok")

    def test_calls_never_overlap(self):
        queue = DecisionQueue()
        active, peak = [0], [0]
        lock, gate = threading.Lock(), threading.Event()

        def call():
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            gate.wait(0.05)  # widen the window a broken lock would overlap in
            with lock:
                active[0] -= 1

        threads = [threading.Thread(target=lambda: queue.submit(call)) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(peak[0], 1)


class BrainTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def calm(self, sim: Simulation) -> None:
        """Warm midday, all stats high: no survival pressure."""
        sim.time_min = 14 * 60
        sim.villager.hunger = sim.villager.thirst = 100
        sim.villager.energy = 100
        sim.villager.health = 100
        sim.villager.sickness = 0
        sim.villager.wetness = 0
        sim.villager.shelter = None

    def test_survival_pressure_fades_when_stats_are_high(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.calm(sim)
            self.assertEqual(sim.survival_pressure(), 0)
            self.assertEqual(sim.survival_tier(), 0)
            self.assertEqual(sim.survival_xp_multiplier(), 1.0)

    def test_survival_pressure_rises_as_needs_fall(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.calm(sim)
            sim.villager.hunger = sim.villager.thirst = 28
            self.assertAlmostEqual(sim.survival_pressure(), 0.2, places=3)
            self.assertEqual(sim.survival_tier(), 2)
            self.assertEqual(sim.survival_xp_multiplier(), 0.5)
            sim.villager.hunger = sim.villager.thirst = 0
            self.assertEqual(sim.survival_pressure(), 1.0)
            self.assertEqual(sim.survival_tier(), 3)
            self.assertEqual(sim.survival_xp_multiplier(), 0.25)

    def test_cold_and_wet_add_to_survival_pressure(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.calm(sim)
            sim.villager.wetness = 100
            sim.conditions = lambda: ["dry"]
            self.assertAlmostEqual(sim.survival_pressure(), 0.35, places=3)
            sim.conditions = lambda: ["cold", "wet"]
            self.assertAlmostEqual(sim.survival_pressure(), 0.7, places=3)
            self.assertEqual(sim.survival_tier(), 3)

    def test_shelter_is_vital_when_cold_without_one(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.calm(sim)
            sim._know_zone("forest")
            sim.villager.zone = "village"
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            sim.conditions = lambda: ["cold"]
            self.assertEqual(HeuristicBrain().vital(sim), "build_shelter")
            sim.villager.shelter = "tent"
            self.assertIsNone(HeuristicBrain().vital(sim))

    def test_night_without_shelter_builds_a_camp_before_sleeping(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.calm(sim)
            sim.time_min = 22 * 60
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.inventory.update({"sticks": 4, "fiber": 2})
            self.assertEqual(HeuristicBrain().vital(sim), "build_shelter")
            sim.villager.shelter = "tent"
            self.assertEqual(HeuristicBrain().vital(sim), "sleep")

    def test_gather_action_stays_in_the_zone_that_has_the_item(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            # Herbs exist in every zone; gathering must not send the villager away.
            for zone, place in (("village", "square"), ("forest", "clearing")):
                sim.villager.zone, sim.villager.place = zone, place
                action = sim.gather_action("herbs")
                self.assertFalse(action and action.startswith("go:")
                                 and action.split(":", 1)[1] != zone, (zone, action))

    def test_shelter_action_does_not_alternate_between_zones(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 22 * 60  # night: shelter is vital
            sim.villager.shelter = None
            sim.villager.camp = None
            sim.villager.inventory.clear()  # nothing to build with
            brain = HeuristicBrain()
            sim.villager.zone = "village"
            sim.villager.place = "square"
            first = brain._shelter_action(sim)
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            second = brain._shelter_action(sim)
            # One target: never travel to one zone only to be sent straight back.
            self.assertFalse(first and second and first != second
                             and first.startswith("go:") and second.startswith("go:"),
                             (first, second))

    def test_night_with_an_existing_camp_does_not_pitch_another(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.calm(sim)
            sim.time_min = 22 * 60
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.inventory.update({"sticks": 4, "fiber": 2})
            sim.villager.camp = {"variant": "bush_tent", "place": "trail"}
            self.assertEqual(HeuristicBrain().vital(sim), "sleep")

    def test_night_without_shelter_sleeps_when_spent(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.calm(sim)
            sim.time_min = 22 * 60
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.villager.inventory.update({"sticks": 4, "fiber": 2})
            sim.villager.energy = 5
            self.assertEqual(HeuristicBrain().vital(sim), "sleep")

    def test_child_uses_the_heuristic(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 10 * 365
            sim.brain_models = {"decision": "fake", "generative": None}
            calls = []
            brain = ModelBrain(decision=lambda *args: calls.append(args) or {"choice": "rest"})
            brain.decide(sim)
            self.assertEqual(calls, [])
            self.assertFalse(sim.brain_status["available"])
            self.assertEqual(sim.brain_status["reason"], "child")

    def test_teen_uses_a_valid_decision(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": None}
            brain = ModelBrain(decision=lambda *args: {"choice": "rest", "escalate": False})
            self.assertEqual(brain.decide(sim), "rest")
            self.assertTrue(sim.brain_status["available"])

    def test_vital_need_overrides_the_decision_model(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.villager.hunger = 10
            sim.villager.inventory["wild_food"] = 1
            sim.brain_models = {"decision": "fake", "generative": None}
            calls = []
            brain = ModelBrain(decision=lambda *args: calls.append(args) or {"choice": "collect"})
            self.assertEqual(brain.decide(sim), "eat")
            self.assertEqual(calls, [])
            self.assertFalse(sim.brain_status["available"])
            self.assertEqual(sim.brain_status["reason"], "vital need")

    def test_invalid_choice_falls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": None}
            brain = ModelBrain(decision=lambda *args: {"choice": "teleport"})
            self.assertNotEqual(brain.decide(sim), "teleport")
            self.assertFalse(sim.brain_status["available"])

    def test_client_error_falls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": None}

            def boom(*args):
                raise TimeoutError

            brain = ModelBrain(decision=boom)
            self.assertTrue(brain.decide(sim))
            self.assertIn("decision failed", sim.brain_status["reason"])

    def test_http_error_keeps_the_server_message(self):
        error = urllib.error.HTTPError(
            "http://x/api/decide", 404, "Not Found", {},
            io.BytesIO(b'{"error":"model \\"d1-omni:latest\\" not found"}'))
        with mock.patch("villager.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(RuntimeError) as raised:
                _post_json("http://x/api/decide", {}, 1)
        self.assertIn("HTTP 404", str(raised.exception))
        self.assertIn("d1-omni:latest", str(raised.exception))

    def test_decision_answers_are_parsed(self):
        parsed = ModelBrain._parse_decision({
            "q_action": {"choice": "hunt", "confidence": 0.73},
            "q_escalate": {"noul": 0.61},
        })
        self.assertEqual(parsed["choice"], "hunt")
        self.assertTrue(parsed["escalate"])
        self.assertFalse(ModelBrain._parse_decision({
            "q_action": {"choice": "rest", "confidence": 0.5},
            "q_escalate": {"noul": 0.1}})["escalate"])
        self.assertIsNone(ModelBrain._parse_decision({"q_action": {"choice": "rest"}})["escalate"])

    def test_ollaya_models_still_use_the_decide_endpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            answers = {"answers": {"q_action": {"choice": "rest", "confidence": 0.9}}}
            with mock.patch("villager._post_json", return_value=answers) as post, \
                    mock.patch("villager.ollama_generate") as gen:
                answer = ModelBrain._ollaya_decision(sim, "laya:latest", ["rest"], sim.cfg["brain"])
            post.assert_called_once()
            gen.assert_not_called()
            self.assertEqual(answer["choice"], "rest")

    def test_resumed_run_keeps_new_model_options(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            saved = sim._db_data()
            saved["config"]["brain"]["decision_models"] = ["laya:latest"]
            sim.config_path = Path(__file__).parent / "world.json"
            sim._apply_loaded(saved)
            self.assertIn("von:latest", sim.cfg["brain"]["decision_models"])

    def test_generative_chance_falls_with_age(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            brain = ModelBrain()
            cfg = sim.cfg["brain"]
            self.assertAlmostEqual(brain._gen_chance(16, cfg), 0.5)
            self.assertAlmostEqual(brain._gen_chance(36, cfg), 0.25)
            self.assertLess(brain._gen_chance(96, cfg), 0.05)

    def test_generative_budget_resets_next_day(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.cfg["brain"]["gen_base_chance"] = 1.0
            sim.cfg["brain"]["gen_daily_budget"] = 1
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": "fake"}
            calls = []
            brain = ModelBrain(decision=lambda *args: {"choice": "rest", "escalate": True},
                               generative=lambda *args: calls.append(1) or "an idea")
            brain.decide(sim)
            brain.decide(sim)
            self.assertEqual(len(calls), 1)
            sim.time_min += 1440
            brain.decide(sim)
            self.assertEqual(len(calls), 2)

    def test_creative_idea_is_stored_but_not_an_action(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.cfg["brain"]["gen_base_chance"] = 1.0
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": "fake"}
            pending = dict(sim.pending)
            brain = ModelBrain(decision=lambda *args: {"choice": "rest", "escalate": True},
                               generative=lambda *args: "try reeds for weaving")
            brain.decide(sim)
            self.assertEqual(sim.villager.creative_idea, "try reeds for weaving")
            self.assertEqual(sim.pending, pending)

    def test_model_swap_applies_to_the_next_decision(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": None, "generative": None}
            brain = ModelBrain(decision=lambda *args: {"choice": "rest", "escalate": False})
            brain.decide(sim)
            self.assertFalse(sim.brain_status["available"])
            sim.brain_models["decision"] = "fake"
            self.assertEqual(brain.decide(sim), "rest")
            self.assertTrue(sim.brain_status["available"])

    def test_model_command_updates_memory_and_log(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            (root / "control").write_text("model:decision:fake\n")
            sim._handle_control()
            self.assertEqual(sim.brain_models["decision"], "fake")
            events = [json.loads(line) for line in read_event_lines(root)
                      if line.strip()]
            self.assertTrue(any(event.get("event") == "model_changed" for event in events))
            (root / "control").write_text("model:decision:none\n")
            sim._handle_control()
            self.assertIsNone(sim.brain_models["decision"])

    def test_action_menu_offers_feasible_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            menu = sim.action_menu()
            self.assertIn("rest", menu)
            self.assertIn("go:forest", menu)
            self.assertIn("explore", menu)
            self.assertNotIn("eat", menu)
            sim.villager.inventory["wild_food"] = 1
            self.assertIn("eat", sim.action_menu())

    def test_collect_leaves_the_menu_without_stock_or_room(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            self.assertIn("collect", sim.action_menu())
            for key, _ in sim.materials["village"]:
                sim.resources[key]["amount"] = 0
            self.assertNotIn("collect", sim.action_menu())
            for key, _ in sim.materials["village"]:
                sim.resources[key]["amount"] = 10
            sim.villager.inventory["wood"] = 1000  # far over carrying capacity
            self.assertNotIn("collect", sim.action_menu())

    def test_model_choice_uses_the_deduced_menu(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": None}
            seen = {}

            def decide(sim_, model, menu, cfg):
                seen["menu"] = menu
                return {"choice": menu[0], "escalate": False}

            brain = ModelBrain(decision=decide)
            chosen = brain.decide(sim)
            self.assertEqual(chosen, seen["menu"][0])
            self.assertTrue(sim.brain_status["available"])
            self.assertIn("deduction", sim.brain_status)

    def test_model_decision_runs_through_the_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": None}
            used = []
            sim.decision_queue = type("Q", (), {
                "submit": lambda self_, call: used.append(1) or call()})()
            brain = ModelBrain(decision=lambda *args: {"choice": "rest", "escalate": False})
            brain.decide(sim)
            self.assertEqual(used, [1])

    def test_invalid_choice_falls_back_to_the_deduction_top(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": None}
            top = sim.deduction_menu()[0]
            brain = ModelBrain(decision=lambda *args: {"choice": "teleport"})
            self.assertEqual(brain.decide(sim), top)
            self.assertFalse(sim.brain_status["available"])
            self.assertIn("deduction", sim.brain_status)

    def test_non_dict_decision_falls_back_to_the_top(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": None}
            seen = {}

            def decide(sim_, model, menu, cfg):
                seen["menu"] = menu
                return "rest"  # a truthy non-dict must not crash decide

            brain = ModelBrain(decision=decide)
            self.assertEqual(brain.decide(sim), seen["menu"][0])

    def test_empty_deduction_falls_back_to_the_action_menu(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.age_days = 16 * 365
            sim.brain_models = {"decision": "fake", "generative": None}
            sim.deduction_menu = lambda: []
            seen = {}

            def decide(sim_, model, menu, cfg):
                seen["menu"] = menu
                return {"choice": menu[0], "escalate": False}

            brain = ModelBrain(decision=decide)
            self.assertEqual(brain.decide(sim), sim.action_menu()[0])
            self.assertEqual(seen["menu"][0], sim.action_menu()[0])
            self.assertTrue(set(seen["menu"]) <= set(sim.action_menu()))


class NameGenerationTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def test_fallback_pools_are_gender_matched_and_ten_each(self):
        self.assertEqual(len(NAMES["female"]), 10)
        self.assertEqual(len(NAMES["male"]), 10)
        self.assertFalse(set(NAMES["female"]) & set(NAMES["male"]))
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            for gender in ("female", "male"):
                for _ in range(50):
                    self.assertIn(sim._generate_name(gender), NAMES[gender])
            spawned = sim._spawn()
            self.assertIn(spawned.name, NAMES[spawned.gender])

    def test_fallback_avoids_names_already_in_the_roster(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villagers = [Villager(name=name, gender="female", weight_kg=60) for name in NAMES["female"][:-1]]
            for _ in range(50):
                self.assertEqual(sim._generate_name("female"), NAMES["female"][-1])

    def test_generative_model_names_the_villager(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.brain_models["generative"] = "fake"
            prompts = []

            def fake(url, model, prompt, timeout):
                prompts.append(prompt)
                return "  Luna.\n"

            with mock.patch("villager.ollama_generate", fake):
                self.assertEqual(sim._generate_name("female"), "Luna")
            self.assertIn("female", prompts[0])

    def test_bad_generated_name_falls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.brain_models["generative"] = "fake"
            sim.villagers = [Villager(name="Luna", gender="female", weight_kg=60)]
            with mock.patch("villager.ollama_generate", side_effect=OSError):
                self.assertIn(sim._generate_name("male"), NAMES["male"])
            with mock.patch("villager.ollama_generate", return_value=""):
                self.assertIn(sim._generate_name("male"), NAMES["male"])
            # A name already in the roster is refused too.
            with mock.patch("villager.ollama_generate", return_value="Luna"):
                self.assertNotEqual(sim._generate_name("female"), "Luna")


class DataSplitTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7, resume: bool = True) -> Simulation:
        return Simulation(load_config(), root, seed=seed, resume=resume)

    def test_migration_rng_sequence_matches_legacy_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim._snapshot()
            legacy = read_snapshot(root)
            expected = list(legacy.get("rng_state"))
            legacy_draws = None
            sim._write_settings()
            # Legacy resume draws (via a fresh legacy-only copy).
            with tempfile.TemporaryDirectory() as other:
                oroot = Path(other)
                (oroot / "state.json").write_text(json.dumps(legacy))
                legacy_sim = self.make_sim(oroot)
                legacy_draws = [legacy_sim.rng.random() for _ in range(3)]
                migrated_draws = [legacy_sim.rng.random() for _ in range(0)]
            # Migrated resume in the original root draws identically.
            migrated = self.make_sim(root)
            migrated_draws = [migrated.rng.random() for _ in range(3)]
            self.assertEqual(migrated_draws, legacy_draws)
            self.assertEqual(expected[0], migrated.rng.getstate()[0])

    def test_notes_enumeration_no_double_xp_after_migration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "notes.txt").write_text("[day 1 06:00 · village] foraging: berries grow fast\n")
            sim = self.make_sim(root)
            notes = sim.notes()
            self.assertEqual([n["index"] for n in notes], [0])
            self.assertEqual(len(sim.discovered_notes), 1)
            again = self.make_sim(root)
            self.assertEqual(again.discovered_notes, [0])

    def test_roster_order_and_duplicate_names_survive_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            dup = Villager(name=sim.villager.name, gender="female", weight_kg=55)
            sim.villagers.append(dup)
            third = Villager(name="Zed", gender="male", weight_kg=60)
            sim.villagers.append(third)
            sim.active = 2
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertEqual([v.name for v in resumed.villagers],
                             [sim.villagers[0].name, sim.villagers[0].name, "Zed"])
            self.assertEqual(resumed.villager.name, "Zed")

    def test_reset_full_wipe_and_reboot_no_reimport(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim._append_log({"day": 1, "clock": "06:00", "event": "command", "command": "speed:2"})
            sim.speed = 3
            sim._write_settings()
            self.assertGreater(sim.sdb.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            sim._reset_world()
            self.assertEqual(sim.speed, 1)
            fresh_name = sim.villager.name
            self.assertEqual(sim.sdb.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            self.assertEqual(sim.notes(), [])
            settings = json.loads((root / "settings.json").read_text())
            self.assertEqual(settings["speed"], 1)
            rebooted = self.make_sim(root)
            self.assertEqual(rebooted.villager.name, fresh_name)
            self.assertEqual(rebooted.sdb.execute("SELECT count(*) FROM events").fetchone()[0], 0)

    def test_cli_reset_path_wipes_without_importing_legacy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim._append_log({"day": 1, "clock": "06:00", "event": "command", "command": "speed:2"})
            sim._snapshot()
            (root / "events.jsonl").write_text(json.dumps({"day": 9, "event": "stale"}) + "\n")
            fresh = self.make_sim(root, resume=False)
            self.assertEqual(fresh.sdb.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            self.assertEqual(fresh.day, 1)


class WellTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def plant_well(self, sim: Simulation, root: Path, x: int, y: int) -> Path:
        import sqlite3
        path = root / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE IF NOT EXISTS map_objects (id INTEGER PRIMARY KEY, kind TEXT, x INTEGER, y INTEGER)")
        conn.execute("INSERT INTO map_objects(kind, x, y) VALUES ('well', ?, ?)", (x, y))
        conn.commit()
        conn.close()
        sim.map_db_path = path
        return path

    def near_square_sim(self, folder):
        root = Path(folder)
        sim = self.make_sim(root)
        self.plant_well(sim, root, -1, 1)  # footprint touches the square's ring
        sim.villager.zone = "village"
        sim.villager.place = "square"
        return sim

    def test_near_well_menu_and_vital(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.plant_well(sim, root, 29, 13)  # Chebyshev 1 of the sand cell (30, 12)
            sim.villager.zone = "beach"
            sim.villager.place = "sand"
            sim.villager.thirst = 10
            self.assertTrue(sim._near_well())
            self.assertEqual(sim._water_source(), "well")
            self.assertIn("drink", sim.action_menu())
            self.assertIn("fill", sim.action_menu())
            self.assertEqual(HeuristicBrain().vital(sim), "drink")

    def test_drink_at_well_restores_thirst(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.near_square_sim(folder)
            sim.villager.thirst = 10
            record = sim.act("drink")
            self.assertEqual(record["action"], "drink:well")
            self.assertGreater(sim.villager.thirst, 95)
            self.assertEqual(sim.villager.sickness, 0)

    def test_fill_at_well_gives_clean_water(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.near_square_sim(folder)
            record = sim.act("fill")
            self.assertEqual(record["action"], "fill:well")
            self.assertEqual(sim.villager.inventory.get("clean_water", 0),
                             sim.cfg["water"]["carry_amount"])

    def test_missing_or_broken_map_db_no_crash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.map_db_path = root / "missing.db"
            self.assertEqual(sim._wells(), [])
            (root / "broken.db").write_text("not sqlite")
            sim.map_db_path = root / "broken.db"
            self.assertEqual(sim._wells(), [])
            sim.villager.zone = "village"
            sim.villager.thirst = 10
            sim.act("drink")  # falls back to the village well resource
            self.assertGreater(sim.villager.thirst, 95)

    def test_shelter_claim_excludes_well_cells(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.near_square_sim(folder)
            cell = sim._claim_object_cell(sim.villager, "shelter_cell")
            self.assertNotIn(cell, {(-1, 1), (0, 1), (-1, 2), (0, 2)})
            self.assertEqual(cell, (1, 1))

    def test_place_walk_minutes_by_distance(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.assertEqual(sim._place_walk_minutes("square", "shelter"), 1)
            self.assertEqual(sim._place_walk_minutes("square", "cave"), 4)
            sim.villager.shelter = "tent"
            record = sim.act("go:shelter")
            self.assertEqual(record["minutes"], 1)
            self.assertAlmostEqual(record["distance"], 4.2426, places=3)

    def test_zone_walk_minutes_by_distance(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            # Default places: square (0, 0), clearing (-30, 25), sand (30, 12), shore (12, -30).
            self.assertEqual(sim._walk_minutes("village", "forest"), 2)
            self.assertEqual(sim._walk_minutes("village", "beach"), 2)
            self.assertEqual(sim._walk_minutes("forest", "coast"), 4)
            self.assertEqual(sim._walk_minutes("beach", "coast"), 3)
            self.assertEqual(sim._walk_minutes("village", "village"), 1)  # minimum

    def test_run_is_faster_and_costs_more_per_minute(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.traits = []
            sim.villager.energy = 100
            self.assertIn("run:forest", sim.action_menu())
            sim.villager.energy = 5
            self.assertNotIn("run:forest", sim.action_menu())
            sim.villager.energy = 100
            sim.villager.zone = "village"
            walk_min, _, walk_energy = sim._resolve("go:forest")
            sim.villager.energy = 100
            sim.villager.zone = "village"
            run_min, _, run_energy = sim._resolve("run:forest")
            self.assertLess(run_min, walk_min)
            # Double energy rate per minute, half the minutes: same energy per distance.
            self.assertAlmostEqual(run_energy / run_min, 2 * walk_energy / walk_min, places=3)


class BonfireTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def plant_bonfire(self, sim: Simulation, root: Path, x: int, y: int) -> Path:
        import sqlite3
        path = root / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE IF NOT EXISTS map_objects (id INTEGER PRIMARY KEY, kind TEXT, x INTEGER, y INTEGER)")
        conn.execute("INSERT INTO map_objects(kind, x, y) VALUES ('bonfire', ?, ?)", (x, y))
        conn.commit()
        conn.close()
        sim.map_db_path = path
        return path

    def near_square_sim(self, folder):
        root = Path(folder)
        sim = self.make_sim(root)
        self.plant_bonfire(sim, root, -1, 1)  # footprint touches the square's ring
        sim.villager.zone = "village"
        sim.villager.place = "square"
        return sim

    def test_near_bonfire_menu_and_lighting(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.near_square_sim(folder)
            sim.villager.inventory["sticks"] = 2
            self.assertTrue(sim._near_bonfire())
            self.assertIn("light_bonfire", sim.action_menu())
            record = sim.act("light_bonfire")
            self.assertEqual(record["action"], "light_bonfire")
            self.assertEqual(sim.villager.inventory["sticks"], 0)
            self.assertTrue(sim.near_fire)
            self.assertGreater(sim.villager.skills["firemaking"], 0)

    def test_light_bonfire_refused_without_asset(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory["sticks"] = 2
            sim.act("light_bonfire")
            self.assertFalse(sim.fire_lit)
            self.assertEqual(sim.villager.inventory["sticks"], 2)

    def test_gather_fire_energy_and_sociability(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_until = sim.time_min + 60
            minutes, performed, delta = sim._resolve("gather_fire")
            self.assertEqual((minutes, performed, delta), (30, "gather_fire", 2))
            self.assertEqual(sim.villager.gathered_night, 0)  # daytime gather
            for _ in range(3):
                sim._drift_dna(sim.villager, "gather_fire")
            self.assertEqual(sim.villager.dna["sociability"], 0.51)

    def test_night_habit_gathers_once_when_sociable(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 20 * 60  # 20:00, night
            sim.villager.dna["sociability"] = 0.6
            sim.villager.energy = 60
            sim.villager.shelter = "tent"
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_until = sim.time_min + 120
            self.assertEqual(HeuristicBrain().vital(sim), "gather_fire")
            sim.act("gather_fire")
            self.assertEqual(sim.villager.gathered_night, sim.day)
            self.assertEqual(HeuristicBrain().vital(sim), "sleep")

    def test_night_habit_sleeps_when_not_sociable(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 20 * 60
            sim.villager.dna["sociability"] = 0.2
            sim.villager.energy = 60
            sim.villager.shelter = "tent"
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_until = sim.time_min + 120
            self.assertEqual(HeuristicBrain().vital(sim), "sleep")

    def test_night_habit_lesser_sociability_and_energy_still_gather(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 20 * 60
            sim.villager.dna["sociability"] = 0.3
            sim.villager.energy = 6
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_until = sim.time_min + 120
            self.assertEqual(HeuristicBrain().vital(sim), "gather_fire")
            sim.villager.energy = 5
            self.assertEqual(HeuristicBrain().vital(sim), "sleep")

    def test_bonfire_near_means_in_village_with_bonfire(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            # Bonfire far from every village place cell, but on drawn village cells.
            self.plant_bonfire(sim, root, 10, 10)
            path = sim.map_db_path
            import sqlite3
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE IF NOT EXISTS drawn_zones (x INTEGER, y INTEGER, template TEXT)")
            conn.executemany("INSERT INTO drawn_zones(x, y, template) VALUES (?, ?, 'village')",
                             [(x, y) for x in (10, 11) for y in (10, 11)])
            conn.commit()
            conn.close()
            sim.villager.zone = "village"
            sim.villager.place = "shelter"
            self.assertTrue(sim._near_bonfire())
            sim.villager.zone = "forest"
            self.assertFalse(sim._near_bonfire())

    def test_night_habit_lights_nearby_bonfire_first(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.near_square_sim(folder)
            sim.time_min = 20 * 60
            sim.villager.dna["sociability"] = 0.6
            sim.villager.energy = 60
            sim.villager.inventory["sticks"] = 2
            self.assertEqual(HeuristicBrain().vital(sim), "light_bonfire")

    def test_missing_or_broken_map_db_no_crash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.map_db_path = root / "missing.db"
            self.assertEqual(sim._bonfires(), [])
            self.assertFalse(sim._near_bonfire())
            (root / "broken.db").write_text("not sqlite")
            sim.map_db_path = root / "broken.db"
            self.assertEqual(sim._bonfires(), [])


class BoatAccessTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def plant_boat(self, sim: Simulation, root: Path, x: int, y: int, rot: str = "") -> Path:
        import sqlite3
        path = root / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE IF NOT EXISTS map_objects (id INTEGER PRIMARY KEY, "
                     "kind TEXT, x INTEGER, y INTEGER, rot TEXT NOT NULL DEFAULT '')")
        conn.execute("INSERT INTO map_objects(kind, x, y, rot) VALUES ('boat', ?, ?, ?)",
                     (x, y, rot))
        conn.commit()
        conn.close()
        sim.map_db_path = path
        return path

    def coast_sim(self, folder) -> Simulation:
        sim = self.make_sim(Path(folder))
        sim.villager.zone = "coast"
        sim.villager.place = "sea"
        return sim

    def test_near_plotted_boat_lets_boatless_villager_enter_sea(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.coast_sim(folder)
            self.plant_boat(sim, Path(folder), 7, -42)  # beside the sea cell (6, -42)
            self.assertFalse(sim.villager.boat)
            self.assertTrue(sim._near_boat())
            self.assertTrue(sim._has_boat())
            self.assertEqual(sim.place, "sea")

    def test_horizontal_boat_footprint_counts(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.coast_sim(folder)
            self.plant_boat(sim, Path(folder), 6, -41, rot="h")  # 6..7 x -41
            self.assertTrue(sim._has_boat())
            self.assertEqual(sim.place, "sea")

    def test_far_plotted_boat_does_not_help(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.coast_sim(folder)
            self.plant_boat(sim, Path(folder), 20, -42)
            self.assertFalse(sim._near_boat())
            self.assertFalse(sim._has_boat())
            self.assertEqual(sim.place, "shore")

    def test_built_boat_still_works_without_map_db(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.coast_sim(folder)
            sim.villager.boat = True
            self.assertTrue(sim._has_boat())
            self.assertEqual(sim.place, "sea")

    def test_missing_or_broken_map_db_no_crash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.coast_sim(folder)
            sim.map_db_path = root / "missing.db"
            self.assertEqual(sim._boats(), [])
            self.assertFalse(sim._has_boat())
            self.assertEqual(sim.place, "shore")
            (root / "broken.db").write_text("not sqlite")
            sim.map_db_path = root / "broken.db"
            self.assertEqual(sim._boats(), [])
            self.assertFalse(sim._near_boat())


class TravelAccessTest(unittest.TestCase):
    def make_sim(self, root: Path, seed: int = 7) -> Simulation:
        return Simulation(load_config(), root, seed=seed)

    def plant_zones(self, sim: Simulation, root: Path, rows: list) -> Path:
        import sqlite3
        path = root / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE IF NOT EXISTS drawn_zones (x INTEGER, y INTEGER, template TEXT)")
        conn.executemany("INSERT INTO drawn_zones(x, y, template) VALUES (?, ?, ?)",
                         [(x, y, t) for (x, y), t in rows])
        conn.commit()
        conn.close()
        sim.map_db_path = path
        return path

    def test_roams_every_zone_without_drawn_zones(self):
        # Only a mining row exists: forest, beach and coast are still reachable.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.plant_zones(sim, root, [((20, 0), "mining")])
            sim.villager.zone = "village"
            sim.villager.place = "square"
            menu = sim.action_menu()
            for zone in ("forest", "beach", "coast"):
                self.assertIn(f"go:{zone}", menu)

    def test_roams_places_without_drawn_zones(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.plant_zones(sim, root, [((20, 0), "mining")])
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            menu = sim.action_menu()
            self.assertIn("go:trail", menu)
            self.assertIn("go:cave", menu)  # no pickaxe needed to explore
            record = sim.act("go:cave")
            self.assertEqual(record["action"], "go:cave")
            self.assertEqual(sim.villager.place, "cave")

    def test_sea_still_needs_a_boat(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "coast"
            sim.villager.place = "shore"
            self.assertNotIn("go:sea", sim.action_menu())
            self.assertEqual(sim.act("go:sea")["action"], "rest")
            self.assertEqual(sim.villager.place, "shore")
            sim.villager.boat = True
            self.assertIn("go:sea", sim.action_menu())
            self.assertEqual(sim.act("go:sea")["action"], "go:sea")
            self.assertEqual(sim.villager.place, "sea")

    def test_main_shelter_blocked_without_village_known_falls_back_to_camping(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.plant_zones(sim, root, [((20, 0), "forest")])  # no village anywhere
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory.update({"sticks": 8, "stones": 2, "fiber": 2})
            self.assertIn("build_shelter", sim.action_menu())  # crude ready
            sim.act("build_shelter")
            # The 1-hour camping tent finishes in one work action.
            self.assertIsNone(sim.shelter_project)
            self.assertEqual(sim.villager.shelter, "bush_tent")
            self.assertEqual(sim.villager.camp["variant"], "bush_tent")
            self.assertNotEqual(tuple(sim.villager.shelter_cell), TOTEM_CELL)

    def test_main_shelter_project_never_anchored_on_the_totem(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            rows = [((x, y), "no_build") for x in range(-6, 7) for y in range(-6, 7)
                    if (x, y) != TOTEM_CELL]
            rows.append(((-7, 0), "village"))
            self.plant_zones(sim, root, rows)
            self.assertTrue(sim._start_shelter_project(SHELTER_BY_ID["cabin"]))
            anchor = tuple(sim.shelter_project["anchor"])
            self.assertNotEqual(anchor, TOTEM_CELL)
            self.assertNotEqual(sim._drawn_template_at(anchor), "no_build")
            self.assertEqual(anchor, (-7, 0))

    def test_loading_a_saved_project_moves_a_totem_anchor(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            rows = [((x, y), "no_build") for x in range(-2, 3) for y in range(-2, 3)
                    if (x, y) != TOTEM_CELL]
            rows.append(((3, 3), "village"))
            self.plant_zones(sim, root, rows)
            project = sim._load_shelter_project({"variant": "cabin", "lead": sim.villager.name,
                                                 "anchor": [0, 0]})
            self.assertEqual(project["anchor"], [3, 3])

    def test_camping_shelter_not_started_in_no_build_zone(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.plant_zones(sim, root, [((PLACE_CELLS["clearing"]), "no_build")])
            sim.villager.inventory.update({"sticks": 8, "stones": 2, "fiber": 2})
            sim.villager.zone = "forest"
            sim.villager.place = "clearing"
            sim.act("build_shelter")
            self.assertIsNone(sim.shelter_project)

    def test_main_shelter_allowed_with_village_known_anywhere(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.plant_zones(sim, root, [((20, 0), "village")])
            sim.villager.zone = "village"
            sim.villager.place = "square"
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            sim.villager.inventory["fiber"] = 0
            sim.act("build_shelter")
            self.assertIsNotNone(sim.shelter_project)
            self.assertFalse(sim.shelter_project["camping"])
            self.assertEqual(sim.shelter_project["variant"], "tent")

    def test_missing_db_disables_gating(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.map_db_path = root / "missing.db"
            sim.villager.zone = "village"
            sim.villager.place = "square"
            menu = sim.action_menu()
            self.assertIn("go:forest", menu)
            self.assertIn("go:beach", menu)
            self.assertIn("go:coast", menu)
            sim.villager.zone = "forest"
            sim.villager.place = "trail"
            sim.villager.pickaxe = True
            self.assertIn("go:cave", sim.action_menu())

    def test_missing_table_disables_gating(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            path = root / "map.db"
            sqlite3.connect(path).close()
            sim.map_db_path = path
            sim.villager.zone = "village"
            sim.villager.place = "square"
            self.assertIn("go:beach", sim.action_menu())


class GatheringTest(unittest.TestCase):
    def make_sim(self, root: Path) -> Simulation:
        return Simulation(load_config(), root, seed=7)

    def learn_governance(self, sim: Simulation) -> None:
        sim.villager.skills["leadership"] = 10  # level 1 unlocks the child skill
        sim.approved_skills.add("governance")
        sim.leader = sim.villager.name

    def test_governance_is_a_leadership_child(self):
        from villager import SKILL_TREE
        self.assertEqual(SKILL_TREE["governance"], ("leadership", 1))

    def test_gatherings_need_governance(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.assertFalse(sim.governance_known())
            self.assertEqual(sim.available_gatherings(), [])
            self.learn_governance(sim)
            self.assertTrue(sim.governance_known())
            self.assertIn("council", [entry["id"] for entry in sim.available_gatherings()])

    def test_leader_holds_a_gathering_and_it_cools_down(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.learn_governance(sim)
            sim.time_min = 12 * 60
            sociability = sim.villager.dna.get("sociability", DNA_DEFAULT_WEIGHT)
            record = sim.act("gather:council")
            self.assertEqual(record["action"], "gather:council")
            self.assertEqual(record["minutes"], 60)
            self.assertGreater(sim.villager.dna["sociability"], sociability)
            self.assertGreater(sim.villager.skills["leadership"], 10)
            self.assertGreater(sim.gathering_cooldowns["council"], sim.time_min)
            self.assertNotIn("council", [entry["id"] for entry in sim.available_gatherings()])

    def test_only_the_leader_can_hold_a_gathering(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.learn_governance(sim)
            sim.leader = "someone else"
            record = sim.act("gather:council")
            self.assertEqual(record["action"], "rest")
            self.assertNotIn("council", sim.gathering_cooldowns)

    def test_invalid_gathering_falls_back_to_rest(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.learn_governance(sim)
            record = sim.act("gather:nothing")
            self.assertEqual(record["action"], "rest")

    def test_cooldown_expires_after_its_days(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.learn_governance(sim)
            sim.time_min = 12 * 60
            sim.act("gather:council")
            sim.time_min += 3 * MINUTES_PER_DAY
            self.assertIn("council", [entry["id"] for entry in sim.available_gatherings()])

    def test_bonfire_tale_needs_night_and_fire(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            self.learn_governance(sim)
            sim.time_min = 22 * 60
            ids = [entry["id"] for entry in sim.available_gatherings()]
            self.assertNotIn("bonfire_tale", ids)  # no fire yet
            sim.villager.fire_zone = sim.villager.zone
            sim.villager.fire_until = sim.time_min + 100
            sim.villager.fire_place = ""
            ids = [entry["id"] for entry in sim.available_gatherings()]
            self.assertIn("bonfire_tale", ids)

    def test_control_plans_a_gathering_for_the_leader(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.learn_governance(sim)
            (root / "control.d").mkdir()
            (root / "control.d" / "1.cmd").write_text("gathering:council")
            sim._handle_control()
            self.assertEqual(sim.planned_gathering, "council")
            self.assertEqual(sim.governance_action(), "gather:council")

    def test_gatherings_survive_a_snapshot_and_reset_clears_them(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            self.learn_governance(sim)
            sim.time_min = 12 * 60
            sim.act("gather:council")
            sim._snapshot()
            resumed = self.make_sim(root)
            self.assertIn("council", resumed.gathering_cooldowns)
            resumed._reset_world()
            self.assertIsNone(resumed.planned_gathering)
            self.assertEqual(resumed.gathering_cooldowns, {})

    def test_old_save_without_gatherings_loads_defaults(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            conn = sqlite3.connect(root / "state.db")
            world = json.loads(conn.execute(
                "SELECT value FROM meta WHERE key='world_json'").fetchone()[0])
            world.pop("gatherings", None)
            conn.execute("UPDATE meta SET value=? WHERE key='world_json'", (json.dumps(world),))
            conn.commit()
            conn.close()
            resumed = self.make_sim(root)
            self.assertIsNone(resumed.planned_gathering)
            self.assertEqual(resumed.gathering_cooldowns, {})


if __name__ == "__main__":
    unittest.main()
