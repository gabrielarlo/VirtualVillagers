import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app
from app import calendar, day_of_month, fts_query, parse_notes, slim_state, valid_command


class CalendarTest(unittest.TestCase):
    def test_day_one_is_january_year_one(self):
        self.assertEqual(calendar(1), ("January", 1))

    def test_months_cycle_january_to_december(self):
        months = [calendar(day * 30 + 1)[0] for day in range(12)]
        self.assertEqual(months, ["January", "February", "March", "April", "May", "June",
                                  "July", "August", "September", "October", "November", "December"])

    def test_year_increments_after_360_days(self):
        self.assertEqual(calendar(360), ("December", 1))
        self.assertEqual(calendar(361), ("January", 2))

    def test_handles_missing_day(self):
        self.assertEqual(calendar(None), ("January", 1))

    def test_day_of_month_restarts_each_month(self):
        self.assertEqual(day_of_month(1), 1)
        self.assertEqual(day_of_month(30), 30)
        self.assertEqual(day_of_month(114), 24)
        self.assertEqual(day_of_month(361), 1)
        self.assertEqual(day_of_month(None), 1)


class QueryTest(unittest.TestCase):
    def test_quotes_terms(self):
        self.assertEqual(fts_query("fish boat"), '"fish" AND "boat"')

    def test_escapes_quotes(self):
        self.assertEqual(fts_query('say "hi"'), '"say" AND """hi"""')

    def test_empty(self):
        self.assertEqual(fts_query("   "), "")


class SlimStateTest(unittest.TestCase):
    def test_includes_is_night(self):
        s = slim_state({"day": 1, "clock": "22:00", "config": {"day_start_hour": 6, "day_end_hour": 18}})
        self.assertTrue(s["is_night"])
        s2 = slim_state({"day": 1, "clock": "10:00", "config": {"day_start_hour": 6, "day_end_hour": 18}})
        self.assertFalse(s2["is_night"])

    def test_passes_villager_traits(self):
        s = slim_state({"villager": {"name": "Ada", "traits": ["explorer", "hospitable"]}})
        self.assertEqual(s["villager"]["traits"], ["explorer", "hospitable"])

    def test_passes_carry_and_storage_hints(self):
        s = slim_state({"villager": {"name": "Ada", "carried_weight": 4.5, "carry_capacity": 60,
                                     "stored_weight": 2, "storage_capacity": 40,
                                     "storage": {"wild_food": 2}}})
        self.assertEqual(s["villager"]["carried_weight"], 4.5)
        self.assertEqual(s["villager"]["storage_capacity"], 40)
        self.assertEqual(s["villager"]["storage"], {"wild_food": 2})

    def test_passes_brain_fields(self):
        s = slim_state({
            "day": 1,
            "brain_models": {"decision": "laya", "generative": None},
            "brain_status": {"available": True, "reason": "ok"},
            "config": {"brain": {"decision_models": ["laya"], "generative_models": ["granite4:micro"]}},
        })
        self.assertEqual(s["brain_models"], {"decision": "laya", "generative": None})
        self.assertEqual(s["brain_status"], {"available": True, "reason": "ok"})
        self.assertEqual(s["model_options"], {"decision": ["laya"], "generative": ["granite4:micro"]})
        empty = slim_state({"day": 1})
        self.assertEqual(empty["model_options"], {"decision": [], "generative": []})

    def test_passes_shelter_project_and_known_shelters(self):
        project = {"variant": "tent", "phase": "build", "progress_min": 60, "total_min": 240}
        s = slim_state({"day": 1, "shelter_project": project, "known_shelters": ["tent"]})
        self.assertEqual(s["shelter_project"], project)
        self.assertEqual(s["known_shelters"], ["tent"])
        empty = slim_state({"day": 1})
        self.assertIsNone(empty["shelter_project"])
        self.assertEqual(empty["known_shelters"], [])

    def test_passes_dna(self):
        s = slim_state({"villager": {"name": "Ada", "dna": {"risk": 0.6}},
                        "dna_directives": ["find a way to survive"]})
        self.assertEqual(s["villager"]["dna"], {"risk": 0.6})
        self.assertEqual(s["dna_directives"], ["find a way to survive"])
        self.assertEqual(slim_state({"day": 1})["dna_directives"], [])

    def test_includes_villagers_and_spawn_flag(self):
        s = slim_state({"villager": {"name": "Ada"}, "spawn_monthly": True})
        self.assertEqual(s["villager"]["name"], "Ada")
        self.assertEqual([v["name"] for v in s["villagers"]], ["Ada"])
        self.assertEqual(s["villager"]["color"], s["villagers"][0]["color"])
        self.assertRegex(s["villager"]["color"], r"^#[0-9a-f]{6}$")
        self.assertTrue(s["spawn_monthly"])
        s2 = slim_state({"villagers": [{"name": "A"}, {"name": "B"}]})
        self.assertEqual(len(s2["villagers"]), 2)
        self.assertFalse(s2["spawn_monthly"])
        self.assertFalse(s2["auto_approve"])
        self.assertTrue(slim_state({"day": 1, "auto_approve": True})["auto_approve"])
        self.assertEqual(slim_state({"day": 1, "speed": 2})["speed"], 2)
        self.assertEqual(slim_state({"day": 1})["speed"], 1)
        self.assertEqual(slim_state({"day": 1, "speed": 9})["speed"], 3)

    def test_includes_recipes_and_pending(self):
        s = slim_state({"recipes": {"axe": {}}, "pending": {"recipe_food_sticks": {}}})
        self.assertEqual(s["recipes"], {"axe": {}})
        self.assertEqual(s["pending"], {"recipe_food_sticks": {}})

    def test_includes_gatherings(self):
        payload = {"available": [{"id": "council", "name": "village council"}],
                   "planned": "council", "planned_name": "village council", "cooldowns": {}}
        self.assertEqual(slim_state({"gatherings": payload})["gatherings"], payload)
        self.assertEqual(slim_state({"day": 1})["gatherings"], {})

    def test_includes_materials(self):
        s = slim_state({"materials": {"forest": [["forest.wood", "wood"]]}})
        self.assertEqual(s["materials"], {"forest": [["forest.wood", "wood"]]})

    def test_includes_tool_durability(self):
        s = slim_state({"tool_durability": {"axe": 20, "boat": 30}})
        self.assertEqual(s["tool_durability"], {"axe": 20, "boat": 30})
        self.assertEqual(slim_state({"day": 1})["tool_durability"], {})

    def test_includes_durability_max(self):
        s = slim_state({"durability_max": {"axe": 20, "shelter": 30}})
        self.assertEqual(s["durability_max"], {"axe": 20, "shelter": 30})
        self.assertEqual(slim_state({"day": 1})["durability_max"], {})

    def test_passes_villager_freshness(self):
        s = slim_state({"villager": {"name": "Ada", "freshness": {"wild_food": 50.0}}})
        self.assertEqual(s["villager"]["freshness"], {"wild_food": 50.0})

    def test_missing_recipes_default_to_empty(self):
        s = slim_state({"day": 1, "clock": "10:00"})
        self.assertEqual(s["recipes"], {})
        self.assertEqual(s["pending"], {})

    def test_includes_temperature_and_weather(self):
        s = slim_state({"day": 1, "clock": "10:00", "temperature": 27.5, "weather": "rain"})
        self.assertEqual(s["temperature"], 27.5)
        self.assertEqual(s["weather"], "rain")

    def test_temperature_and_weather_from_newest_carrying_event(self):
        events = [
            {"day": 1, "clock": "10:05", "event": "arrival"},
            {"day": 1, "clock": "10:00", "temperature": 26.0, "weather": "fog"},
            {"day": 1, "clock": "09:00", "temperature": 25.0, "weather": "rain"},
        ]
        s = slim_state({"day": 1, "clock": "09:00", "temperature": 24.0, "weather": "clear"}, events)
        self.assertEqual(s["temperature"], 26.0)
        self.assertEqual(s["weather"], "fog")
        self.assertEqual(s["materials"], {})

    def test_conditions_from_newest_carrying_event(self):
        events = [
            {"day": 1, "clock": "10:05", "event": "arrival"},
            {"day": 1, "clock": "10:00", "conditions": ["wet", "cold"]},
            {"day": 1, "clock": "09:00", "conditions": ["dry"]},
        ]
        s = slim_state({"day": 1, "clock": "09:00", "conditions": ["dry"]}, events)
        self.assertEqual(s["conditions"], ["wet", "cold"])

    def test_conditions_default_to_empty(self):
        s = slim_state({"day": 1, "clock": "10:00"})
        self.assertEqual(s["conditions"], [])

    def test_clock_follows_newest_event(self):
        state = {"day": 9, "clock": "04:15", "config": {"day_start_hour": 6, "day_end_hour": 18}}
        events = [{"day": 9, "clock": "05:15", "event": "action"}]
        s = slim_state(state, events)
        self.assertEqual(s["clock"], "05:15")
        self.assertEqual(s["day"], 9)

    def test_is_night_uses_newest_event_clock(self):
        state = {"day": 9, "clock": "17:00", "config": {"day_start_hour": 6, "day_end_hour": 18}}
        s = slim_state(state, [{"day": 9, "clock": "19:00", "event": "action"}])
        self.assertTrue(s["is_night"])

    def test_includes_position_and_places(self):
        places = {"square": [0.0, 0.0], "sea": [1.0, -8.0]}
        s = slim_state({"position": {"x": 1.0, "y": -8.0}, "places": places})
        self.assertEqual(s["position"], {"x": 1.0, "y": -8.0})
        self.assertEqual(s["places"], places)

    def test_position_defaults_when_missing(self):
        s = slim_state({"day": 1, "clock": "10:00"})
        self.assertIsNone(s["position"])
        self.assertEqual(s["places"], {})

    def test_includes_visited_places(self):
        self.assertEqual(slim_state({"visited_places": ["cave"]})["visited_places"], ["cave"])
        self.assertEqual(slim_state({"day": 1})["visited_places"], [])

    def test_clock_keeps_state_after_reset(self):
        state = {"day": 1, "clock": "06:00", "config": {"day_start_hour": 6, "day_end_hour": 18}}
        events = [{"day": 9, "clock": "05:15", "event": "command", "command": "reset"}]
        s = slim_state(state, events)
        self.assertEqual(s["clock"], "06:00")
        self.assertEqual(s["day"], 1)


