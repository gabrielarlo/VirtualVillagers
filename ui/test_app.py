import unittest

from app import fts_query, slim_state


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


if __name__ == "__main__":
    unittest.main()
