# VirtualVillagers specs

Compact spec of the MVP. The engine owns every world rule; the brain only picks an action from the menu.

## Simulation
- Time in minutes. By design 1 virtual hour = 1 real minute. Day 06:00-18:00, night otherwise.
- Needs: hunger and thirst fall per hour; at zero they drain health. Exhaustion drains health too.
- Zones: village, forest, beach, coast. Walking minutes per zone pair come from config. Each zone has sub-places (see the Places spec).
- Resources: forest wood, wild food and sticks, coast fish, village crops, beach stones and shells. They regrow per day up to a cap.
- Death when health reaches zero.
- Raw food sickness: 3 consecutive raw foods (food, meat or fish) cause a mild sickness that slowly drains health and fades with time. A cooked meal resets the streak, and an active sickness does not stack, so it always heals. Rates live in `needs` (`raw_sick_after`, `raw_sickness_gain`, `sickness_recovery_per_hour`, `sickness_health_per_hour`). While sick, the heuristic routine rests during the day instead of working; night sleep and urgent hunger/thirst still take precedence, and resting does not speed recovery.
- Log units: durations are minutes (`min`); walk distance is meters (`m`, shown as `km` above 1000) and equals speed x minutes (walk 80 m/min, run 160 m/min).

## Actions
`drink`, `fill`, `boil`, `eat`, `sleep`, `nap`, `rest`, `chop`, `gather`, `collect`, `hunt`, `fish`, `farm`, `craft_axe`, `build_boat`, `build_shelter`, `craft`, `experiment`, `explore`, `go:<zone>`, `go:<place>`.
Each action has a duration and an energy delta, and some grant skill or strength gains. `HeuristicBrain` picks among them.

## Recipes
- `RECIPES` maps id -> name, kind (`craft` or `cook`), ingredients, and either an item output or equipment.
  Starters: `axe` (wood 2, sticks 2, stones 1), `boat` (10 wood), `cooked_fish` and `cooked_meat` (fish or meat + sticks -> meal), `shellfish_stew` (2 shells + fish -> 2 meal).
- Approved recipes are persisted in `state.json` (`recipes`); pending proposals are in `pending`.
- `craft_axe`, `build_boat` and `craft` consume their ingredients; `craft` takes the first affordable approved recipe.
- `collect` gathers the zone materials: sticks in the forest, stones and shells on the beach.
- `experiment` (village only) picks up to 3 distinct carried items: a known ingredient set is skipped, a new one becomes a pending proposal with id `recipe_<items>`.
- The dashboard lists approved recipes and proposals; Approve/Reject send `approve:<id>` / `reject:<id>` through the control channel.
- Derived proposals: any food item -> `cook` producing meal; stones + sticks -> stone axe; otherwise a generic `bundle`.
- `meal` is eaten before raw food and restores more hunger.

## Materials
- The sculpted materials are the collectable materials per zone: `materials` in `state.json`, starting from `ZONE_MATERIALS` (forest sticks; beach stones and shells).
- `explore` looks for a material in the current zone that is not yet approved, pending or dismissed. Any world resource `<zone>.<name>` is a candidate, so `world.json` can add materials without code changes; the resource suffix maps to the inventory item (`wild_food` and `crops` -> `food`).
- Each discovery becomes a pending proposal `material_<zone>_<name>` and appears on the dashboard like a recipe proposal.
- Approve adds it to the sculpted materials and `collect` can gather it; reject records the id in `dismissed` so it is not proposed again. `dismissed` and `materials` are persisted, and reset restores the baseline.
- Resources used by a harvest action (`wood`, wild food, fish, crops) are never material candidates, so `collect` does not compete with `chop`, `gather`, `fish` or `farm`. Each zone has dedicated material resources: fiber (forest), clay (beach), driftwood (coast), reeds (village).

## Skills
- XP with diminishing returns: level N needs 10*N^2 XP, max level 100.
- `SKILL_TREE`: skill -> (parent, parent level needed). Roots: foraging, fishing, hunting, farming, building, crafting, firemaking. Children: engineering (building 2), cooking (firemaking 1).
  `engineering` is a child of `building` (unlocks at building level 2); `cooking` is a child of `firemaking` (unlocks at firemaking level 1). New skills are added to the tree.
