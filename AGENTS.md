# VirtualVillagers project guidelines

## Kanban: rebuild the UI container on state changes

The dashboard container must reflect the latest code whenever a kanban task changes state, so the reviewer always inspects the real UI:

- **In Progress**: after the implementation lands and before the task is handed to Review, rebuild and restart the UI:
  ```sh
  docker compose up --build -d ui
  docker compose exec ui python -m unittest test_app
  ```
- **Done**: rebuild once more so the deployed UI matches the approved state.
- **Review check**: verify the UI at 390x844 and 1200x900 (browser MCP first, Playwright only if it is unavailable): `scrollWidth === clientWidth`, cards on mobile, table layout only on desktop, and the changed control/state is actually visible.
- If the rebuild or the UI test fails, report it on the task instead of moving it forward.

The runtime directory comes from `VV_RUNTIME` in `.env`, which `docker compose` reads automatically.

## Screenshots: never at the project root

Save verification screenshots under `run/` (already gitignored), never in the project root. Root-level `*.png`/`*.jpg` are gitignored as a backstop.

## Buttons: icon buttons by default, raised 3D style

Every button in the UI uses an icon button at a smaller size, with an accessible name (`aria-label` or tooltip) since no visible text is shown. The one exception is the Controls buttons, which keep their standard labeled buttons at full size.

All buttons share the raised 3D look from the global `awesome-button` skill: a face on a darker edge that presses down on click, styled with this project's paper/clay/leaf palette (see the shared `button` rule in `ui/static/style.css`). Reuse that rule and its `warn`/`danger` variants instead of restyling a button per page, keep the focus ring, disabled state and `prefers-reduced-motion` handling intact, and update `specs.md` when the look changes.

## Controls: dense grid, no dead space

The Controls card is a dense responsive grid, never a stack of half-empty rows:

- Group controls by kind in their own `.controls` grid: the primary run toggle on its own full row, the settings (switches and segmented choices) together, danger actions after a divider, model pickers last.
- Settings share one row on desktop (`repeat(3, minmax(0, 1fr))` from 640px) and stack full-width on phones; a control must not leave an empty grid cell or a mostly empty row.
- A labelled choice (like Speed) puts its label and options on the same line (`label` then the buttons, label pushing them right with `margin-right: auto`), not a label on one row and the options adrift on the next.
- Never add a control as a new full-width row when it fits beside its siblings; widen the grid or shorten the control instead.
- Stacked control groups keep breathing room: 10px between the run row and the settings row, 12px before the danger group. Buttons never touch the row above or below.
- Touch targets stay at least 44px tall and the layout must not overflow horizontally at 390px.

## Display: pills, not bullets

Short values and sets of items are shown as pills (rounded chips), never as bullet points or `·`-separated text. Reuse the existing chip/pill styling; do not introduce a bullet list for a set of short items.

## Versioning

The app version is `APP_VERSION` in `ui/app.py` (SemVer, shown as the header chip). It is the single source of truth: never repeat the number in another file.

- Every change declares the version it ships in, in the final report or commit: `Version: X.Y.Z (patch|minor|major)`.
- A change that alters behavior bumps `APP_VERSION` in the same change: patch for fixes and copy, minor for a new feature or behavior, major for a breaking contract (API, save format, commands).
- Docs-only changes (README, specs, AGENTS) declare `Version: X.Y.Z (unchanged)` and do not bump.
- `specs.md` documents the version source and the header chip; the bump policy above lives only here.

## Keep `specs.md` current

`specs.md` at the project root is the source of truth for what this project does. Whenever a feature is added or an existing feature changes, update `specs.md` in the same change: describe the new or updated behavior there rather than leaving it only in code or chat.
