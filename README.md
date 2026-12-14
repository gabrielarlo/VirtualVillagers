# VirtualVillagers

MVP of the village survival simulation: one Villager in a seeded world.

The engine owns every world rule (time, resources, needs, skills, actions).
The brain only picks an action from the menu. `HeuristicBrain` is a stand-in for
the small LLM, so this runs without a model server.

## Run

```sh
python3 villager.py --out run              # runs until stopped, Ctrl-C to save and exit
python3 villager.py --out run --pace 0     # same, as fast as the machine allows
python3 villager.py --out run --days 2     # optional limit, for a short demo
python3 villager.py --out run --reset      # ignore saved state and start a new world
```

It is long running: `state.json` is saved every `snapshot_every` actions (default 3, tunable),
plus on death, config reload and shutdown, so if the process stops (Ctrl-C, crash, reboot,
power loss) the next start with the same `--out` continues from the last saved action and
replays at most those few actions. `--reset` starts over.

Pacing: `--pace` is real seconds per virtual minute, default 1, which is the design's
1 virtual hour = 1 real minute. `--pace 0` disables pacing.

Outputs in `run/`:

- `events.jsonl`: append-only log of every action, rotates to `events.jsonl.1` at `log_max_bytes` (default 10 MB, tunable in the config)
- `state.json`: snapshot, batched every `snapshot_every` actions (default 3) and forced on death, reload and shutdown
- `notes.txt`: notes the Villager writes when a skill levels up or an achievement unlocks, each tagged with the place it was left (`[day N HH:MM · place] text`)

## Footprint

Measured on this machine over 5 virtual days (79 actions):

- memory: about 21 MB resident
- CPU: 0.02 s user for 5 days of simulation, then it sleeps between actions at `--pace 1`
- log: about 200 bytes per action, 16 actions per virtual day, so about 0.3 MB per real day at normal pace
- with the 10 MB cap and one rotated file, the log stays under about 20 MB

## Live world tuning

While the daemon runs, edit `world.json` and save. At the next action the engine
notices the file changed and applies it, logging a `config_reload` event:

- applied live: resource caps and regrowth, needs, energy costs, walk minutes, day hours
- only for a new world: `seed`, `weight_kg` (use `--reset`)

## Launchd service

The LaunchAgent runs the village daemon for the logged-in user, starts it at login
(after a reboot), and restarts it if it crashes. It does not restart after a clean end,
for example when the Villager dies.

The runtime lives on local disk at `~/Library/Application Support/VirtualVillagers/run`,
because launchd cannot exec or write under `/Volumes/PANDORA` (macOS volume permission).
The daemon still reads `world.json` from the project, so live tuning works.

```sh
./service/install.sh    # copy wrapper + plist, load and start
```

`service/village-daemon` is the wrapper launchd points at: a descriptively named
executable script instead of a bare `python3`.

## Control the running service

There is no command channel into the daemon; commands are launchd operations plus
the state files. The label and runtime paths:

```sh
LABEL=com.virtualvillagers.village-daemon
RUNTIME="$HOME/Library/Application Support/VirtualVillagers"
```

```sh
# check status
launchctl print gui/$(id -u)/$LABEL | grep -E "state|pid"

# stop (also stops restarts until loaded again)
launchctl bootout gui/$(id -u)/$LABEL

# start again
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/$LABEL.plist

# restart, for example after editing villager.py or the wrapper
launchctl kickstart -k gui/$(id -u)/$LABEL

# send a command to the running daemon (the file is consumed once)
echo pause  > "$RUNTIME/run/control"
echo resume > "$RUNTIME/run/control"
echo reset  > "$RUNTIME/run/control"
echo stop   > "$RUNTIME/run/control"

# hard reset: stop, delete saved state (and optionally the old log), start
launchctl bootout gui/$(id -u)/$LABEL
rm -f "$RUNTIME/run/state.json" "$RUNTIME/run/events.jsonl"
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/$LABEL.plist

# live tune: edit and save, applied at the next action
$EDITOR /Volumes/PANDORA/PROJECTS/VirtualVillagers/world.json

# inspect
cat "$RUNTIME/run/state.json"
tail -f "$RUNTIME/run/daemon.out.log" "$RUNTIME/run/daemon.err.log"
```

