# VirtualVillagers specs

Compact spec of the MVP. The engine owns every world rule; the brain only picks an action from the menu.

## Simulation
- Time in minutes. By design 1 virtual hour = 1 real minute. Day 06:00-18:00, night otherwise.
- Needs: hunger and thirst fall per hour; at zero they drain health. Exhaustion drains health too.
- Zones: village, forest, beach, coast. Walking minutes per zone pair come from config.
- Resources: forest wood and wild food, coast fish, village crops. They regrow per day up to a cap.
- Death when health reaches zero.

## Actions
`drink`, `eat`, `sleep`, `nap`, `rest`, `chop`, `gather`, `hunt`, `fish`, `farm`, `craft_axe`, `build_boat`, `go:<zone>`.
Each action has a duration and an energy delta, and some grant skill or strength gains. `HeuristicBrain` picks among them.

## Skills
- XP with diminishing returns: level N needs 10*N^2 XP, max level 100.
- `SKILL_TREE`: skill -> (parent, parent level needed). Roots: foraging, fishing, hunting, farming, building.
  `engineering` is a child of `building` (unlocks at building level 2). New skills are added to the tree.
- A locked skill gains nothing. Repeatable sources: `chop`, `craft_axe`, `build_boat` also feed engineering.
- Notes left in the world seed +5 XP for unlocked skills at spawn.
- The dashboard lists only skills whose level is above 0.

## Persistence
- `state.json`: snapshot batched every `snapshot_every` actions (default 3), forced on death, config reload and shutdown. Resume replays at most that many actions.
- `events.jsonl`: append-only log, rotates at `log_max_bytes` (default 10 MB).
- `notes.txt`: written on level up and read at spawn.
- `memory.db`: SQLite FTS5 memory. Events are indexed, recalled by query, compacted per month after `retention_days`.

## Config
`world.json` is deep-merged over the defaults. Hot reload applies resources, needs, energy costs, walk minutes and day hours; `seed` and `weight_kg` only apply to a new world.

## Interface
- FastAPI app in `ui/`: `GET /api/world`, `GET /api/search?q=`, `POST /api/control/{pause|resume|reset|stop}`.
  The static dashboard polls every 2 s.
- The daemon consumes one command from `<out>/control` at the next action boundary.
- launchd service `com.virtualvillagers.village-daemon`; runtime in `~/Library/Application Support/VirtualVillagers/run`.

## Tests
- Engine: `python3 -m unittest`.
- UI: `docker compose exec ui python -m unittest test_app`.

## Not in this MVP
LLM brain, reproduction, multiple villagers, city building, weather.
