import unittest

from map_config import (ASSETS, BOAT_TERRAINS, PLACE_CELLS, PLACE_TEMPLATE, SEED_MAX, SEED_MIN, TERRAIN,
                        TOTEM_CELL, WALK_SPEED_CELLS_PER_MIN, ZONE_TEMPLATES,
                        _zone_roll, can_enter, effective_terrain,
                        find_display_cell, footprint, is_habitable, shelter_capacity,
                        shelter_footprint,
                        speed_factor, spiral_cells, walk_minutes)


class TerrainTest(unittest.TestCase):
    def test_can_enter_walkable(self):
        for terrain in ("land", "sand", "beach", "dirt", "fresh_water"):
            self.assertTrue(can_enter(terrain), terrain)
            self.assertTrue(can_enter(terrain, has_boat=True), terrain)

    def test_can_enter_needs_boat(self):
        for terrain in ("sea", "river"):
            self.assertFalse(can_enter(terrain), terrain)
            self.assertTrue(can_enter(terrain, has_boat=True), terrain)

    def test_can_enter_blocked_and_unknown(self):
        self.assertFalse(can_enter("tree"))
        self.assertFalse(can_enter("tree", has_boat=True))
        self.assertFalse(can_enter("lava"))

    def test_unplotted_defaults_to_sea(self):
        self.assertEqual(effective_terrain(None), "sea")
        self.assertFalse(can_enter(None))
        self.assertTrue(can_enter(None, has_boat=True))

    def test_speed_factors(self):
        self.assertEqual(speed_factor("land"), 1.0)
        self.assertEqual(speed_factor("sand"), 0.8)
        self.assertEqual(speed_factor("beach"), 0.8)
        self.assertEqual(speed_factor("dirt"), 0.9)
        self.assertEqual(speed_factor("fresh_water"), 0.6)
        self.assertEqual(speed_factor("sea"), 0)
        self.assertEqual(speed_factor("river"), 0)
        self.assertEqual(speed_factor("tree"), 0)
        self.assertEqual(speed_factor(None), 0)

    def test_is_habitable(self):
        for terrain in ("land", "sand", "beach", "dirt", "fresh_water"):
            self.assertTrue(is_habitable(terrain), terrain)
            self.assertTrue(TERRAIN[terrain]["habitable"], terrain)
        for terrain in ("sea", "river", "tree", None, "lava"):
            self.assertFalse(is_habitable(terrain), terrain)

    def test_boat_terrains(self):
        self.assertEqual(BOAT_TERRAINS, {"beach", "fresh_water", "river", "sea"})
        for name in BOAT_TERRAINS:
            self.assertIn(name, TERRAIN)
        for name in ("land", "sand", "tree"):
            self.assertNotIn(name, BOAT_TERRAINS)

    def test_terrain_table_consistent(self):
        for name, info in TERRAIN.items():
            self.assertIn("color", info, name)
            self.assertIn("speed", info, name)
            if not info.get("walkable") and not info.get("needs_boat"):
                self.assertEqual(info["speed"], 0, name)


