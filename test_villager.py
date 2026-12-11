import json
import os
import tempfile
import unittest
from pathlib import Path

from villager import Simulation, level_for, load_config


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

    def test_drink_restores_thirst(self):
        with tempfile.TemporaryDirectory() as folder:
            sim = self.make_sim(Path(folder))
            sim.villager.thirst = 10
            sim.act("drink")
            self.assertGreater(sim.villager.thirst, 95)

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


if __name__ == "__main__":
    unittest.main()
