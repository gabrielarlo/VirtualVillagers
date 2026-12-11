import json
import os
import tempfile
import unittest
from pathlib import Path

from villager import (RECIPES, WATER_RESOURCES, HeuristicBrain, Simulation, level_for,
                      load_config, month_of, weather_at)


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
            state = json.loads((root / "state.json").read_text())
            self.assertIn("villager", state)
            self.assertIn("resources", state)
            events = (root / "events.jsonl").read_text().splitlines()
            self.assertGreater(len(events), 10)
            for line in events:
                json.loads(line)

    def test_temperature_follows_the_day(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            self.assertEqual(sim.temperature_c, 32.5)  # July mean 28.5 + 4
            sim.time_min = 2 * 60
            self.assertEqual(sim.temperature_c, 24.5)
            sim._snapshot()
            state = json.loads((Path(folder) / "state.json").read_text())
            self.assertEqual(state["temperature"], 24.5)
            self.assertEqual(state["weather"], sim.weather)

    def test_temperature_follows_the_month(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60  # day 1, July, 14:00
            july = sim.temperature_c
            sim.time_min = 180 * 1440 + 14 * 60  # day 181, January, 14:00
            self.assertLess(sim.temperature_c, july)

    def test_month_mapping(self):
        self.assertEqual(month_of(1), 7)    # July
        self.assertEqual(month_of(31), 8)   # August
        self.assertEqual(month_of(181), 1)  # January
        self.assertEqual(month_of(301), 5)  # May
        self.assertEqual(month_of(361), 7)  # next year's July

    def test_weather_at_is_deterministic(self):
        self.assertEqual(weather_at(1, 12), "rain")
        self.assertEqual(weather_at(1, 9), "fog")
        self.assertEqual(weather_at(1, 6), "clear")
        self.assertEqual(weather_at(1, 12), weather_at(1, 13))  # same 3-hour block

    def test_weather_is_wetter_in_the_rainy_season(self):
        def rainy_days(start: int) -> int:
            return sum(weather_at(day, hour) == "rain"
                       for day in range(start, start + 30) for hour in range(0, 24, 3))
        self.assertGreater(rainy_days(1), rainy_days(181))  # July vs January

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
            sim.time_min = 14 * 60
            sim.villager.thirst = 100
            sim._advance(60)
            hot_thirst = sim.villager.thirst
            sim.time_min = 8 * 60
            sim.villager.thirst = 100
            sim._advance(60)
            self.assertLess(hot_thirst, sim.villager.thirst)  # heat drains more
            sim.time_min = 180 * 1440 + 2 * 60  # January, 02:00: cold
            sim.villager.energy = 100
            sim._advance(60)
            self.assertLess(sim.villager.energy, 100)  # cold costs energy

    def test_rain_slows_walking_without_inflating_distance(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60
            self.assertEqual(sim.weather, "rain")
            record = sim.act("go:forest")
            self.assertEqual(record["minutes"], 30)  # 20 base minutes * 1.5
            self.assertEqual(record["distance"], 80.0 * 20)
            self.assertEqual(record["weather"], "rain")

    def test_drink_restores_thirst(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.thirst = 10
            sim.act("drink")
            self.assertGreater(sim.villager.thirst, 95)

    def test_consecutive_raw_food_causes_mild_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["food"] = 10
            for _ in range(3):
                sim.act("eat")
            self.assertGreater(sim.villager.sickness, 0)
            self.assertEqual(sim.villager.raw_streak, 0)

    def test_meal_resets_raw_food_streak(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["food"] = 2
            sim.act("eat")
            sim.act("eat")
            self.assertEqual(sim.villager.raw_streak, 2)
            sim.villager.inventory["meal"] = 1
            sim.act("eat")
            self.assertEqual(sim.villager.raw_streak, 0)

    def test_sickness_does_not_stack_and_fades_with_time(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.inventory["food"] = 10
            for _ in range(3):
                sim.act("eat")
            first = sim.villager.sickness
            for _ in range(5):
                sim.act("eat")
            self.assertLessEqual(sim.villager.sickness, first)
            sim._advance(600)
            self.assertEqual(sim.villager.sickness, 0)

    def test_sickness_changes_the_routine(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.energy = 100
            sim.villager.hunger = 100
            sim.villager.thirst = 100
            brain = HeuristicBrain()
            normal = brain.decide(sim)
            sim.villager.sickness = 10
            self.assertEqual(brain.decide(sim), "rest")
            self.assertNotIn(normal, ("rest", "sleep"))

    def test_hunger_still_wins_over_sickness(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 14 * 60
            sim.villager.hunger = 10
            sim.villager.inventory["food"] = 1
            sim.villager.sickness = 10
            self.assertEqual(HeuristicBrain().decide(sim), "eat")

    def test_farm_harvests_when_crops_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.resources["village.crops"]["amount"] = 10
            sim.act("farm")
            self.assertEqual(sim.villager.inventory["food"], 5)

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
            self.assertIn("· clearing] saw tracks in the mud", (root / "notes.txt").read_text())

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
            sim.villager.skills["building"] = 40  # building level 2 unlocks engineering
            sim.villager.zone = "forest"
            for _ in range(12):
                sim.act("chop")
            self.assertGreaterEqual(sim.villager.skill_level("engineering"), 1)

    def test_state_without_new_skill_still_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = self.make_sim(root)
            first.act("rest")
            state = json.loads((root / "state.json").read_text())
            state["villager"]["skills"].pop("engineering", None)
            (root / "state.json").write_text(json.dumps(state))
            resumed = Simulation(load_config(), root)
            resumed.villager.skills["building"] = 40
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
            sim.time_min = 11 * 60 + 36  # fog block, rain starts at 12:00
            self.assertEqual(sim.weather, "fog")
            sim._advance(48)  # 24 minutes of rain
            self.assertAlmostEqual(sim.villager.wetness, 16.0)

    def test_shelter_only_covers_the_village(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.time_min = 12 * 60  # rain block
            sim.villager.shelter = "cabin"
            sim.villager.zone = "coast"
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
            sim.time_min = 14 * 60  # 32.5 C, above cold_c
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
            sim.time_min = 180 * 1440 + 2 * 60  # January 02:00: cold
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
            sim.villager.wetness = 100
            record = sim.act("go:forest")
            self.assertEqual(record["minutes"], 25)  # 20 base minutes * 1.25 wet

    def test_old_state_without_wetness_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = json.loads((root / "state.json").read_text())
            state["villager"].pop("wetness", None)
            state.pop("conditions", None)
            (root / "state.json").write_text(json.dumps(state))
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


    def test_log_rotates_at_size_cap(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = load_config()
            config["log_max_bytes"] = 400
            sim = Simulation(config, root, seed=1)
            for _ in range(20):
                sim.act("rest")
            self.assertTrue((root / "events.jsonl.1").exists())
            self.assertLess((root / "events.jsonl").stat().st_size, 800)


    def test_state_snapshot_is_batched(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = load_config()
            config["snapshot_every"] = 100
            sim = Simulation(config, root, seed=1)
            for _ in range(5):
                sim.act("rest")
            saved = json.loads((root / "state.json").read_text())
            self.assertLess(saved["time_min"], sim.time_min)
            sim._snapshot()
            saved = json.loads((root / "state.json").read_text())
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
            self.assertEqual(sim.weather, "clear")  # pinned: the walk test needs clear weather
            record = sim.act("go:forest")
            self.assertEqual(record["minutes"], 20)
            self.assertIn("(20 min)", record["detail"])
            self.assertEqual(record["distance"], 80.0 * 20)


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

    def test_craft_cooks_meal(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.skills["firemaking"] = 10  # firemaking level 1 unlocks cooking
            sim.villager.fire_zone = "village"
            sim.villager.fire_until = sim.time_min + 60
            sim.villager.inventory.update({"fish": 1, "sticks": 1})
            sim.act("craft")
            self.assertEqual(sim.villager.inventory["meal"], 1)
            self.assertEqual(sim.villager.inventory["fish"], 0)
            self.assertEqual(sim.villager.meals_cooked, 1)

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
            state = json.loads((root / "state.json").read_text())
            for key in ("fire_zone", "fire_until", "meals_cooked"):
                state["villager"].pop(key, None)
            (root / "state.json").write_text(json.dumps(state))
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
            sim.villager.inventory.update({"meal": 1, "food": 1})
            sim.act("eat")
            self.assertEqual(sim.villager.inventory["meal"], 0)
            self.assertEqual(sim.villager.inventory["food"], 1)
            self.assertGreater(sim.villager.hunger, 60)

    def test_experiment_proposes_without_consuming(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"food": 2, "sticks": 2})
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
            sim.villager.inventory.update({"food": 2, "sticks": 2})
            sim.act("experiment")
            sim.act("experiment")
            self.assertEqual(len(sim.pending), 1)

    def test_approve_and_reject_via_control(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "village"
            sim.villager.inventory.update({"food": 1, "sticks": 1})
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
            sim.villager.inventory.update({"food": 1, "sticks": 1})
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
            sim.villager.inventory.update({"food": 1, "sticks": 1})
            sim.act("experiment")
            approved = next(iter(sim.pending))
            (root / "control").write_text(f"approve:{approved}")
            sim._handle_control()
            resumed = self.make_sim(root)
            self.assertIn(approved, resumed.recipes)

    def test_old_state_without_recipe_fields_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = json.loads((root / "state.json").read_text())
            state.pop("recipes", None)
            state.pop("pending", None)
            state.pop("materials", None)
            state.pop("dismissed", None)
            for key in ("forest.sticks", "beach.stones", "beach.shells"):
                state["resources"].pop(key, None)
                state["config"]["resources"].pop(key, None)
            for item in ("sticks", "stones", "shells", "meal", "bundle"):
                state["villager"]["inventory"].pop(item, None)
            state["villager"].pop("raw_streak", None)
            state["villager"].pop("sickness", None)
            (root / "state.json").write_text(json.dumps(state))
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.raw_streak, 0)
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
            state = json.loads((root / "state.json").read_text())
            self.assertEqual(state["villager"]["achievement"], "first")
            self.assertIn("first", state["villager"]["achievements"])
            resumed = self.make_sim(root)
            self.assertEqual(resumed.villager.achievement, "first")
            self.assertIn("first", resumed.villager.achievements)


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
            events = [json.loads(line) for line in (root / "events.jsonl").read_text().splitlines()]
            self.assertTrue(any(e.get("event") == "achievement" and e.get("achievement") == "Axe in hand"
                                for e in events))

    def test_inventor_unlocks_on_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.villager.zone = "village"
            sim.villager.inventory.update({"food": 1, "sticks": 1})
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
            self.assertEqual(sim._material_candidates("forest"), [])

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

    def test_build_tent_consumes_materials(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            sim.act("build_shelter")
            self.assertEqual(sim.villager.shelter, "tent")
            self.assertEqual(sim.villager.inventory["sticks"], 0)
            self.assertEqual(sim.villager.inventory["stones"], 0)

    def test_build_event_names_the_tier(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.zone = "village"
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            record = sim.act("build_shelter")
            self.assertEqual(record["action"], "build_shelter:tent")
            self.assertIn("built a tent", record["detail"])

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
            sim.villager.inventory.update({"wood": 10, "sticks": 4})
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
            sim.villager.axe = True
            sim.villager.boat = True
            sim.villager.shelter = "cabin"
            sim.villager.skills["building"] = 40  # building level 2
            sim.villager.zone = "beach"
            sim.villager.inventory["wood"] = 16
            brain = HeuristicBrain()
            self.assertEqual(brain.decide(sim), "go:waterline")  # clay lives at the waterline
            sim.villager.place = "waterline"
            self.assertEqual(brain.decide(sim), "explore")  # clay not approved yet
            sim.materials["beach"].append(["beach.clay", "clay"])  # dashboard approve writes this
            self.assertEqual(brain.decide(sim), "collect")
            sim.villager.inventory["clay"] = 4
            sim.villager.zone = "village"
            self.assertEqual(brain.decide(sim), "build_shelter")

    def test_rejected_clay_falls_back_to_normal_work(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.axe = True
            sim.villager.boat = True
            sim.villager.shelter = "cabin"
            sim.villager.skills["building"] = 40
            sim.villager.zone = "beach"
            sim.dismissed.append("material_beach_clay")
            self.assertEqual(HeuristicBrain().decide(sim), "go:forest")

    def test_brain_routes_missing_wood_to_chop(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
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
            sim.villager.zone = "village"
            sim.villager.inventory.update({"sticks": 8, "stones": 2})
            self.assertEqual(HeuristicBrain().decide(sim), "build_shelter")

    def test_state_without_shelter_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sim = self.make_sim(root)
            sim.act("rest")
            sim._snapshot()
            state = json.loads((root / "state.json").read_text())
            state["villager"].pop("shelter", None)
            (root / "state.json").write_text(json.dumps(state))
            resumed = self.make_sim(root)
            self.assertIsNone(resumed.villager.shelter)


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
            state = json.loads((root / "state.json").read_text())
            for key in ("village.well", "forest.stream", "coast.sea", "village.rainwater"):
                state["resources"].pop(key, None)
                state["config"]["resources"].pop(key, None)
            for item in ("water", "clean_water", "salt_water"):
                state["villager"]["inventory"].pop(item, None)
            state["config"].pop("water", None)
            (root / "state.json").write_text(json.dumps(state))
            resumed = self.make_sim(root)
            self.assertIn("village.well", resumed.resources)
            self.assertEqual(resumed.villager.inventory["water"], 0)
            self.assertIn("water", resumed.cfg)


if __name__ == "__main__":
    unittest.main()