class ZoneTemplateTest(unittest.TestCase):
    def test_templates_consistent(self):
        self.assertEqual(set(ZONE_TEMPLATES),
                         {"village", "farm", "no_build", "trail", "clearing", "forest", "mining", "beach", "water"})
        for name, tpl in ZONE_TEMPLATES.items():
            self.assertTrue(tpl["terrain"] is None or tpl["terrain"] in TERRAIN, name)
            if name in ("village", "farm", "no_build"):
                self.assertEqual(tpl["resources"], [])
            else:
                self.assertTrue(tpl["resources"], name)
            self.assertIn("label", tpl, name)
            self.assertIn("color", tpl, name)
        self.assertTrue(ZONE_TEMPLATES["mining"]["hidden"])
        self.assertEqual(ZONE_TEMPLATES["forest"]["terrain"], "tree")
        self.assertIsNone(ZONE_TEMPLATES["mining"]["terrain"])
        village = ZONE_TEMPLATES["village"]
        self.assertEqual(village["label"], "Village")
        self.assertEqual(village["color"], "#a4643a")
        self.assertIsNone(village["terrain"])
        self.assertEqual(village["density"], 0)
        self.assertEqual(village["resource_density"], 0)
        self.assertEqual(ZONE_TEMPLATES["trail"]["label"], "Trail")
        self.assertEqual(ZONE_TEMPLATES["trail"]["color"], "#c9a46a")
        self.assertEqual(ZONE_TEMPLATES["trail"]["terrain"], "dirt")
        self.assertEqual(ZONE_TEMPLATES["trail"]["resources"], ["wild_food"])
        self.assertEqual(ZONE_TEMPLATES["clearing"]["label"], "Clearing")
        self.assertIsNone(ZONE_TEMPLATES["clearing"]["terrain"])
        self.assertEqual(ZONE_TEMPLATES["clearing"]["resources"], ["wild_food"])
        self.assertEqual(ZONE_TEMPLATES["farm"]["label"], "Farm")
        self.assertIsNone(ZONE_TEMPLATES["farm"]["terrain"])
        self.assertEqual(ZONE_TEMPLATES["farm"]["resources"], [])

    def test_place_template_targets_known_cells_and_zones(self):
        for place, template in PLACE_TEMPLATE.items():
            self.assertIn(place, PLACE_CELLS)
            self.assertIn(template, ZONE_TEMPLATES)

    def test_zone_template_densities_valid(self):
        self.assertEqual(
            {name: tpl["density"] for name, tpl in ZONE_TEMPLATES.items()},
            {"village": 0, "farm": 0, "no_build": 0, "trail": 0.30, "clearing": 0.50,
             "forest": 0.35, "mining": 0.20, "beach": 0.70, "water": 0.60})
        for name, tpl in ZONE_TEMPLATES.items():
            if name in ("village", "farm", "no_build"):
                self.assertEqual(tpl["density"], 0, name)
                self.assertEqual(tpl.get("resource_density", 1.0), 0, name)
            else:
                self.assertTrue(0 < tpl["density"] <= 1, name)
                self.assertTrue(0 < tpl.get("resource_density", 1.0) <= 1, name)
        self.assertEqual(ZONE_TEMPLATES["forest"]["resource_density"], 0.6)
        self.assertEqual(ZONE_TEMPLATES["trail"]["resource_density"], 1.0)

    def test_zone_roll_deterministic_in_range(self):
        for template in ZONE_TEMPLATES:
            for x, y in ((0, 0), (5, 5), (-12, 30)):
                roll = _zone_roll(template, x, y)
                self.assertEqual(roll, _zone_roll(template, x, y))
                self.assertTrue(0.0 <= roll < 1.0, (template, x, y, roll))
                self.assertNotEqual(roll, _zone_roll(template, x, y, "resource"))

    def test_well_asset_2x2(self):
        self.assertEqual(ASSETS["well"]["w"], 2)
        self.assertEqual(ASSETS["well"]["h"], 2)
        self.assertIn("label", ASSETS["well"])
        self.assertIn("color", ASSETS["well"])

    def test_cottage_asset_is_2x2_shelter(self):
        self.assertEqual(footprint("cottage"), (2, 2))
        self.assertEqual(footprint("cottage", "h"), (2, 2))
        self.assertEqual(ASSETS["cottage"]["label"], "Cottage")
        self.assertEqual(ASSETS["cottage"]["color"], "#b06a3b")
        self.assertTrue(ASSETS["cottage"].get("shelter"))
        self.assertFalse(ASSETS["cottage"].get("rotatable"))

    def test_camping_tent_asset_is_1x2_not_rotatable(self):
        self.assertEqual(footprint("camping_tent"), (1, 2))
        self.assertEqual(footprint("camping_tent", "h"), (1, 2))
        self.assertFalse(ASSETS["camping_tent"].get("rotatable"))
        self.assertEqual(ASSETS["camping_tent"]["label"], "Camping tent")
        self.assertEqual(ASSETS["camping_tent"]["color"], "#c98d5a")
        self.assertNotIn("shelter", ASSETS)  # the old 1x1 asset is gone

    def test_footprint_rotation(self):
        self.assertEqual(footprint("well"), (2, 2))
        self.assertEqual(footprint("well", "h"), (2, 2))
        self.assertEqual(footprint("boat"), (1, 2))
        self.assertEqual(footprint("boat", "h"), (2, 1))
        self.assertEqual(footprint("boat", "horizontal"), (2, 1))
        self.assertEqual(footprint("unknown"), (1, 1))

    def test_shelter_footprints_and_rotation(self):
        self.assertEqual(shelter_footprint("bush_tent"), (1, 2))
        self.assertEqual(shelter_footprint("tent"), (1, 2))
        self.assertEqual(shelter_footprint("driftwood_hut"), (2, 2))
        self.assertEqual(shelter_footprint("cabin"), (3, 2))
        self.assertEqual(shelter_footprint("cottage"), (3, 3))
        self.assertEqual(shelter_footprint("cabin", "h"), (2, 3))
        self.assertEqual(shelter_footprint("cabin", "horizontal"), (2, 3))
        self.assertEqual(shelter_footprint("unknown"), (1, 2))

    def test_shelter_capacity_is_half_the_footprint(self):
        self.assertEqual(shelter_capacity("bush_tent"), 1)   # 1x2
        self.assertEqual(shelter_capacity("tent"), 1)        # 1x2
        self.assertEqual(shelter_capacity("driftwood_hut"), 2)  # 2x2
        self.assertEqual(shelter_capacity("cabin"), 3)       # 3x2
        self.assertEqual(shelter_capacity("cottage"), 4)     # 3x3
        self.assertEqual(shelter_capacity("unknown"), 1)     # 1x2 default
        self.assertTrue(ASSETS["boat"]["rotatable"])
        self.assertFalse(ASSETS["well"].get("rotatable"))

    def test_walk_minutes_distance(self):
        self.assertEqual(WALK_SPEED_CELLS_PER_MIN, 20.0)
        # square (0,0) -> shelter (3,3): 4.24 cells / 20 = 1 min
        self.assertEqual(walk_minutes((0, 0), (3, 3)), 1)
        # square -> cave (-45,40): 60.2 / 20 = 4 min
        self.assertEqual(walk_minutes((0, 0), (-45, 40)), 4)
        self.assertEqual(walk_minutes((1, 1), (1, 1)), 1)  # floor
        self.assertEqual(walk_minutes((0, 0), (3, 3), factor=0.5), 1)
        self.assertEqual(walk_minutes((0, 0), (3, 3), factor=0), 1)  # invalid factor guards to 1.0