class LitFiresTest(unittest.TestCase):
    def test_burning_fire_is_at_its_place_and_fades(self):
        state = {"day": 1, "clock": "06:00", "config": {"fire": {"minutes": 240}},
                 "villagers": [{"name": "Ada", "place": "clearing", "fire_zone": "forest",
                                "fire_place": "cave", "fire_until": 420}]}
        fires = app._lit_fires(state)
        self.assertEqual(len(fires), 1)
        fire = fires[0]
        self.assertEqual((fire["x"], fire["y"]), app.map_config.PLACE_CELLS["cave"])
        self.assertEqual(fire["remaining"], 60)
        self.assertAlmostEqual(fire["fraction"], 0.25)

    def test_expired_fire_is_gone(self):
        state = {"day": 1, "clock": "06:00",
                 "villagers": [{"fire_zone": "forest", "fire_place": "cave", "fire_until": 360}]}
        self.assertEqual(app._lit_fires(state), [])

    def test_fire_without_a_place_uses_the_villager_place(self):
        state = {"day": 1, "clock": "06:00",
                 "villagers": [{"place": "trail", "fire_zone": "forest",
                                "fire_place": "", "fire_until": 400}]}
        fire = app._lit_fires(state)[0]
        self.assertEqual((fire["x"], fire["y"]), app.map_config.PLACE_CELLS["trail"])

    def test_no_state_means_no_fires(self):
        self.assertEqual(app._lit_fires(None), [])


class NotesTest(unittest.TestCase):
    def test_parses_place_and_time(self):
        notes = parse_notes(["[day 3 12:40 · boat] caught a fish"])
        self.assertEqual(notes, [{"day": 3, "clock": "12:40", "place": "boat", "text": "caught a fish"}])

    def test_legacy_line_is_a_village_note(self):
        notes = parse_notes(["foraging: wild plants regrow fast"])
        self.assertEqual(notes[0]["place"], "village")
        self.assertIsNone(notes[0]["day"])
        self.assertEqual(notes[0]["text"], "foraging: wild plants regrow fast")

    def test_skips_blank_lines(self):
        self.assertEqual(parse_notes(["", "   "]), [])


class CommandTest(unittest.TestCase):
    def test_plain_commands(self):
        for command in ("pause", "resume", "reset", "stop"):
            self.assertTrue(valid_command(command))

    def test_recipe_commands(self):
        self.assertTrue(valid_command("approve:recipe_food_sticks"))
        self.assertTrue(valid_command("reject:axe"))

    def test_spawn_monthly_commands(self):
        self.assertTrue(valid_command("spawn_monthly:on"))
        self.assertTrue(valid_command("spawn_monthly:off"))
        self.assertFalse(valid_command("spawn_monthly"))

    def test_speed_commands(self):
        for speed in (1, 2, 3):
            self.assertTrue(valid_command(f"speed:{speed}"))
        self.assertFalse(valid_command("speed:4"))
        self.assertFalse(valid_command("speed"))

    def test_remove_villager_command(self):
        self.assertTrue(valid_command("remove_villager:Ada"))
        self.assertFalse(valid_command("remove_villager:"))
        self.assertFalse(valid_command("remove_villager:  "))

    def test_commands_are_one_line(self):
        # The control queue is line-based: a newline would queue a second command.
        self.assertFalse(valid_command("remove_villager:Ada\nreset"))
        self.assertFalse(valid_command("pause\r"))

    def test_auto_approve_commands(self):
        self.assertTrue(valid_command("auto_approve:on"))
        self.assertTrue(valid_command("auto_approve:off"))
        self.assertFalse(valid_command("auto_approve"))

    def test_model_commands(self):
        self.assertTrue(valid_command("model:decision:laya"))
        self.assertTrue(valid_command("model:generative:granite4:micro"))
        self.assertFalse(valid_command("model:decision:"))
        self.assertFalse(valid_command("model:other:x"))

    def test_gathering_commands(self):
        self.assertTrue(valid_command("gathering:council"))
        self.assertFalse(valid_command("gathering:"))

    def test_move_cell_commands(self):
        self.assertTrue(valid_command("move_cell:shelter:1:2:3:4"))
        self.assertTrue(valid_command("move_cell:farm:-1:-2:3:4"))
        self.assertFalse(valid_command("move_cell:well:1:2:3:4"))
        self.assertFalse(valid_command("move_cell:shelter:1:2:3"))
        self.assertFalse(valid_command("move_cell:"))

    def test_rejects_unknown(self):
        self.assertFalse(valid_command("explode"))
        self.assertFalse(valid_command("approve:"))
        self.assertFalse(valid_command("reject"))


class StreamDataTest(unittest.TestCase):
    def setUp(self):
        import sqlite3
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.state_db = self.root / "state.db"
        self.conn = sqlite3.connect(self.state_db)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        self.conn.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, day INTEGER, "
            "clock TEXT, event TEXT, command TEXT, payload TEXT)")
        self.conn.commit()
        (self.root / "settings.json").write_text("{}")
        self.patch = mock.patch.multiple(
            app, RUNTIME=self.root, STATE_DB=self.state_db,
            DB=self.root / "memory.db", SETTINGS=self.root / "settings.json",
            STATE=self.root / "state.json", NOTES=self.root / "notes.txt")
        self.patch.start()

    def tearDown(self):
        self.conn.close()
        self.patch.stop()
        self.folder.cleanup()

    def insert_events(self, events):
        for e in events:
            self.conn.execute(
                "INSERT INTO events(day, clock, event, command, payload) VALUES (?, ?, ?, ?, ?)",
                (e.get("day"), e.get("clock"), e.get("event"), e.get("command"), json.dumps(e)))
        self.conn.commit()

    def test_tail_events_keeps_only_the_newest_day(self):
        self.insert_events([{"day": 1, "action": "a"}, {"day": 1, "action": "b"},
                            {"day": 2, "action": "c"}, {"day": 2, "action": "d"}])
        self.assertEqual([e["action"] for e in app.tail_events(day=2)], ["d", "c"])
        self.assertEqual(len(app.tail_events(limit=1, day=2)), 1)

    def test_tail_events_trims_on_a_day_change_not_only_on_lower_days(self):
        self.insert_events([{"day": 9, "action": "old"}, {"day": 1, "action": "new"}])
        self.assertEqual([e["action"] for e in app.tail_events(day=1)], ["new"])

    def test_tail_events_collapses_consecutive_replay_duplicates(self):
        dup = {"day": 1, "clock": "00:12", "name": "Rosa", "action": "sleep",
               "detail": "slept 60 min"}
        self.insert_events([dict(dup), dict(dup), dict(dup),
                            {"day": 1, "clock": "01:24", "name": "Bram", "action": "sleep"}])
        rows = app.tail_events(day=1)
        self.assertEqual([(e["clock"], e["name"]) for e in rows],
                         [("01:24", "Bram"), ("00:12", "Rosa")])

    def test_newest_event_day(self):
        self.insert_events([{"day": 4}])
        self.assertEqual(app.newest_event_day(), 4)

    def test_world_etag_is_stable_and_tracks_changes(self):
        first = app.world_etag()
        self.assertEqual(first, app.world_etag())
        self.insert_events([{"day": 1}])
        self.assertNotEqual(first, app.world_etag())


class MapStoreTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(app, "MAP_DB", Path(self.folder.name) / "map.db")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.folder.cleanup()

    def save(self, conn, payload):
        return app._save_map(conn, payload)

    def paint(self, conn, coords, terrain="sea"):
        self.save(conn, {"terrain": [{"x": x, "y": y, "terrain": terrain} for x, y in coords]})

    def test_seed_creates_9999_land_cells_excluding_totem(self):
        conn = app._map_conn()
        try:
            rows = conn.execute("SELECT terrain, COUNT(*) FROM map_cells GROUP BY terrain").fetchall()
            totem = conn.execute("SELECT COUNT(*) FROM map_cells WHERE x=0 AND y=0").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(rows, [("land", 9999)])
        self.assertEqual(totem, 0)

    def test_migration_idempotent_and_legacy_remap(self):
        import sqlite3
        path = Path(self.folder.name) / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE map_cells (x INTEGER, y INTEGER, terrain TEXT, PRIMARY KEY(x, y)) WITHOUT ROWID")
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TABLE zone_cells (x INTEGER, y INTEGER, zone TEXT, PRIMARY KEY(x, y)) WITHOUT ROWID")
        conn.execute("CREATE TABLE zone_exclusions (x INTEGER, y INTEGER, zone TEXT, PRIMARY KEY(x, y, zone)) WITHOUT ROWID")
        conn.executemany("INSERT INTO zone_cells VALUES (?, ?, ?)",
                         [(2, 2, "forest"), (3, 3, "beach"), (4, 4, "village"), (5, 5, "coast")])
        conn.execute("INSERT INTO zone_exclusions VALUES (2, 2, 'forest')")
        conn.commit()
        conn.close()
        conn = app._map_conn()
        try:
            rows = conn.execute(
                "SELECT x, y, template FROM drawn_zones WHERE template != 'village' ORDER BY x").fetchall()
            self.assertEqual(rows, [(2, 2, "forest"), (3, 3, "beach")])
            # Village seeding (map_v5) fills the rest of the rect around them.
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM drawn_zones WHERE template='village'").fetchone()[0], 397)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM map_resources").fetchone()[0], 0)
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("zone_cells", tables)
            self.assertNotIn("zone_exclusions", tables)
            self.assertIn("map_objects", tables)
        finally:
            conn.close()
        conn = app._map_conn()  # second open: migration does not re-run
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM drawn_zones").fetchone()[0], 399)
        finally:
            conn.close()

    def test_village_migration_seeds_rect_once_and_never_reseeds(self):
        conn = app._map_conn()
        try:
            rows = conn.execute(
                "SELECT x, y FROM drawn_zones WHERE template='village'").fetchall()
            self.assertEqual(len(rows), 399)  # 20x20 rect minus the totem
            self.assertNotIn((0, 0), rows)
            self.assertTrue(all(-10 <= x <= 9 and -10 <= y <= 9 for x, y in rows))
            # Painting village elsewhere saves membership and generates nothing.
            result = self.save(conn, {"zones": [{"x": 30, "y": 30, "template": "village",
                                                  "erase": False}]})
            self.assertEqual(result["saved"]["zones"], 1)
            self.assertEqual(app._stored_terrain(conn, 30, 30), "land")
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM map_resources WHERE x=30 AND y=30").fetchone()[0], 0)
            conn.execute("DELETE FROM drawn_zones WHERE template='village'")
            conn.commit()
        finally:
            conn.close()
        conn = app._map_conn()  # flag prevents re-seeding after erase-all
        try:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM drawn_zones WHERE template='village'").fetchone()[0], 0)
        finally:
            conn.close()

    def test_forest_zone_generates_subset_of_trees(self):
        conn = app._map_conn()
        try:
            cells = [(x, y) for x in range(5, 15) for y in range(5, 15)]
            # A pre-existing tree inside the zone area is skipped entirely:
            # terrain stays tree and no resource is seeded onto it, even
            # though (5, 5) would generate under the forest roll.
            self.save(conn, {"terrain": [{"x": 5, "y": 5, "terrain": "tree"}]})
            result = self.save(conn, {"zones": [{"x": x, "y": y, "template": "forest", "erase": False}
                                                 for x, y in cells]})
            self.assertEqual(result["saved"]["zones"], 99)
            density = app.map_config.ZONE_TEMPLATES["forest"]["density"]
            expected_trees = {(x, y) for x, y in cells if (x, y) != (5, 5)
                              and app.map_config._zone_roll("forest", x, y) < density}
            self.assertTrue(0 < len(expected_trees) < 100)
            actual_trees = {(r[0], r[1]) for r in conn.execute(
                "SELECT x, y FROM map_cells WHERE terrain='tree' AND x BETWEEN 5 AND 14 AND y BETWEEN 5 AND 14")}
            self.assertEqual(actual_trees, expected_trees | {(5, 5)})
            expected_food = {(x, y) for x, y in expected_trees
                             if app.map_config._zone_roll("forest", x, y, "resource") < 0.6}
            actual_food = {(r[0], r[1]) for r in conn.execute(
                "SELECT x, y FROM map_resources WHERE kind='wild_food' AND x BETWEEN 5 AND 14 AND y BETWEEN 5 AND 14")}
            self.assertEqual(actual_food, expected_food)
            drawn = {(r[0], r[1]) for r in conn.execute(
                "SELECT x, y FROM drawn_zones WHERE template='forest'")}
            self.assertEqual(drawn, set(cells) - {(5, 5)})
        finally:
            conn.close()

    def test_trail_zone_generates_dirt_and_food(self):
        conn = app._map_conn()
        try:
            cells = [(x, y) for x in range(5, 15) for y in range(5, 15)]
            result = self.save(conn, {"zones": [{"x": x, "y": y, "template": "trail", "erase": False}
                                                 for x, y in cells]})
            self.assertEqual(result["saved"]["zones"], 100)
            density = app.map_config.ZONE_TEMPLATES["trail"]["density"]
            expected = {(x, y) for x, y in cells
                        if app.map_config._zone_roll("trail", x, y) < density}
            self.assertTrue(0 < len(expected) < 100)
            actual_dirt = {(r[0], r[1]) for r in conn.execute(
                "SELECT x, y FROM map_cells WHERE terrain='dirt' AND x BETWEEN 5 AND 14 AND y BETWEEN 5 AND 14")}
            self.assertEqual(actual_dirt, expected)
            # resource_density 1.0: every generated cell gets wild_food.
            actual_food = {(r[0], r[1]) for r in conn.execute(
                "SELECT x, y FROM map_resources WHERE kind='wild_food' AND x BETWEEN 5 AND 14 AND y BETWEEN 5 AND 14")}
            self.assertEqual(actual_food, expected)
            # Dirt is land-family: a zone can be painted over a generated dirt cell.
            x, y = next(iter(expected))
            switched = self.save(conn, {"zones": [{"x": x, "y": y, "template": "clearing", "erase": False}]})
            self.assertEqual(switched["saved"]["zones"], 1)
        finally:
            conn.close()

    def test_water_zone_generates_by_water_type(self):
        conn = app._map_conn()
        try:
            for water_type, x0 in (("fresh", 5), ("river", 20), ("sea", 30)):
                cells = [(x, y) for x in range(x0, x0 + 10) for y in range(5, 15)]
                result = self.save(conn, {"zones": [
                    {"x": x, "y": y, "template": "water", "erase": False, "water_type": water_type}
                    for x, y in cells]})
                self.assertEqual(result["saved"]["zones"], 100)
                info = app.map_config.WATER_TYPES[water_type]
                expected = {(x, y) for x, y in cells
                            if app.map_config._zone_roll("water", x, y) < info["density"]}
                self.assertTrue(expected)
                actual = {(r[0], r[1]) for r in conn.execute(
                    "SELECT x, y FROM map_cells WHERE terrain=? AND x BETWEEN ? AND ? AND y BETWEEN 5 AND 14",
                    (info["terrain"], x0, x0 + 9))}
                self.assertEqual(actual, expected)
                if water_type != "fresh":
                    # River and sea fill the whole drawn zone: no land gaps.
                    self.assertEqual(actual, set(cells))
                    self.assertEqual(conn.execute(
                        "SELECT COUNT(*) FROM map_cells WHERE terrain='land' AND x BETWEEN ? AND ? "
                        "AND y BETWEEN 5 AND 14", (x0, x0 + 9)).fetchone()[0], 0)
                for kind in info["resources"]:
                    rows = {(r[0], r[1]) for r in conn.execute(
                        "SELECT x, y FROM map_resources WHERE kind=? AND x BETWEEN ? AND ? AND y BETWEEN 5 AND 14",
                        (kind, x0, x0 + 9))}
                    self.assertEqual(rows, expected)
        finally:
            conn.close()

    def test_water_zone_defaults_to_fresh_and_rejects_unknown_type(self):
        conn = app._map_conn()
        try:
            cells = [(x, y) for x in range(5, 15) for y in range(5, 15)]
            self.save(conn, {"zones": [{"x": x, "y": y, "template": "water", "erase": False}
                                       for x, y in cells]})
            density = app.map_config.ZONE_TEMPLATES["water"]["density"]
            x, y = next((x, y) for x, y in cells if app.map_config._zone_roll("water", x, y) < density)
            self.assertEqual(app._stored_terrain(conn, x, y), "fresh_water")
            with self.assertRaises(ValueError):
                self.save(conn, {"zones": [{"x": 6, "y": 5, "template": "water", "erase": False,
                                           "water_type": "lava"}]})
        finally:
            conn.close()

    def test_mining_mineral_hidden_from_viewport(self):
        conn = app._map_conn()
        try:
            cells = [(x, y) for x in range(5, 15) for y in range(5, 15)]
            self.save(conn, {"zones": [{"x": x, "y": y, "template": "mining", "erase": False}
                                        for x, y in cells]})
            density = app.map_config.ZONE_TEMPLATES["mining"]["density"]
            expected = {(x, y) for x, y in cells
                        if app.map_config._zone_roll("mining", x, y) < density}
            self.assertTrue(expected)  # some hidden mineral rows exist in the db
            actual = {(r[0], r[1]) for r in conn.execute(
                "SELECT x, y FROM map_resources WHERE kind='mineral'")}
            self.assertEqual(actual, expected)
            self.assertTrue(all(r[0] == 1 for r in conn.execute(
                "SELECT hidden FROM map_resources WHERE kind='mineral'")))
            # Mining never changes terrain, and mineral is never returned.
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM map_cells WHERE terrain != 'land'").fetchone()[0], 0)
            self.assertEqual(app._viewport_resources(conn, (5, 5, 14, 14)), [])
        finally:
            conn.close()

    def test_template_switch_after_land_paint_clears_old_resources(self):
        conn = app._map_conn()
        try:
            cells = [(x, y) for x in range(20, 30) for y in range(20, 30)]
            self.save(conn, {"zones": [{"x": x, "y": y, "template": "forest", "erase": False}
                                        for x, y in cells]})
            seeded = conn.execute(
                "SELECT x, y FROM map_resources WHERE kind='wild_food' "
                "AND x BETWEEN 20 AND 29 AND y BETWEEN 20 AND 29 ORDER BY x, y").fetchone()
            self.assertIsNotNone(seeded)
            x, y = seeded
            # Tree terrain is not land-family: a bare mining repaint is skipped;
            # switching needs land terrain in the same save.
            blocked = self.save(conn, {"zones": [{"x": x, "y": y, "template": "mining", "erase": False}]})
            self.assertEqual(blocked["saved"]["zones"], 0)
            self.save(conn, {"terrain": [{"x": x, "y": y, "terrain": "land"}],
                             "zones": [{"x": x, "y": y, "template": "mining", "erase": False}]})
            self.assertEqual(conn.execute(
                "SELECT template FROM drawn_zones WHERE x=? AND y=?", (x, y)).fetchone()[0], "mining")
            kinds = {r[0] for r in conn.execute(
                "SELECT kind FROM map_resources WHERE x=? AND y=?", (x, y))}
            self.assertNotIn("wild_food", kinds)  # painting land cleared the old resource
            if app.map_config._zone_roll("mining", x, y) < app.map_config.ZONE_TEMPLATES["mining"]["density"]:
                self.assertIn("mineral", kinds)
            self.assertEqual(app._stored_terrain(conn, x, y), "land")  # mining terrain is None
        finally:
            conn.close()

    def test_erase_zone_removes_membership_only(self):
        conn = app._map_conn()
        try:
            # (5, 5) generates a tree with wild_food under the forest rolls.
            self.save(conn, {"zones": [{"x": 5, "y": 5, "template": "forest", "erase": False}]})
            self.assertEqual(app._stored_terrain(conn, 5, 5), "tree")
            result = self.save(conn, {"zones": [{"x": 5, "y": 5, "template": "forest", "erase": True}]})
            self.assertEqual(result["zone_cells"], [])
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM drawn_zones WHERE x=5 AND y=5").fetchone())
            # Trees and resources persist; remove them by painting terrain over.
            self.assertEqual(app._stored_terrain(conn, 5, 5), "tree")
            self.assertEqual(app._viewport_resources(conn, (5, 5, 5, 5)),
                             [{"x": 5, "y": 5, "kind": "wild_food"}])
        finally:
            conn.close()

    def test_thinning_migration_reverts_fully_seeded_forest_subset(self):
        import sqlite3
        path = Path(self.folder.name) / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE map_cells (x INTEGER, y INTEGER, terrain TEXT, PRIMARY KEY(x, y)) WITHOUT ROWID")
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TABLE drawn_zones (x INTEGER, y INTEGER, template TEXT, PRIMARY KEY(x, y)) WITHOUT ROWID")
        conn.execute("CREATE TABLE map_resources (x INTEGER, y INTEGER, kind TEXT, hidden INTEGER, PRIMARY KEY(x, y, kind)) WITHOUT ROWID")
        seeded = [(x, 10) for x in range(10, 20)]  # old code: fully tree + wild_food
        conn.executemany("INSERT INTO map_cells VALUES (?, ?, 'tree')", seeded)
        conn.executemany("INSERT INTO drawn_zones VALUES (?, ?, 'forest')", seeded)
        conn.executemany("INSERT INTO map_resources VALUES (?, ?, 'wild_food', 0)", seeded)
        # Manually painted tree: no wild_food row, must be untouched.
        conn.execute("INSERT INTO map_cells VALUES (30, 10, 'tree')")
        conn.execute("INSERT INTO drawn_zones VALUES (30, 10, 'forest')")
        conn.commit()
        conn.close()
        density = app.map_config.ZONE_TEMPLATES["forest"]["density"]
        kept = {(x, y) for x, y in seeded if app.map_config._zone_roll("forest", x, y) < density}
        thinned = set(seeded) - kept
        self.assertTrue(kept and thinned)
        for _ in range(2):  # second open: idempotent, flag prevents re-run
            conn = app._map_conn()
            try:
                for x, y in kept:
                    self.assertEqual(app._stored_terrain(conn, x, y), "tree", (x, y))
                    self.assertIsNotNone(conn.execute(
                        "SELECT 1 FROM map_resources WHERE x=? AND y=? AND kind='wild_food'",
                        (x, y)).fetchone())
                for x, y in thinned:
                    self.assertEqual(app._stored_terrain(conn, x, y), "land", (x, y))
                    self.assertIsNone(conn.execute(
                        "SELECT 1 FROM map_resources WHERE x=? AND y=? AND kind='wild_food'",
                        (x, y)).fetchone())
                self.assertEqual(app._stored_terrain(conn, 30, 10), "tree")  # manual tree untouched
            finally:
                conn.close()

    def test_sea_zone_paint_skipped_silently(self):
        conn = app._map_conn()
        try:
            self.save(conn, {"terrain": [{"x": 9, "y": 9, "terrain": "sea"}]})
            result = self.save(conn, {"zones": [{"x": 9, "y": 9, "template": "forest", "erase": False},
                                                {"x": 500, "y": 500, "template": "forest", "erase": False}]})
            self.assertEqual(result["saved"]["zones"], 0)
            # No forest row: paint skipped. The seeded village row at (9,9)
            # persists (terrain paint never erases zone membership).
            self.assertEqual([c for c in app._viewport_zone_cells(conn, (9, 9, 9, 9))
                              if c["template"] == "forest"], [])
        finally:
            conn.close()

    def test_fresh_water_cannot_overflow_to_sea(self):
        conn = app._map_conn()
        try:
            # Unplotted (defaults to sea): skipped silently, not counted, no row.
            result = self.save(conn, {"terrain": [{"x": 500, "y": 500, "terrain": "fresh_water"},
                                                  {"x": 501, "y": 500, "terrain": "river"}]})
            self.assertEqual(result["saved"]["terrain"], 0)
            self.assertIsNone(app._stored_terrain(conn, 500, 500))
            self.assertIsNone(app._stored_terrain(conn, 501, 500))
            # Stored sea and tree cells block both water tools.
            self.save(conn, {"terrain": [{"x": 10, "y": 9, "terrain": "sea"},
                                         {"x": 11, "y": 9, "terrain": "tree"}]})
            result = self.save(conn, {"terrain": [{"x": 10, "y": 9, "terrain": "fresh_water"},
                                                  {"x": 11, "y": 9, "terrain": "river"}]})
            self.assertEqual(result["saved"]["terrain"], 0)
            self.assertEqual(app._stored_terrain(conn, 10, 9), "sea")
            self.assertEqual(app._stored_terrain(conn, 11, 9), "tree")
            # Land (seeded) allows fresh_water; river may continue on fresh_water.
            result = self.save(conn, {"terrain": [{"x": 12, "y": 9, "terrain": "fresh_water"}]})
            self.assertEqual(result["saved"]["terrain"], 1)
            result = self.save(conn, {"terrain": [{"x": 12, "y": 9, "terrain": "river"}]})
            self.assertEqual(result["saved"]["terrain"], 1)
            self.assertEqual(app._stored_terrain(conn, 12, 9), "river")
            # Same batch: a land entry earlier in the batch makes the water legal.
            result = self.save(conn, {"terrain": [{"x": 502, "y": 500, "terrain": "land"},
                                                  {"x": 502, "y": 500, "terrain": "fresh_water"}]})
            self.assertEqual(result["saved"]["terrain"], 2)
            self.assertEqual(app._stored_terrain(conn, 502, 500), "fresh_water")
        finally:
            conn.close()

    def test_tree_cannot_be_painted_on_sea(self):
        conn = app._map_conn()
        try:
            # Unplotted (defaults to sea): skipped silently, not counted, no row.
            result = self.save(conn, {"terrain": [{"x": 500, "y": 500, "terrain": "tree"}]})
            self.assertEqual(result["saved"]["terrain"], 0)
            self.assertIsNone(app._stored_terrain(conn, 500, 500))
            # Stored sea, river and fresh_water block trees.
            self.save(conn, {"terrain": [{"x": 10, "y": 8, "terrain": "sea"},
                                         {"x": 11, "y": 8, "terrain": "river"},
                                         {"x": 12, "y": 8, "terrain": "fresh_water"}]})
            result = self.save(conn, {"terrain": [{"x": 10, "y": 8, "terrain": "tree"},
                                                  {"x": 11, "y": 8, "terrain": "tree"},
                                                  {"x": 12, "y": 8, "terrain": "tree"}]})
            self.assertEqual(result["saved"]["terrain"], 0)
            self.assertEqual(app._stored_terrain(conn, 10, 8), "sea")
            self.assertEqual(app._stored_terrain(conn, 11, 8), "river")
            self.assertEqual(app._stored_terrain(conn, 12, 8), "fresh_water")
            # Land allows a tree, and an existing tree extends the forest.
            result = self.save(conn, {"terrain": [{"x": 13, "y": 8, "terrain": "tree"}]})
            self.assertEqual(result["saved"]["terrain"], 1)
            result = self.save(conn, {"terrain": [{"x": 13, "y": 8, "terrain": "tree"}]})
            self.assertEqual(result["saved"]["terrain"], 1)
        finally:
            conn.close()

    def test_farm_zone_migration_removes_drawn_farm_keeps_crops(self):
        import sqlite3
        path = Path(self.folder.name) / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE map_cells (x INTEGER, y INTEGER, terrain TEXT, PRIMARY KEY(x, y)) WITHOUT ROWID")
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TABLE drawn_zones (x INTEGER, y INTEGER, template TEXT, PRIMARY KEY(x, y)) WITHOUT ROWID")
        conn.execute("CREATE TABLE map_resources (x INTEGER, y INTEGER, kind TEXT, hidden INTEGER, PRIMARY KEY(x, y, kind)) WITHOUT ROWID")
        conn.executemany("INSERT INTO drawn_zones VALUES (?, ?, ?)",
                         [(2, 2, "farm"), (3, 3, "forest")])
        conn.execute("INSERT INTO map_resources VALUES (2, 2, 'crops', 0)")
        conn.commit()
        conn.close()
        conn = app._map_conn()
        try:
            self.assertEqual(conn.execute(
                "SELECT x, y, template FROM drawn_zones WHERE template != 'village' ORDER BY x").fetchall(),
                [(3, 3, "forest")])
            # Seeded crops resources stay: they mark farmable spots.
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM map_resources WHERE kind='crops'").fetchone()[0], 1)
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM meta WHERE key='map_v4_farm'").fetchone())
            # Idempotent: a farm row inserted after migration is left alone.
            conn.execute("INSERT INTO drawn_zones VALUES (40, 40, 'farm')")
            conn.commit()
        finally:
            conn.close()
        conn = app._map_conn()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM drawn_zones WHERE template='farm'").fetchone()[0], 1)
        finally:
            conn.close()
        # Farm is paintable again (template exists): a save upserts membership.
        conn = app._map_conn()
        try:
            self.save(conn, {"terrain": [{"x": 6, "y": 6, "terrain": "land"}]})
            result = self.save(conn, {"zones": [{"x": 6, "y": 6, "template": "farm", "erase": False}]})
            self.assertEqual(result["saved"]["zones"], 1)
            self.assertEqual(result["zone_cells"], [{"x": 6, "y": 6, "template": "farm"}])
        finally:
            conn.close()

    def test_land_paint_clears_resources(self):
        conn = app._map_conn()
        try:
            conn.execute("INSERT INTO map_resources(x, y, kind, hidden) VALUES (10, 10, 'wild_food', 0)")
            conn.execute("INSERT INTO map_resources(x, y, kind, hidden) VALUES (11, 10, 'wild_food', 0)")
            conn.commit()
            self.save(conn, {"terrain": [{"x": 10, "y": 10, "terrain": "land"},
                                         {"x": 11, "y": 10, "terrain": "sand"}]})
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM map_resources WHERE x=10 AND y=10").fetchone()[0], 0)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM map_resources WHERE x=11 AND y=10").fetchone()[0], 1)
        finally:
            conn.close()

    def test_only_land_overwrites_any_terrain(self):
        conn = app._map_conn()
        try:
            # Unplotted cell (outside the seed) defaults to sea: land may
            # overwrite it, sand/beach/dirt may not.
            for terrain in ("sand", "beach", "dirt"):
                result = self.save(conn, {"terrain": [{"x": 60, "y": 5, "terrain": terrain}]})
                self.assertEqual(result["saved"]["terrain"], 0, terrain)
            result = self.save(conn, {"terrain": [{"x": 60, "y": 5, "terrain": "land"}]})
            self.assertEqual(result["saved"]["terrain"], 1)
            self.assertEqual(app._stored_terrain(conn, 60, 5), "land")
            result = self.save(conn, {"terrain": [{"x": 60, "y": 5, "terrain": "sand"}]})
            self.assertEqual(result["saved"]["terrain"], 1)
            self.assertEqual(app._stored_terrain(conn, 60, 5), "sand")
        finally:
            conn.close()

    def test_extend_land_beyond_seed_and_zone_same_save(self):
        conn = app._map_conn()
        try:
            # (60,0) is outside the -50..49 seed: terrain land there extends
            # the world, and a forest zone in the same save seeds on it.
            # (71,0) stays unplotted sea: its zone paint is skipped silently.
            result = self.save(conn, {"terrain": [{"x": 60, "y": 0, "terrain": "land"},
                                                  {"x": -60, "y": 5, "terrain": "land"},
                                                  {"x": -60, "y": 5, "terrain": "sand"}],
                                     "zones": [{"x": 60, "y": 0, "template": "forest", "erase": False},
                                               {"x": 71, "y": 0, "template": "forest", "erase": False}]})
            self.assertEqual(result["saved"]["zones"], 1)
            self.assertEqual(result["zone_cells"], [{"x": 60, "y": 0, "template": "forest"}])
            # Generation is a subset: (60, 0) only becomes tree/wild_food when
            # its deterministic rolls fall under the forest densities.
            generated = (app.map_config._zone_roll("forest", 60, 0)
                         < app.map_config.ZONE_TEMPLATES["forest"]["density"])
            self.assertEqual(app._stored_terrain(conn, 60, 0), "tree" if generated else "land")
            self.assertEqual(app._stored_terrain(conn, -60, 5), "sand")
            self.assertIsNone(app._stored_terrain(conn, 71, 0))
            has_food = (generated and app.map_config._zone_roll("forest", 60, 0, "resource") < 0.6)
            self.assertEqual(app._viewport_resources(conn, (60, 0, 60, 0)),
                             [{"x": 60, "y": 0, "kind": "wild_food"}] if has_food else [])
            self.assertEqual(app._viewport_resources(conn, (71, 0, 71, 0)), [])
            self.assertIn({"x": 60, "y": 0, "terrain": "tree" if generated else "land"},
                          app._viewport_cells(conn, (55, -5, 75, 5)))
        finally:
            conn.close()

    def test_asset_placement_and_terrain_skip(self):
        conn = app._map_conn()
        try:
            result = self.save(conn, {"assets": [{"kind": "well", "x": 10, "y": 10}],
                                     "terrain": [{"x": 10, "y": 10, "terrain": "sand"},
                                                 {"x": 9, "y": 9, "terrain": "sand"}]})
            self.assertEqual(result["saved"]["assets"], 1)
            self.assertEqual(result["saved"]["terrain"], 1)  # asset cell skipped
            self.assertEqual(app._stored_terrain(conn, 10, 10), "land")
            self.assertEqual(app._stored_terrain(conn, 9, 9), "sand")
            self.assertEqual(result["assets"][0]["kind"], "well")
            viewport = app._viewport_assets(conn, (10, 10, 10, 10))
            self.assertEqual([(a["w"], a["h"]) for a in viewport], [(2, 2)])
        finally:
            conn.close()

    def test_bonfire_asset_listed_and_round_trip(self):
        self.assertIn("bonfire", app.map_config_endpoint()["assets"])
        conn = app._map_conn()
        try:
            placed = self.save(conn, {"assets": [{"kind": "bonfire", "x": 10, "y": 10}]})
            self.assertEqual(placed["saved"]["assets"], 1)
            asset_id = placed["assets"][0]["id"]
            self.assertEqual(
                [(a["kind"], a["w"], a["h"])
                 for a in app._viewport_assets(conn, (10, 10, 11, 11))],
                [("bonfire", 2, 2)])
            self.save(conn, {"asset_erases": [asset_id]})
            self.assertEqual(app._all_assets(conn), [])
        finally:
            conn.close()

    def test_plotted_cottage_is_an_ownerless_shelter_object(self):
        conn = app._map_conn()
        try:
            placed = self.save(conn, {"assets": [{"kind": "cottage", "x": 10, "y": 10}]})
            self.assertEqual(placed["saved"]["assets"], 1)
            asset_id = placed["assets"][0]["id"]
            with self.assertRaises(ValueError):
                self.save(conn, {"assets": [{"kind": "cottage", "x": 11, "y": 10}]})
            assets = app._viewport_assets(conn, (0, 0, 20, 20))
            self.assertEqual([(a["kind"], a["w"], a["h"]) for a in assets], [("cottage", 2, 2)])
            # No villagers: the plotted shelter must survive the display-cell early return.
            objects = app._map_objects([], [], assets)
            self.assertEqual(len(objects), 1)
            self.assertEqual(
                (objects[0]["kind"], objects[0]["variant"], objects[0]["w"],
                 objects[0]["h"], objects[0]["owners"]),
                ("shelter", "cottage", 2, 2, []))
            self.save(conn, {"asset_erases": [asset_id]})
            self.assertEqual(app._all_assets(conn), [])
        finally:
            conn.close()

    def test_asset_validation_overlap_totem_and_batch(self):
        conn = app._map_conn()
        try:
            self.save(conn, {"assets": [{"kind": "well", "x": 10, "y": 10}]})
            bad_batches = [
                [{"kind": "well", "x": 11, "y": 10}],                       # overlaps existing
                [{"kind": "well", "x": -1, "y": -1}],                       # covers totem
                [{"kind": "well", "x": 20, "y": 20}, {"kind": "well", "x": 21, "y": 20}],
                [{"kind": "castle", "x": 20, "y": 20}],                     # unknown kind
            ]
            for batch in bad_batches:
                with self.assertRaises(ValueError, msg=str(batch)):
                    self.save(conn, {"assets": batch})
            # The seed no longer bounds assets: a well may sit outside it.
            self.save(conn, {"assets": [{"kind": "well", "x": 49, "y": 49}]})
            self.assertEqual(len(app._all_assets(conn)), 2)
        finally:
            conn.close()

    def test_invalid_asset_rolls_back_terrain(self):
        conn = app._map_conn()
        try:
            with self.assertRaises(ValueError):
                self.save(conn, {"terrain": [{"x": 3, "y": 3, "terrain": "sea"}],
                                 "assets": [{"kind": "boat", "x": 3, "y": 3}]})  # boat on land
            self.assertEqual(app._stored_terrain(conn, 3, 3), "land")  # rolled back
            self.assertEqual(app._all_assets(conn), [])
        finally:
            conn.close()

    def test_asset_erase_unknown_ignored_and_frees_footprint(self):
        conn = app._map_conn()
        try:
            placed = self.save(conn, {"assets": [{"kind": "well", "x": 12, "y": 12}]})
            asset_id = placed["assets"][0]["id"]
            result = self.save(conn, {"asset_erases": [99999, asset_id]})
            self.assertEqual(result["assets"], [])
            again = self.save(conn, {"assets": [{"kind": "well", "x": 12, "y": 12}]})
            self.assertEqual(len(again["assets"]), 1)
        finally:
            conn.close()

    def test_boat_rotation_and_validation(self):
        conn = app._map_conn()
        try:
            self.paint(conn, [(48, 48), (48, 49), (40, 40), (41, 40)])
            self.save(conn, {"assets": [{"kind": "boat", "x": 48, "y": 48}]})  # vertical 1x2
            self.save(conn, {"assets": [{"kind": "boat", "x": 40, "y": 40, "rot": "h"}]})  # horizontal 2x1
            bad = [
                {"kind": "boat", "x": 35, "y": 35, "rot": "v"},  # unknown rotation
                {"kind": "well", "x": 30, "y": 30, "rot": "h"},  # well is not rotatable
            ]
            for entry in bad:
                with self.assertRaises(ValueError, msg=str(entry)):
                    self.save(conn, {"assets": [entry]})
            # Outside the seed is allowed: unplotted cells are sea, legal water.
            self.save(conn, {"assets": [{"kind": "boat", "x": 60, "y": 60}]})
            self.assertEqual(len(app._all_assets(conn)), 3)
        finally:
            conn.close()

    def test_rotated_boat_overlaps_well(self):
        conn = app._map_conn()
        try:
            self.save(conn, {"assets": [{"kind": "well", "x": 10, "y": 10}]})  # 10..11 x 10..11
            for entry in ({"kind": "boat", "x": 11, "y": 10, "rot": "h"},  # 11..12 x 10
                          {"kind": "boat", "x": 10, "y": 11}):             # 10 x 11..12
                with self.assertRaises(ValueError, msg=str(entry)) as ctx:
                    self.save(conn, {"assets": [entry]})
                self.assertIn("well", str(ctx.exception))
            self.assertEqual(len(app._all_assets(conn)), 1)
        finally:
            conn.close()

    def test_boat_requires_beach_or_water(self):
        conn = app._map_conn()
        try:
            # Seeded land: rejected with a clear message and nothing saved.
            with self.assertRaises(ValueError) as ctx:
                self.save(conn, {"assets": [{"kind": "boat", "x": 10, "y": 10}]})
            self.assertIn("beach zones or water", str(ctx.exception))
            self.assertEqual(app._all_assets(conn), [])
            # Beach and fresh water are allowed.
            self.paint(conn, [(20, 20), (20, 21)], "beach")
            self.save(conn, {"assets": [{"kind": "boat", "x": 20, "y": 20}]})
            self.paint(conn, [(30, 30), (30, 31)], "fresh_water")
            self.save(conn, {"assets": [{"kind": "boat", "x": 30, "y": 30}]})
            # Unplotted cells default to sea and are allowed.
            conn.execute("DELETE FROM map_cells WHERE (x, y) IN ((40, 40), (40, 41))")
            self.save(conn, {"assets": [{"kind": "boat", "x": 40, "y": 40}]})
            self.assertEqual(len(app._all_assets(conn)), 3)
            # Half land, half sea: the whole footprint must be allowed.
            self.paint(conn, [(49, 5)])
            with self.assertRaises(ValueError):
                self.save(conn, {"assets": [{"kind": "boat", "x": 49, "y": 5}]})  # (49,5) sea, (49,6) land
            # A well is unaffected by the rule: any in-seed cell.
            self.save(conn, {"assets": [{"kind": "well", "x": 10, "y": 10}]})
        finally:
            conn.close()

    def test_shelter_assets_require_walkable_cells(self):
        conn = app._map_conn()
        try:
            # Seeded land: allowed for both kinds with their own footprints.
            placed = self.save(conn, {"assets": [{"kind": "cottage", "x": 10, "y": 10},
                                                {"kind": "camping_tent", "x": 14, "y": 10}]})
            self.assertEqual(placed["saved"]["assets"], 2)
            viewport = app._viewport_assets(conn, (10, 10, 14, 11))
            self.assertEqual([(a["kind"], a["w"], a["h"]) for a in viewport],
                             [("cottage", 2, 2), ("camping_tent", 1, 2)])
            # Sand, beach and fresh water are walkable too (1x2 footprint).
            self.paint(conn, [(20, 20)], "sand")
            self.paint(conn, [(20, 21)], "beach")
            self.paint(conn, [(20, 22)], "fresh_water")
            self.save(conn, {"assets": [{"kind": "camping_tent", "x": 20, "y": 20},
                                        {"kind": "camping_tent", "x": 20, "y": 22}]})
            # Sea, river, tree and unplotted (defaults to sea) are not walkable.
            self.paint(conn, [(30, 30)], "sea")
            self.paint(conn, [(30, 31)], "river")
            self.paint(conn, [(30, 32)], "tree")
            conn.execute("DELETE FROM map_cells WHERE x=40 AND y=40")
            conn.commit()  # a later failed save rolls back to here
            for kind, x, y in (("camping_tent", 30, 30), ("camping_tent", 30, 31),
                              ("camping_tent", 30, 32), ("cottage", 40, 40)):
                with self.assertRaises(ValueError, msg=f"{kind} ({x},{y})") as ctx:
                    self.save(conn, {"assets": [{"kind": kind, "x": x, "y": y}]})
                self.assertIn("walkable", str(ctx.exception))
            # Overlap is unchanged.
            with self.assertRaises(ValueError):
                self.save(conn, {"assets": [{"kind": "cottage", "x": 10, "y": 10}]})
            # Outside the seed the terrain rule still applies: unplotted is sea,
            # so it fails until land is painted there, then it succeeds.
            for x, y in ((50, 5), (50, 6)):
                self.paint(conn, [(x, y)], "land")
            self.save(conn, {"assets": [{"kind": "camping_tent", "x": 50, "y": 5}]})
        finally:
            conn.close()

    def test_boat_on_beach_zone_or_water(self):
        conn = app._map_conn()
        try:
            # Drawn Beach zone membership counts even when the terrain is land.
            for x, y in ((25, 25), (25, 26), (27, 25), (28, 25)):
                conn.execute("INSERT INTO drawn_zones(x, y, template) VALUES (?, ?, 'beach')", (x, y))
            self.assertEqual(app._stored_terrain(conn, 25, 25), "land")
            self.save(conn, {"assets": [{"kind": "boat", "x": 25, "y": 25}]})
            self.save(conn, {"assets": [{"kind": "boat", "x": 27, "y": 25, "rot": "h"}]})
            # Sand outside a beach zone stays a 400.
            self.paint(conn, [(35, 35), (35, 36)], "sand")
            with self.assertRaises(ValueError):
                self.save(conn, {"assets": [{"kind": "boat", "x": 35, "y": 35}]})
            # Half in a beach zone, half on sand outside: the whole footprint must pass.
            conn.execute("INSERT INTO drawn_zones(x, y, template) VALUES (35, 35, 'beach')")
            with self.assertRaises(ValueError):
                self.save(conn, {"assets": [{"kind": "boat", "x": 35, "y": 35}]})
            # River, sea and unplotted (default sea) cells are all water for a boat.
            self.paint(conn, [(41, 40), (41, 41)], "river")
            self.save(conn, {"assets": [{"kind": "boat", "x": 41, "y": 40}]})
            self.paint(conn, [(44, 40), (44, 41)], "sea")
            self.save(conn, {"assets": [{"kind": "boat", "x": 44, "y": 40}]})
            conn.execute("DELETE FROM map_cells WHERE (x, y) IN ((47, 40), (47, 41))")
            self.save(conn, {"assets": [{"kind": "boat", "x": 47, "y": 40}]})
        finally:
            conn.close()

    def test_boat_terrain_checked_per_orientation(self):
        conn = app._map_conn()
        try:
            self.paint(conn, [(10, 10), (11, 10)])  # horizontal footprint only
            with self.assertRaises(ValueError):
                self.save(conn, {"assets": [{"kind": "boat", "x": 10, "y": 10}]})  # vertical needs (10,11)
            self.save(conn, {"assets": [{"kind": "boat", "x": 10, "y": 10, "rot": "h"}]})
            self.paint(conn, [(20, 20), (20, 21)])  # vertical footprint only
            with self.assertRaises(ValueError):
                self.save(conn, {"assets": [{"kind": "boat", "x": 20, "y": 20, "rot": "h"}]})  # needs (21,20)
            self.save(conn, {"assets": [{"kind": "boat", "x": 20, "y": 20}]})
        finally:
            conn.close()

    def test_boat_terrain_in_same_save_is_not_seen_yet(self):
        conn = app._map_conn()
        try:
            # Assets are validated before this save's terrain: painting water
            # under the boat in the same batch does not make it legal.
            with self.assertRaises(ValueError):
                self.save(conn, {"assets": [{"kind": "boat", "x": 10, "y": 10}],
                                 "terrain": [{"x": 10, "y": 10, "terrain": "sea"},
                                             {"x": 10, "y": 11, "terrain": "sea"}]})
            self.assertEqual(app._all_assets(conn), [])
            self.assertEqual(app._stored_terrain(conn, 10, 10), "land")  # rolled back
            # Saving the terrain first, then the boat, works.
            self.paint(conn, [(10, 10), (10, 11)])
            self.save(conn, {"assets": [{"kind": "boat", "x": 10, "y": 10}]})
        finally:
            conn.close()

    def test_asset_payload_rotation_and_footprint(self):
        conn = app._map_conn()
        try:
            self.paint(conn, [(5, 5), (5, 6), (8, 5), (9, 5)])
            self.save(conn, {"assets": [{"kind": "boat", "x": 5, "y": 5},
                                        {"kind": "boat", "x": 8, "y": 5, "rot": "h"}]})
            rows = app._viewport_assets(conn, (0, 0, 20, 20))
            self.assertEqual([(a["kind"], a["rot"], a["w"], a["h"]) for a in rows],
                             [("boat", "", 1, 2), ("boat", "h", 2, 1)])
        finally:
            conn.close()
        data = app.map_cells(0, 0, 20, 20)
        self.assertEqual([(a["kind"], a["rot"], a["w"], a["h"]) for a in data["assets"]],
                         [("boat", "", 1, 2), ("boat", "h", 2, 1)])

    def test_rotation_migration_column_present_and_idempotent(self):
        import sqlite3
        path = Path(self.folder.name) / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE map_objects (id INTEGER PRIMARY KEY, kind TEXT, x INTEGER, y INTEGER, name TEXT)")
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO map_objects(kind, x, y) VALUES ('well', 3, 3)")
        conn.commit()
        conn.close()
        for _ in range(2):  # second open: the meta flag stops the ALTER from re-running
            conn = app._map_conn()
            try:
                columns = [row[1] for row in conn.execute("PRAGMA table_info(map_objects)")]
                self.assertEqual(columns.count("rot"), 1)
                self.assertEqual(
                    conn.execute("SELECT rot FROM map_objects WHERE id=1").fetchone()[0], "")
                self.assertIsNotNone(
                    conn.execute("SELECT 1 FROM meta WHERE key='map_v6_rot'").fetchone())
            finally:
                conn.close()

    def test_shelter_kinds_migration_removes_old_shelter_once(self):
        import sqlite3
        path = Path(self.folder.name) / "map.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE map_objects (id INTEGER PRIMARY KEY, kind TEXT, x INTEGER, y INTEGER, name TEXT)")
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.executemany("INSERT INTO map_objects(kind, x, y) VALUES (?, ?, ?)",
                         [("shelter", 3, 3), ("well", 4, 4)])
        conn.commit()
        conn.close()
        for _ in range(2):  # second open: the meta flag stops the DELETE from re-running
            conn = app._map_conn()
            try:
                self.assertEqual(
                    [r[0] for r in conn.execute("SELECT kind FROM map_objects ORDER BY id")],
                    ["well"])
                self.assertIsNotNone(
                    conn.execute("SELECT 1 FROM meta WHERE key='map_v7_shelter_kinds'").fetchone())
            finally:
                conn.close()

    def test_batch_limit_and_unknown_terrain_rollback(self):
        conn = app._map_conn()
        try:
            with self.assertRaises(ValueError):
                self.save(conn, {"asset_erases": list(range(10001))})
            with self.assertRaises(ValueError):
                self.save(conn, {"terrain": [{"x": 4, "y": 4, "terrain": "lava"}]})
            self.assertEqual(app._stored_terrain(conn, 4, 4), "land")
        finally:
            conn.close()

    def test_config_and_cells_endpoints_shape(self):
        cfg = app.map_config_endpoint()
        self.assertNotIn("zones", cfg)
        self.assertIn("forest", cfg["zone_templates"])
        self.assertEqual(cfg["assets"]["well"]["w"], 2)
        conn = app._map_conn()
        try:
            self.save(conn, {"assets": [{"kind": "well", "x": 1, "y": 1}],
                             "zones": [{"x": 5, "y": 5, "template": "forest", "erase": False},
                                       {"x": 6, "y": 6, "template": "mining", "erase": False}]})
        finally:
            conn.close()
        data = app.map_cells(0, 0, 9, 9)
        self.assertNotIn("zone_exclusions", data)
        expected_zones = {(x, y): "village" for x in range(0, 10) for y in range(0, 10)
                          if (x, y) != (0, 0)}
        expected_zones[(5, 5)] = "forest"
        expected_zones[(6, 6)] = "mining"
        self.assertEqual({(c["x"], c["y"]): c["template"] for c in data["zone_cells"]},
                         expected_zones)
        self.assertEqual(data["resources"], [{"x": 5, "y": 5, "kind": "wild_food"}])
        self.assertEqual([(a["kind"], a["w"], a["h"]) for a in data["assets"]], [("well", 2, 2)])

    def test_cave_marker_only_after_a_visit(self):
        with mock.patch.object(app, "read_state", return_value={"visited_places": []}):
            self.assertEqual([o for o in app.map_cells(0, 0, 9, 9)["objects"] if o["kind"] == "cave"], [])
        with mock.patch.object(app, "read_state", return_value={"visited_places": ["cave"]}):
            caves = [o for o in app.map_cells(0, 0, 9, 9)["objects"] if o["kind"] == "cave"]
        self.assertEqual([(c["x"], c["y"]) for c in caves], [app.map_config.PLACE_CELLS["cave"]])

    def _map_with(self, state):
        # A wide viewport so a grave at any place cell is inside the response.
        with mock.patch.object(app, "read_state", return_value=state), \
                mock.patch.object(app, "latest_villager_events", return_value={}):
            return app.map_cells(-50, -50, 49, 49)

    def test_dead_villagers_become_one_persistent_grave(self):
        roster = [{"name": "Ada", "zone": "village"},
                  {"name": "Bram", "zone": "forest", "alive": False}]
        state = {"day": 1, "villagers": roster, "villager": roster[0], "active": 0}
        data = self._map_with(state)
        again = self._map_with(state)
        # The dead leave the villager layer (no dot, no follow/count entry).
        self.assertEqual([v["name"] for v in data["villagers"]], ["Ada"])
        graves = [a for a in data["assets"] if a["kind"] == "grave"]
        self.assertEqual(len(graves), 1)
        self.assertEqual(graves[0]["name"], "Bram")
        self.assertIsInstance(graves[0]["x"], int)
        self.assertIsInstance(graves[0]["y"], int)
        # Re-syncing never duplicates it (unique index + INSERT OR IGNORE).
        self.assertEqual(len([a for a in again["assets"] if a["kind"] == "grave"]), 1)

    def test_grave_survives_roster_removal_and_stays_erased(self):
        roster = [{"name": "Ada", "zone": "village"},
                  {"name": "Bram", "zone": "forest", "alive": False}]
        state = {"day": 1, "villagers": roster, "villager": roster[0], "active": 0}
        grave = [a for a in self._map_with(state)["assets"] if a["kind"] == "grave"][0]
        # The villager was removed from the roster: the grave object stays.
        living = {"day": 1, "villagers": [roster[0]], "villager": roster[0], "active": 0}
        self.assertEqual([a["id"] for a in self._map_with(living)["assets"]
                          if a["kind"] == "grave"], [grave["id"]])
        # Erasing it in the map editor deletes it...
        conn = app._map_conn()
        try:
            app._save_map(conn, {"asset_erases": [grave["id"]]})
        finally:
            conn.close()
        self.assertEqual([a for a in self._map_with(living)["assets"] if a["kind"] == "grave"], [])
        # ...and it is never re-created, even when the dead villager is back in the roster.
        self.assertEqual([a for a in self._map_with(state)["assets"] if a["kind"] == "grave"], [])

    def test_map_page_has_measure_tools(self):
        html = app.map_page().body.decode()
        self.assertIn('id="measure-toggle"', html)
        self.assertIn('id="measure-panel"', html)

    def test_pages_show_the_app_version(self):
        for page in (app.index, app.map_page):
            html = page().body.decode()
            self.assertIn(f"v{app.APP_VERSION}", html)
            self.assertNotIn("{{VERSION}}", html)

    def test_old_save_endpoints_gone_new_one_registered(self):
        routes = {(route.path, method) for route in app.app.routes
                  for method in (getattr(route, "methods", None) or set())}
        self.assertIn(("/api/map/save", "POST"), routes)
        self.assertNotIn(("/api/map/cells", "POST"), routes)
        self.assertNotIn(("/api/map/zone-cells", "POST"), routes)

    def test_stable_color_follows_identity_not_index(self):
        self.assertEqual(app._stable_color("Ada", 0), app._stable_color("Ada", 5))
        self.assertIn(app._stable_color("Ada", 0), app.VILLAGER_PALETTE)
        self.assertEqual(app._stable_color(None, 9),
                         app.VILLAGER_PALETTE[9 % len(app.VILLAGER_PALETTE)])

    def test_stable_colors_unique_across_roster(self):
        used = set()
        for i in range(25):
            color = app._stable_color(f"villager-{i}", i, used)
            self.assertNotIn(color, used)
            used.add(color)
        self.assertEqual(len(used), 25)

    def test_slim_state_colors_match_display_cells(self):
        roster = [{"name": "Ada", "id": "a1"}, {"name": "Bram", "id": "b2"}, {"name": "Cid"}]
        state = {"day": 1, "clock": "10:00", "villagers": roster, "villager": roster[1], "active": 1}
        slim = slim_state(state)
        colors = [v["color"] for v in slim["villagers"]]
        self.assertEqual(colors, app._villager_colors(roster))
        self.assertEqual(len(set(colors)), 3)
        self.assertEqual(slim["villager"]["color"], colors[1])
        conn = app._map_conn()
        try:
            with mock.patch.object(app, "read_state", return_value=state):
                display = app._villager_display_cells(conn, {})
        finally:
            conn.close()
        self.assertEqual([v["color"] for v in display], colors)

    def test_display_cells_carry_basic_stats_and_tolerate_missing_needs(self):
        roster = [
            {"name": "Ada", "zone": "forest", "health": 87.6, "needs": {"hunger": 40}},
            {"name": "Bram"},
        ]
        state = {"day": 1, "villagers": roster, "villager": roster[0], "active": 0}
        conn = app._map_conn()
        try:
            with mock.patch.object(app, "read_state", return_value=state):
                display = app._villager_display_cells(conn, {})
        finally:
            conn.close()
        self.assertEqual(display[0]["engine_zone"], "forest")
        self.assertNotIn("zone", display[0])
        self.assertIn(display[0]["terrain"], app.map_config.TERRAIN)
        self.assertIn("template", display[0])
        self.assertEqual(display[0]["health"], 88)
        self.assertEqual(display[0]["hunger"], 40)
        self.assertNotIn("health", display[1])
        self.assertIn(display[1]["place"], app.map_config.PLACE_CELLS)

    def test_display_cells_flag_the_dead(self):
        roster = [{"name": "Ada", "alive": False}, {"name": "Bram"}]
        state = {"day": 1, "villagers": roster, "villager": roster[0], "active": 0}
        conn = app._map_conn()
        try:
            with mock.patch.object(app, "read_state", return_value=state):
                display = app._villager_display_cells(conn, {})
        finally:
            conn.close()
        self.assertFalse(display[0]["alive"])
        self.assertTrue(display[1]["alive"])

    def _event_db(self, events):
        import sqlite3
        path = Path(self.folder.name) / "state.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, day INTEGER, "
                     "clock TEXT, event TEXT, command TEXT, payload TEXT)")
        for e in events:
            conn.execute(
                "INSERT INTO events(day, clock, event, command, payload) VALUES (?, ?, ?, ?, ?)",
                (e.get("day"), e.get("clock"), e.get("event"), e.get("command"), json.dumps(e)))
        conn.commit()
        conn.close()
        return path

    def test_latest_villager_events_picks_newest_per_name(self):
        path = self._event_db([
            {"day": 1, "clock": "01:00", "name": "Ada", "action": "sleep", "detail": "slept"},
            {"day": 1, "clock": "02:00", "name": "Bram", "action": "eat", "detail": "ate"},
            {"day": 1, "clock": "03:00", "name": "Ada", "action": "mine", "detail": "mined"},
        ])
        with mock.patch.object(app, "STATE_DB", path):
            latest = app.latest_villager_events(["Ada", "Bram", "Cid"])
            # scan=1 only sees the newest row; Ada and Bram come from the LIKE fallback.
            fallback = app.latest_villager_events(["Ada", "Bram"], scan=1)
        self.assertEqual(latest["Ada"]["action"], "mine")
        self.assertEqual(latest["Bram"]["action"], "eat")
        self.assertNotIn("Cid", latest)
        self.assertEqual(fallback["Ada"]["action"], "mine")
        self.assertEqual(fallback["Bram"]["action"], "eat")

    def test_latest_villager_events_skips_null_payload(self):
        path = self._event_db([
            {"day": 1, "clock": "01:00", "name": "Ada", "action": "sleep", "detail": "slept"},
        ])
        import sqlite3
        conn = sqlite3.connect(path)
        conn.execute("INSERT INTO events(day, clock, event, command, payload) "
                     "VALUES (1, '02:00', 'legacy', '', NULL)")
        conn.commit()
        conn.close()
        with mock.patch.object(app, "STATE_DB", path):
            latest = app.latest_villager_events(["Ada"])
        self.assertEqual(latest["Ada"]["action"], "sleep")

    def test_map_cells_attach_compact_latest_event(self):
        path = self._event_db([
            {"day": 3, "clock": "09:05", "name": "Ada", "wetness": 8.4, "conditions": ["cold", "dry"]},
            {"day": 3, "clock": "09:15", "name": "Ada", "event": "sick",
             "detail": "ate food", "hunger": 80, "weather": "clear"},
        ])
        roster = [{"name": "Ada", "zone": "village"}]
        state = {"day": 3, "villagers": roster, "villager": roster[0], "active": 0}
        with mock.patch.object(app, "STATE_DB", path), \
                mock.patch.object(app, "read_state", return_value=state):
            data = app.map_cells(0, 0, 9, 9)
        entry = data["villagers"][0]
        # The newest event wins, but a wetness reading is filled from the newest
        # event that has one (the sick event above carries none).
        self.assertEqual(entry["latest_event"],
                         {"day": 3, "clock": "09:15", "detail": "ate food", "event": "sick"})
        self.assertEqual(entry["wetness"], 8.4)
        self.assertEqual(entry["conditions"], ["cold", "dry"])

    def test_map_cells_attach_carried_items(self):
        path = self._event_db([])
        roster = [{"name": "Ada", "zone": "village", "carried_weight": 10.5, "carry_capacity": 60,
                   "cart": True, "cart_type": "sled", "durability": {"cart": 9},
                   "inventory": {"wood": 2, "sticks": 1, "wild_food": 0}}]
        state = {"day": 1, "villagers": roster, "villager": roster[0], "active": 0}
        with mock.patch.object(app, "STATE_DB", path), \
                mock.patch.object(app, "read_state", return_value=state):
            data = app.map_cells(0, 0, 9, 9)
        self.assertEqual(data["villagers"][0]["inventory"], {"wood": 2, "sticks": 1})
        self.assertEqual(data["villagers"][0]["carried_weight"], 10.5)
        self.assertEqual(data["villagers"][0]["carry_capacity"], 60)
        self.assertEqual(data["villagers"][0]["cart"],
                         {"type": "sled", "owner": "Ada", "durability": 9})

    def test_display_cells_terrain_template_at_clearing_without_drawn_zone(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE map_cells (x INTEGER, y INTEGER, terrain TEXT)")
            conn.execute("CREATE TABLE drawn_zones (x INTEGER, y INTEGER, template TEXT)")
            conn.execute("CREATE TABLE map_objects (id INTEGER PRIMARY KEY, kind TEXT, x INTEGER, y INTEGER, rot TEXT NOT NULL DEFAULT '', name TEXT)")
            cx, cy = app.map_config.PLACE_CELLS["clearing"]
            conn.execute("INSERT INTO map_cells VALUES (?, ?, 'land')", (cx, cy))
            roster = [{"name": "Ada", "zone": "forest", "place": "clearing"}]
            state = {"day": 1, "villagers": roster, "villager": roster[0], "active": 0}
            with mock.patch.object(app, "read_state", return_value=state):
                display = app._villager_display_cells(conn, {})
        finally:
            conn.close()
        self.assertEqual(display[0]["cell"], {"x": cx, "y": cy})
        self.assertEqual(display[0]["terrain"], "land")
        self.assertIsNone(display[0]["template"])
        self.assertEqual(display[0]["engine_zone"], "forest")

    def test_display_cell_prefers_the_place_zone_over_the_engine_zone(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE map_cells (x INTEGER, y INTEGER, terrain TEXT)")
            conn.execute("CREATE TABLE drawn_zones (x INTEGER, y INTEGER, template TEXT)")
            conn.execute("CREATE TABLE map_objects (id INTEGER PRIMARY KEY, kind TEXT, x INTEGER, y INTEGER, rot TEXT NOT NULL DEFAULT '', name TEXT)")
            trail = {(x, y) for x in range(10, 13) for y in range(10, 13)}
            forest = {(x, y) for x in range(20, 23) for y in range(20, 23)}
            for cells, template in ((trail, "trail"), (forest, "forest")):
                for x, y in cells:
                    conn.execute("INSERT INTO map_cells VALUES (?, ?, 'land')", (x, y))
                    conn.execute("INSERT INTO drawn_zones VALUES (?, ?, ?)", (x, y, template))
            roster = [{"name": "Ada", "zone": "forest", "place": "trail"}]
            state = {"day": 1, "villagers": roster, "villager": roster[0], "active": 0}
            with mock.patch.object(app, "read_state", return_value=state):
                display = app._villager_display_cells(conn, {})
        finally:
            conn.close()
        cell = (display[0]["cell"]["x"], display[0]["cell"]["y"])
        self.assertIn(cell, trail)
        self.assertNotIn(cell, forest)
        self.assertEqual(display[0]["template"], "trail")

    def _state(self, roster, day=1, clock="10:00"):
        return {"day": day, "clock": clock, "villagers": roster,
                "villager": roster[0] if roster else None, "active": 0}

    def _display(self, state):
        conn = app._map_conn()
        try:
            with mock.patch.object(app, "read_state", return_value=state):
                return app._villager_display_cells(conn, {})
        finally:
            conn.close()

    def test_display_cell_stable_while_the_clock_advances(self):
        # A resting villager keeps its cell: the clock must not relocate it.
        roster = [{"name": "Ada", "id": "a1", "zone": "village", "place": "square"}]
        cells = set()
        for hour in range(24):
            entry = self._display(self._state(roster, clock=f"{hour:02d}:00"))[0]
            cells.add((entry["cell"]["x"], entry["cell"]["y"]))
        self.assertEqual(len(cells), 1)
        self.assertEqual(self._display(self._state(roster, clock="09:30"))[0]["period"], "village:square")

    def test_display_cell_moves_when_the_villager_moves(self):
        roster = [{"name": "Ada", "id": "a1", "zone": "village", "place": "square"}]
        here = self._display(self._state(roster))[0]["cell"]
        roster[0]["zone"] = "forest"
        roster[0]["place"] = "clearing"
        there = self._display(self._state(roster))[0]["cell"]
        self.assertNotEqual(here, there)

    def test_display_cells_unique_walkable_inside_zone(self):
        conn = app._map_conn()
        try:
            with conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO drawn_zones(x, y, template) VALUES (?, ?, 'forest')",
                    [(x, y) for x in range(20, 25) for y in range(20, 25)])
                conn.execute("INSERT INTO map_objects(kind, x, y) VALUES ('well', 20, 20)")
        finally:
            conn.close()
        roster = [{"name": n, "id": n, "zone": "forest"} for n in ("Ada", "Bram", "Cid")]
        display = self._display(self._state(roster))
        cells = [(v["cell"]["x"], v["cell"]["y"]) for v in display]
        self.assertEqual(len(set(cells)), 3)
        for x, y in cells:
            self.assertTrue(20 <= x < 25 and 20 <= y < 25)
            self.assertNotEqual((x, y), app.map_config.TOTEM_CELL)
            self.assertNotIn((x, y), {(20, 20), (21, 20), (20, 21), (21, 21)})

    def test_display_cells_fallback_without_drawn_zone(self):
        roster = [{"name": n, "id": n, "zone": "forest"} for n in ("Ada", "Bram", "Cid")]
        display = self._display(self._state(roster))
        cells = [(v["cell"]["x"], v["cell"]["y"]) for v in display]
        self.assertEqual(len(set(cells)), 3)
        for entry in display:
            self.assertNotEqual((entry["cell"]["x"], entry["cell"]["y"]),
                                app.map_config.TOTEM_CELL)
            self.assertTrue(app.map_config.can_enter(entry["terrain"]))
        self.assertIsNone(display[0]["template"])

    def test_display_cells_shelter_place_uses_shelter_cell(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE map_cells (x INTEGER, y INTEGER, terrain TEXT)")
            conn.execute("CREATE TABLE drawn_zones (x INTEGER, y INTEGER, template TEXT)")
            conn.execute("CREATE TABLE map_objects (id INTEGER PRIMARY KEY, kind TEXT, x INTEGER, y INTEGER, rot TEXT NOT NULL DEFAULT '', name TEXT)")
            for x in range(3, 8):
                for y in range(3, 8):
                    conn.execute("INSERT INTO map_cells VALUES (?, ?, 'land')", (x, y))
            roster = [{"name": "Joss", "zone": "village", "place": "shelter",
                       "shelter_cell": [5, 5]}]
            state = {"day": 1, "villagers": roster, "villager": roster[0], "active": 0}
            with mock.patch.object(app, "read_state", return_value=state):
                display = app._villager_display_cells(conn, {})
        finally:
            conn.close()
        cell = display[0]["cell"]
        self.assertLessEqual(max(abs(cell["x"] - 5), abs(cell["y"] - 5)), 2)
        self.assertNotEqual((cell["x"], cell["y"]), app.map_config.PLACE_CELLS["shelter"])

    def test_boat_villager_can_use_water_zone_landlocked_cannot(self):
        conn = app._map_conn()
        try:
            with conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO drawn_zones(x, y, template) VALUES (?, ?, 'water')",
                    [(x, y) for x in range(40, 45) for y in range(-20, -15)])
                conn.execute(
                    "UPDATE map_cells SET terrain='sea' WHERE x BETWEEN 40 AND 44 "
                    "AND y BETWEEN -20 AND -15")
        finally:
            conn.close()
        roster = [{"name": "Sailor", "id": "s", "zone": "coast", "boat": True},
                  {"name": "Walker", "id": "w", "zone": "coast"}]
        display = self._display(self._state(roster))
        sailor, walker = display
        self.assertEqual(sailor["template"], "water")
        self.assertIn(sailor["terrain"], ("sea", "river"))
        self.assertTrue(40 <= sailor["cell"]["x"] < 45 and -20 <= sailor["cell"]["y"] < -15)
        self.assertTrue(app.map_config.can_enter(walker["terrain"]))
        self.assertNotIn(walker["terrain"], ("sea", "river"))

    def test_map_objects_grouping_sharing_and_none_skipped(self):
        roster = [
            {"name": "Ada", "shelter_cell": [1, 2], "farm_cell": [3, 4]},
            {"name": "Bram", "shelter_cell": [1, 2], "farm_cell": None},
            {"name": "Cid", "shelter_cell": None, "farm_cell": [3, 4]},
            {"name": "Dee"},
        ]
        self.assertEqual(app._map_objects(roster), [
            {"kind": "shelter", "x": 1, "y": 2, "w": 1, "h": 2, "owners": ["Ada", "Bram"]},
            {"kind": "farm", "x": 3, "y": 4, "w": 1, "h": 1, "owners": ["Ada", "Cid"]},
        ])
        self.assertEqual(
            app._map_objects([{"name": "Ada", "shelter": "cabin", "shelter_cell": [1, 2]}]),
            [{"kind": "shelter", "x": 1, "y": 2, "w": 3, "h": 2, "variant": "cabin",
              "owners": ["Ada"]}])
        # A helper listed first has no shelter of its own: the occupant who
        # built it supplies the variant and footprint.
        self.assertEqual(
            app._map_objects([
                {"name": "Bram", "shelter": None, "shelter_cell": [1, 2]},
                {"name": "Joss", "shelter": "tent", "shelter_cell": [1, 2]},
            ]),
            [{"kind": "shelter", "x": 1, "y": 2, "w": 1, "h": 2, "variant": "tent",
              "owners": ["Bram", "Joss"]}])
        self.assertEqual(app._map_objects([]), [])
        self.assertEqual(app._map_objects(None), [])

    def test_shelter_site_object_from_project(self):
        project = {"variant": "bush_tent", "anchor": [4, 5], "phase": "build",
                   "progress_min": 60, "total_min": 240, "lead": "Ada"}
        self.assertEqual(app._shelter_site_object(project), {
            "kind": "shelter_site", "x": 4, "y": 5, "w": 1, "h": 2,
            "variant": "bush_tent", "phase": "build", "progress": 25,
            "owners": ["Ada"]})
        gather = {**project, "phase": "gather", "need": {"wood": 10, "sticks": 4}}
        roster = [{"name": "Ada", "inventory": {"wood": 5, "sticks": 4}}]
        self.assertEqual(app._shelter_site_object(gather, roster)["progress"], 64)
        self.assertIsNone(app._shelter_site_object(None))
        self.assertIsNone(app._shelter_site_object({"anchor": None}))
        self.assertIsNone(app._shelter_site_object({"anchor": [1]}))

    def test_attached_boat_object_beside_boat_villager(self):
        roster = [{"name": "Sailor", "id": "s", "zone": "village", "boat": True},
                  {"name": "Walker", "id": "w", "zone": "village"}]
        display = self._display(self._state(roster))
        objects = app._map_objects(roster, display)
        boats = [obj for obj in objects if obj["kind"] == "boat"]
        self.assertEqual(len(boats), 1)
        boat = boats[0]
        self.assertEqual(boat["owners"], ["Sailor"])
        self.assertTrue(boat["attached"])
        occupied = {(boat["x"] + dx, boat["y"] + dy)
                    for dx in range(boat["w"]) for dy in range(boat["h"])}
        self.assertNotIn(app.map_config.TOTEM_CELL, occupied)
        for entry in display:
            self.assertNotIn((entry["cell"]["x"], entry["cell"]["y"]), occupied)
        sailor = display[0]["cell"]
        nx = min(max(sailor["x"], boat["x"]), boat["x"] + boat["w"] - 1)
        ny = min(max(sailor["y"], boat["y"]), boat["y"] + boat["h"] - 1)
        self.assertEqual(max(abs(sailor["x"] - nx), abs(sailor["y"] - ny)), 1)

    def test_two_boat_villagers_get_distinct_footprints(self):
        roster = [{"name": "Sailor", "id": "s", "zone": "village", "boat": True},
                  {"name": "Captain", "id": "c", "zone": "village", "boat": True}]
        display = self._display(self._state(roster))
        boats = [obj for obj in app._map_objects(roster, display) if obj["kind"] == "boat"]
        self.assertEqual(len(boats), 2)
        cells = [{(b["x"] + dx, b["y"] + dy) for dx in range(b["w"]) for dy in range(b["h"])}
                 for b in boats]
        self.assertFalse(cells[0] & cells[1])

    def test_villager_without_boat_gets_no_attached_boat(self):
        roster = [{"name": "Walker", "id": "w", "zone": "village"}]
        display = self._display(self._state(roster))
        self.assertEqual([obj for obj in app._map_objects(roster, display)
                          if obj["kind"] == "boat"], [])

    def test_plotted_boat_asset_is_not_moved_or_duplicated(self):
        roster = [{"name": "Sailor", "id": "s", "zone": "village", "boat": True}]
        display = self._display(self._state(roster))
        assets = [{"id": 1, "kind": "boat", "x": 5, "y": 5, "rot": "", "w": 1, "h": 2}]
        boats = [obj for obj in app._map_objects(roster, display, assets) if obj["kind"] == "boat"]
        self.assertEqual(len(boats), 1)  # the attached one; the plotted asset stays an asset
        self.assertTrue(boats[0]["attached"])
        attached = {(boats[0]["x"] + dx, boats[0]["y"] + dy)
                    for dx in range(boats[0]["w"]) for dy in range(boats[0]["h"])}
        plotted = {(5 + dx, 5 + dy) for dx in range(1) for dy in range(2)}
        self.assertFalse(attached & plotted)

    def test_viewport_clamped_to_400_per_axis(self):
        self.assertEqual(app._clamp_viewport(-1000, -1000, 1000, 1000),
                         (-1000, -1000, -601, -601))
        self.assertEqual(app._clamp_viewport(10, 10, 5, 5), (5, 5, 10, 10))


if __name__ == "__main__":
    unittest.main()