- A locked skill gains nothing. Repeatable sources: `chop`, `craft_axe`, `build_boat` also feed engineering.
- Notes left in the world seed +5 XP for unlocked skills, but only when the villager reaches the place where the note was written (see the Placed notes spec).
- The dashboard lists only skills whose level is above 0.

## Fire
- `make_fire` costs `fire.sticks` sticks (default 2) and 6 energy, lights a fire in the current zone that burns for `fire.minutes` (default 240), grants firemaking XP (`fire.skill_xp`), and refreshes an existing fire.
- A fire can be made in any place on land, but not at sea.
- Standing by a lit fire dries the villager (`fire.dry_per_hour`), suppresses rain wetting, and cancels the cold and wet energy drain; `conditions` stops reporting "cold".
- Cooking a recipe requires both a lit fire in the villager's zone and the cooking skill, and can happen in any zone; other crafting still needs the village.

## Persistence
- `state.json`: snapshot batched every `snapshot_every` actions (default 3), forced on death, config reload and shutdown. Resume replays at most that many actions.
- `events.jsonl`: append-only log, rotates at `log_max_bytes` (default 10 MB).
- `notes.txt`: one line per note, `[day N HH:MM · place] text`, written on level up and achievements; each note is read once by a villager who reaches its place.
- `memory.db`: SQLite FTS5 memory. Events are indexed, recalled by query, compacted per month after `retention_days`.

## Config
`world.json` is deep-merged over the defaults. Hot reload applies resources, needs, energy costs, walk minutes and day hours; `seed` and `weight_kg` only apply to a new world.

## Interface
- FastAPI app in `ui/`: `GET /api/world`, `GET /api/search?q=`, `POST /api/control/{pause|resume|reset|stop|approve:<id>|reject:<id>}`.
  The static dashboard polls every 2 s. `/api/world` also returns `notes`, the parsed `notes.txt` entries with their place, and the dashboard lists them in the Notes card, newest first.
- The dashboard header shows the village calendar: `year N · <Month> · day N HH:MM`.
  The calendar is a 360-day tropical year (12 months of 30 days) in `calendar()` (`village_time.py`, shared by the engine and the UI); day 1 is in July (summer) and the year counter starts at year 1.
- The dashboard grid fills the viewport and reflows: one column on phones, two columns from 640px, and from 1100px two large columns: the left one holds the villager card with memory search below it, the right one holds sky and the events log side by side, then controls, then world and recipes side by side.
- The events card lists only the current day's events, newest first, and scrolls inside a capped height instead of growing the page.
- The villager card shows the most recent action event (day, clock, detail) above the needs bars, taken from the newest event with an action; it is empty when no action happened since the last reset.
- The daemon consumes one command from `<out>/control` at the next action boundary.
- launchd service `com.virtualvillagers.village-daemon`; runtime in `~/Library/Application Support/VirtualVillagers/run`.

## Tests
- Engine: `python3 -m unittest`.
- UI: `docker compose exec ui python -m unittest test_app`.

## Not in this MVP
LLM brain, reproduction, multiple villagers, city building.

## Spec: Sky scene (T-000000)
- Type: FEAT
- Intent: Replace the placeholder sky with a layered three.js scene that follows the day/night cycle and the weather.
- Capabilities (what the project now has):
  - `#sky` renders four cycles from the clock: dawn (06-08), day (08-17), dusk (17-20), night (20-06). Each has its own gradient sky, a sun or a crescent moon, clouds, stars at night and sunset mountain silhouettes.
  - Weather layers: rain (falling streaks) and fog (drifting translucent puffs, tinted for night). The source is the engine's `state.weather` (`rain`, `fog` or `clear`), see the Climate spec; the sky no longer invents weather.
  - The scene is responsive: the orthographic camera follows the card aspect ratio, the composition scales with the view (16:9 is the reference), a ResizeObserver re-lays it out when the card resizes, and the renderer respects the device pixel ratio. The sky canvas fills the card's full height, so it grows with a tall villager card in the same grid row (it has a 16:9 minimum, not a fixed height).
  - Without WebGL the dashboard still runs: the sky is skipped and polling continues.
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - Follow gates in §5 for this feature; verify in a real browser at 390x844 and 1200x900.
  - Source: T-000000