class PlaceCellsTest(unittest.TestCase):
    def test_all_places_inside_seed(self):
        for place, (x, y) in PLACE_CELLS.items():
            self.assertGreaterEqual(x, SEED_MIN, place)
            self.assertLessEqual(x, SEED_MAX, place)
            self.assertGreaterEqual(y, SEED_MIN, place)
            self.assertLessEqual(y, SEED_MAX, place)
            self.assertIsInstance(x, int, place)
            self.assertIsInstance(y, int, place)

    def test_square_is_totem_and_clearing_cell(self):
        self.assertEqual(PLACE_CELLS["square"], TOTEM_CELL)
        self.assertEqual(TOTEM_CELL, (0, 0))
        self.assertEqual(PLACE_CELLS["clearing"], (-30, 25))


class SpiralTest(unittest.TestCase):
    def test_spiral_is_deterministic_unique_and_centred(self):
        cells = list(spiral_cells(0, 0, 3))
        self.assertEqual(cells[0], (0, 0))
        self.assertEqual(len(cells), len(set(cells)))
        self.assertEqual(len(cells), 7 * 7)
        self.assertEqual(cells, list(spiral_cells(0, 0, 3)))


class FindDisplayCellTest(unittest.TestCase):
    def test_never_totem_and_never_occupied(self):
        occupied = {(0, 1), (1, 0), (1, 1), (-1, 0), (0, -1)}
        cell = find_display_cell(0, 0, occupied, lambda c: True)
        self.assertNotEqual(cell, TOTEM_CELL)
        self.assertNotIn(cell, occupied)

    def test_prefers_walkable_over_blocked(self):
        def walkable_at(cell):
            return cell != (5, 5)  # the place cell itself is blocked
        cell = find_display_cell(5, 5, set(), walkable_at)
        self.assertNotEqual(cell, (5, 5))
        self.assertTrue(walkable_at(cell))

    def test_total_when_place_and_neighbours_blocked(self):
        def walkable_at(cell):
            return abs(cell[0] - 5) + abs(cell[1] - 5) > 2
        cell = find_display_cell(5, 5, set(), walkable_at)
        self.assertTrue(walkable_at(cell))

    def test_fallback_when_nearby_all_occupied(self):
        occupied = {(x, y) for x in range(-2, 3) for y in range(-2, 3)}
        cell = find_display_cell(0, 0, occupied, lambda c: True)
        self.assertNotEqual(cell, TOTEM_CELL)
        self.assertNotIn(cell, occupied)

    def test_fallback_when_walkable_square_fully_occupied(self):
        # Every cell within radius 3 of the origin is occupied or blocked,
        # so pass 1 finds nothing there; the result must still be free.
        occupied = {(x, y) for x in range(-3, 4) for y in range(-3, 4)}
        cell = find_display_cell(0, 0, occupied, lambda c: c not in occupied)
        self.assertNotIn(cell, occupied)
        self.assertNotEqual(cell, TOTEM_CELL)

    def test_prefers_dry_land_when_nothing_walkable(self):
        # Nothing walkable, and the first free spiral cell is open sea: with a
        # land check the villager must land on the nearest dry cell instead.
        dry = (4, 5)
        cell = find_display_cell(5, 5, set(), lambda c: False, lambda c: c == dry)
        self.assertEqual(cell, dry)

    def test_without_land_check_falls_back_to_any_free_cell(self):
        # Same setup without land_at: the old behaviour (first free cell) stays.
        cell = find_display_cell(5, 5, set(), lambda c: False)
        self.assertEqual(cell, (5, 5))


if __name__ == "__main__":
    unittest.main()
