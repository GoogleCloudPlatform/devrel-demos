# Flash Design Grid

Generate and compare 1 to 16 live HTML5 pages, UI components, or SVG logos side by side on an interactive Studio Sheet. Ships as an Antigravity plugin with an embedded MCP server, an interactive MCP App side pane, a skill, and a local web UI.

![Flash Design Grid preview](./assets/screenshot.png)

## Key features

- **No API key in Antigravity**: Runs directly in the MCP App side pane, or alongside a local browser tab (default `http://127.0.0.1:8970`) in CLI hosts.
- **Keep and regenerate**: Lock favorite cards to spawn a new generation while earlier tabs stay intact, or revise a single cell in place.
- **Isolated projects**: Starting a new topic on a populated grid creates a separate project directory you can switch back to from the header.
- **Standalone option**: Run outside Antigravity with `GEMINI_API_KEY` using `scripts/grid_server.py` or `scripts/run_grid.py`.

## Prerequisites

- Python 3.10+ (standard library only, no external Python packages or npm build step).
- `GEMINI_API_KEY` only if running standalone browser or CLI mode.

## Install

```bash
agy plugin install https://github.com/GoogleCloudPlatform/devrel-demos/tree/main/agents/flash-design-grid
```

Or install directly with `giget`:

```bash
npx -y giget@latest gh:GoogleCloudPlatform/devrel-demos/agents/flash-design-grid ~/.gemini/config/plugins/flash-design-grid
```

## Quick start

Ask Antigravity to generate a set of options:

> Generate 16 landing page directions for a specialty coffee bar

Click cards to keep them, or follow up with cell IDs such as `keep 1A and 1B and regenerate the rest with warmer editorial typography` or `@1C make the hero typography bolder`.

To run standalone in a browser with the Gemini Developer API:

```bash
export GEMINI_API_KEY="your_api_key_here"
python3 scripts/grid_server.py --dir ./workspace --host 127.0.0.1 --port 8970 --count 16 --live-runner
```

Open `http://127.0.0.1:8970`. See [SKILL.md](./skills/flash-design-grid/SKILL.md) for agent workflow rules, CLI commands, and model options.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

Apache License 2.0. See [LICENSE](./LICENSE).