## Spec: Ambient temperature (T-000000)
- Type: FEAT
- Intent: Temperature is a live world value and the current temperature is visible in the dashboard.
- Capabilities (what the project now has):
  - The engine owns the rule: `temperature_c` is a tropical island curve: a seasonal mean that follows the calendar month (25.5 C in January up to 28.5 C in July) plus a 4 C diurnal swing, warmest at 14:00, coolest at 02:00. It is written in every action event and in `state.json`.
  - `GET /api/world` returns `state.temperature`, taken from the newest event that carries one, falling back to the snapshot.
  - The dashboard header shows the temperature (one decimal, e.g. `27.4°C`) next to the clock and the day/night chip, and hides it when the value is missing.
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - Assumed model: nothing temperature-related existed before this spec; the diurnal curve is the chosen default and can later be replaced by a config value. Weather and temperature are independent (see the Climate spec).
  - Follow gates in §5 for this feature; verify as in §2.
  - Source: T-000000

## Spec: Climate effects (T-000000)
- Type: FEAT
- Intent: Weather and temperature are real world rules that affect the villager, not only display values.
- Capabilities (what the project now has):
  - Weather is engine-owned and deterministic: `weather_at(day, hour)` returns `rain`, `fog` or `clear` per 3-hour block (hash of day and block) with a rain chance that follows the season (35% in the May-October wet months, 20% otherwise); the `weather` property delegates to it. It is written in every action event and in `state.json`, and the sky renders it.
  - Heat: when `temperature_c >= climate.heat_c` (29 C), thirst drains `heat_thirst_multiplier` (1.5) times faster.
  - Cold: when `temperature_c <= climate.cold_c` (24 C), the villager loses `cold_energy_per_hour` (1.0) energy per hour.
  - Rain and fog: walking takes `rain_walk_multiplier` (1.5) or `fog_walk_multiplier` (1.25) times longer, and the energy cost follows the longer duration. The logged `distance` stays the true route distance (base walk minutes times speed), not the slowed duration.
  - All six values live in the `climate` block of the config and can be overridden from `world.json`.
  - Known limit: effects sample the temperature at the start of each advance, so they are accurate for action-sized steps, not one giant multi-day advance.
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - Weather and temperature are independent: weather does not change the temperature.
  - The calendar is shared: `month_of(day)` and the dashboard's month name both come from `village_time.py` (360-day year, 30-day months, day 1 in July); `WET_MONTHS` is May-October.
  - Follow gates in §5 for this feature; verify as in §2.
  - Source: T-000000

## Spec: Achievements and highlights (T-000007)
- Type: FEAT
- Intent: The villager earns achievements from what actually happens in the world, and both highlights and achievements are visible in the dashboard.
- Capabilities (what the project now has):
  - `achievement` (latest, `"Name: description"`) and `achievements` (history, capped at 20 names) live on the villager and persist in `state.json`.
  - `ACHIEVEMENTS` in `villager.py` maps a name to a description and a predicate over the simulation: Axe in hand, Seafarer, Cook, Angler, Hunter, Strong, Skilled, Survivor, Inventor, Explorer. Cook fires only after a meal is actually cooked (`meals_cooked`), not merely from having a meal.
  - `_check_achievements()` runs after every action and after an approve/reject command; each achievement unlocks once, sets the current achievement, appends a highlight, writes an `achievement` event to `events.jsonl`/memory and a note to `notes.txt`.
  - Reset clears achievements together with highlights.
  - The dashboard shows the latest achievement and the achievement history, next to the highlights, as small pills (chips) instead of bullet lists.
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - To add an achievement, add one entry to `ACHIEVEMENTS`; no other code changes are needed.
  - Follow gates in §5 for this feature; verify as in §2.
  - Source: T-000007

## Spec: Add current day & day/night indicator (T-000000)
- Type: FEAT
- Intent: Add an indicator for the current day, just like the current weather, also, if it is day or night.
- Capabilities (what the project now has):
  - UI shows current day number and clock (already exists) plus a day/night indicator
  - Indicator reflects state.is_night from /api/world (day vs night)
  - Indicator updates on every poll
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - Follow gates in §5 for this feature; verify as in §2.
  - Source: T-000000