Control commands:

- `pause` / `resume`: stop and restart the simulation, the process stays loaded
- `reset`: starts a new world in place (new Villager, day 1), notes are kept
- `stop`: exits the daemon cleanly, launchd does not restart it
- commands are read at the next action boundary, so they apply within about one real minute

Notes:

- `--reset` is a CLI flag for a fresh start; the running daemon uses the `reset` control command.
- If the Villager died, the daemon has exited cleanly. Start it again before sending `reset`.
- Removing the service entirely: `launchctl bootout gui/$(id -u)/$LABEL` then
  `rm ~/Library/LaunchAgents/$LABEL.plist`.

## Dashboard UI

```sh
docker compose up --build -d
docker compose exec ui python -m unittest test_app   # UI tests
```

Open `http://localhost:8090` (house style would be `http://ui.virtualvillagers.orb.local:8000`,
but on this machine that name currently resolves to a stale address and does not answer).
The UI mounts the daemon runtime directory at `/data`: it shows the Villager card (skills, inventory, highlights, achievements, conditions and the specific `zone · place`), the sky following clock and weather, the village calendar, the day's event feed, world resources, notes, recipes/proposals and a memory search, and sends pause / resume / reset / stop plus recipe approve/reject.
Skills are listed only once they reach a level, so a fresh Villager starts with an empty skills list.

## Test

```sh
python3 -m unittest -v
```

## In this MVP

- Virtual time in minutes, day and night, 1 virtual hour = 1 real minute by design
- Long running with resume: state, resources and RNG are saved and reloaded after any interruption
- One Villager with health, energy, hunger, thirst, age, weight and strength
- Zones: village, forest, beach, coast, each with specific sub-places (village square/shelter, forest clearing/trail, beach sand/waterline, coast shore/sea), with walking time and zone-specific actions
- Actions with durations: drink, fill, boil, eat, sleep, nap, rest, chop, gather, collect, hunt, fish, farm, craft axe, build boat, build shelter, craft, experiment, explore, move (`go:<zone>` / `go:<place>`)
- Weather (rain, fog, clear per 3-hour block, wetter in the rainy season) and a live temperature, driving wetness, walking speed and thirst
- Villager conditions (sick, cold, wet, dry, dehydrated) from wetness, temperature, sickness and thirst, shown as chips and affecting energy and walking
- Water sources per place (well, rain barrel, stream, sea), carried water, and the consequences of drinking untreated or salt water
- Fire (warmth and drying, cooking), shelters (tent, cabin, cottage) with a sleep bonus only inside, and place-bound resources
- Recipes and materials: discover new ingredients by exploring, approve them from the dashboard, then craft or cook them
- Actions and skills are learned too: the brain only uses approved actions, and a child skill gains XP only after approval; both are discovered by exploring or experimenting and approved from the dashboard
- Seeded world with regrowing resources, tunable through `world.json` and hot-reloaded while running
- Skills with XP and diminishing returns, max level 100, arranged as a tree: base skills are roots and higher skills unlock from them (`engineering` needs `building` level 2, `cooking` needs `firemaking` level 1), so the set can grow as the village becomes a city
- Notes written on level up and achievements, read only where they were left: at the specific place they record, or anywhere in the zone for older zone-tagged notes
- Compacted memory: last 20 highlights in `state.json`
- Death when health reaches zero

## Not in this MVP

- LLM brain (Granite or Ollama adapter), this is the next step
- Reproduction, babies, teaching, second Villager
- Notes as a full inheritance channel, workbench, cart
