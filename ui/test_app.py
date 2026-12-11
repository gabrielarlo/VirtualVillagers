import unittest

from app import calendar, fts_query, parse_notes, slim_state, valid_command


class CalendarTest(unittest.TestCase):
    def test_day_one_is_summer_year_one(self):
        self.assertEqual(calendar(1), ("July", 1))

    def test_months_cycle_january_to_december(self):
        months = [calendar(day * 30 + 1)[0] for day in range(12)]
        self.assertEqual(months, ["July", "August", "September", "October", "November", "December",
                                  "January", "February", "March", "April", "May", "June"])

    def test_year_increments_after_360_days(self):
        self.assertEqual(calendar(360), ("June", 1))
        self.assertEqual(calendar(361), ("July", 2))

    def test_handles_missing_day(self):
        self.assertEqual(calendar(None), ("July", 1))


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

    def test_includes_recipes_and_pending(self):
        s = slim_state({"recipes": {"axe": {}}, "pending": {"recipe_food_sticks": {}}})
        self.assertEqual(s["recipes"], {"axe": {}})
        self.assertEqual(s["pending"], {"recipe_food_sticks": {}})

    def test_includes_materials(self):
        s = slim_state({"materials": {"forest": [["forest.wood", "wood"]]}})
        self.assertEqual(s["materials"], {"forest": [["forest.wood", "wood"]]})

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

    def test_clock_keeps_state_after_reset(self):
        state = {"day": 1, "clock": "06:00", "config": {"day_start_hour": 6, "day_end_hour": 18}}
        events = [{"day": 9, "clock": "05:15", "event": "command", "command": "reset"}]
        s = slim_state(state, events)
        self.assertEqual(s["clock"], "06:00")
        self.assertEqual(s["day"], 1)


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

    def test_rejects_unknown(self):
        self.assertFalse(valid_command("explode"))
        self.assertFalse(valid_command("approve:"))
        self.assertFalse(valid_command("reject"))


if __name__ == "__main__":
    unittest.main()