## Spec: Shelter (T-000000)
- Type: FEAT
- Intent: The villager can build and upgrade a shelter; sleeping in it restores more energy, and better shelters need skills or discovered materials.
- Capabilities (what the project now has):
  - `Villager.shelter` holds the current tier id (or `None`), persisted in `state.json`; old saves load with no shelter.
  - Tiers in order (`SHELTERS`): `tent` (sticks 8, stones 2; 35 energy/h), `cabin` (wood 10, sticks 4; 45/h, needs building level 1), `cottage` (wood 16, clay 4; 55/h, needs building level 2). Clay must be discovered with `explore` and approved before `collect` can gather it.
  - `build_shelter` (village only) builds or upgrades only the next tier in order, never skipping one; it consumes the ingredients, grants building/engineering XP, and rests when the tier is locked or unaffordable.
  - Sleep energy per hour is `energy.sleep_shelter_hour[tier]` inside the shelter, falling back to `energy.sleep_hour` (25) without a shelter or outside it; both are config values.
  - The dashboard's villager card shows a shelter chip: the current tier id, or `no shelter` when the villager has none.
  - `HeuristicBrain` builds when the next tier is unlocked and affordable, gathers or explores the missing ingredient otherwise, and falls back to normal work when a material was rejected.
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - Follow gates in §5 for this feature; verify as in §2.
  - Source: T-000000

## Spec: Places (T-000000)
- Type: FEAT
- Intent: The villager's position is specific inside a zone (in the village: the square or the shelter; on the coast: the shore or at sea), and the place decides what is reachable and what protects them.
- Capabilities (what the project now has):
  - `PLACES` maps each zone to ordered sub-places, the first being the default: village `square`/`shelter`, forest `clearing`/`trail`, beach `sand`/`waterline`, coast `shore`/`sea`. `Villager.place` persists in `state.json`; old saves and direct zone changes fall back to the zone's default (`Simulation.place`).
  - `go:<place>` moves `PLACE_WALK_MINUTES` (5) inside the zone; `go:<zone>` walks as before and lands at the zone's default place. `shelter` needs a built shelter and `sea` needs the boat (`PLACE_REQUIRES`).
  - A resource entry can carry a `place` (`_here`): the well, crops and reeds are at the square, the rainwater barrel inside the shelter, wood, wild food, sticks and fiber in the clearing, the stream on the trail, stones on the sand, shells and clay at the waterline, fish at sea, driftwood and sea water on the shore. Harvesting, water sources and material discovery only see resources reachable from the current place.
  - Shelter cover (rain wetness multiplier, sleep energy) applies only inside the shelter. A fire warms only at the place where it was lit (`Villager.fire_place`); a fire from an old save covers its whole zone. A fire cannot be lit at sea.
  - Actions route to their place: chop and gather in the clearing, hunt on the trail, fish at sea, farm and crafting at the square, sleep goes inside the shelter when the villager is in the village. The dashboard chip shows `zone · place`, and events carry `place`.
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - Place ids and requirements live in `PLACES` / `PLACE_REQUIRES` at the top of `villager.py`; resources declare their place in the `resources` config.
  - Follow gates in §5 for this feature; verify as in §2.
  - Source: T-000000

## Spec: Villager condition (T-000000)
- Type: FEAT
- Intent: The villager has a visible condition (sick, cold, wet or dry) that follows the world and affects their performance, not just a label.
- Capabilities (what the project now has):
  - `Villager.wetness` (0-100) is engine state and persists in `state.json`; old saves load at 0.
  - In `_advance`, rain raises wetness by `climate.rain_wet_per_hour` (40) per hour scaled by the shelter: no shelter 1.0, `tent` 0.8, `cabin` 0.6, `cottage` 0.4 (`climate.shelter_wet_multiplier`). The shelter multiplier only applies inside the shelter, where it stands. Any other weather dries it by `climate.dry_per_hour` (30) per hour. The interval is walked block by block, so an action that spans a weather change gets both. Shelter reduces wetting but never prevents it, so a tent or cabin still leaves the villager wet in rain.
  - `Simulation.conditions()` returns the ordered states: `sick` when `sickness > 0`; `cold` when `temperature_c <= climate.cold_c` or wetness is at least `WET_THRESHOLD` (50, a soaked villager feels cold even on a warm day); then `wet` when soaked, rained on (rain and not by a fire) or damp (wetness > 0), else `dry`. So rain never reads dry, and a villager stays wet while drying after the rain.
  - Effects: while soaked (`WET_THRESHOLD`) the villager loses `climate.wet_energy_per_hour` (2) energy per hour and walking takes `climate.wet_walk_multiplier` (1.25) longer; cold temperature already drains energy; sickness already drains health and makes `HeuristicBrain` rest during the day.
  - `wetness` and `conditions` are written in every action event and `conditions` in `state.json`; the dashboard shows them as chips in the villager card.
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - Rates and multipliers live in the `climate` block of the config and can be overridden from `world.json`.
  - Follow gates in §5 for this feature; verify as in §2.
  - Source: T-000000

