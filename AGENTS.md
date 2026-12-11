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

## Keep `specs.md` current

`specs.md` at the project root is the source of truth for what this project does. Whenever a feature is added or an existing feature changes, update `specs.md` in the same change: describe the new or updated behavior there rather than leaving it only in code or chat.