## Spec: Water sources and consequences (T-000000)
- Type: FEAT
- Intent: The villager drinks from real water sources, and bad water has consequences until it is purified.
- Capabilities (what the project now has):
  - Sources are world resources (`WATER_SOURCES`): `village.well` (clean), `village.rainwater` (clean, filled by rain), `forest.stream` (raw) and `coast.sea` (salt). They hold stock, deplete when drunk or carried and regrow per day; the sea is effectively endless but still depletes and regrows. A source is used only from its place (see the Places spec).
  - `drink`: carried `clean_water` first (safe, full thirst), then `water` (full thirst but sickness), then `salt_water` (partial thirst, health loss and sickness); otherwise the first source in the zone. Clean sources restore thirst fully and safely; raw stream water restores fully but can make the villager sick; sea water gives only `water.sea_thirst` and costs `water.sea_health`.
  - `fill` carries up to `water.carry_amount` from the source in the zone: clean sources -> `clean_water`, stream -> `water`, sea -> `salt_water`.
  - `boil` (needs a lit fire and `water.boil_sticks` sticks) turns one `water` or `salt_water` into `clean_water`, so sea water is distilled before drinking.
  - Dehydration: thirst 0 shows the `dehydrated` condition and keeps draining health at `needs.thirst_health_per_hour`.
  - Rain tops up `village.rainwater` by `water.rain_capture_per_hour` per hour while it rains; its `regrow_per_day` is 0 so it is not filled twice.
  - Water resources are never offered as materials by `explore`.
  - Rates live in the `water` block of the config and source stock in `resources`; both can be overridden from `world.json`. The dashboard shows the sources in the resources card.
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - `WATER_SOURCES`, `WATER_RESOURCES` and `WATER_ITEM` at the top of `villager.py` are the single source of truth for source zones, kinds and carried items.
  - Follow gates in §5 for this feature; verify as in §2.
  - Source: T-000000

## Spec: Placed notes (T-000000)
- Type: FEAT
- Intent: A note records where the villager left it, another villager can only discover it by reaching that place, and the dashboard shows every note with its place.
- Capabilities (what the project now has):
  - Each `notes.txt` line is `[day N HH:MM · place] text` (`NOTE_LINE` / `parse_note` in `villager.py`). The place is the villager's specific place (`Simulation.note_place`), e.g. `shelter`, `sea`, `clearing`.
  - Access is place-scoped (`Simulation.note_accessible`): a note is read only at the place it records; a note with a zone name (`village`, `forest`, `beach`, `coast`) is read anywhere in that zone (old notes), and a legacy `boat` note only at the coast with the boat.
  - `_discover_notes()` runs at spawn, on reset and after every action. Each note is read once per villager (`discovered_notes`, persisted in `state.json`) and seeds +5 XP for the unlocked skills it mentions, exactly like the old spawn read.
  - Lines without a place (notes from before this feature) count as village notes, so they are still read at spawn.
  - `GET /api/world` returns `notes`, the parsed entries (`day`, `clock`, `place`, `text`), and the dashboard's Notes card lists them newest first with a place chip such as `on the boat` or `at the shelter`.
- For onboarding agents:
  - Read this entry + §1-6 above before planning.
  - The note parser is duplicated in `ui/app.py` on purpose, like `fts_query`: the UI image does not ship the engine.
  - Follow gates in §5 for this feature; verify in a real browser at 390x844 and 1200x900.
  - Source: T-000000


