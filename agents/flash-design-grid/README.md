# Flash Design Grid

Explore 1 to 16 live HTML5 websites, UI components, or brainstorm SVG logo concepts side by side on an interactive Studio Sheet. Built with Python 3.10+ standard library only, zero npm build steps, and zero external Python packages.

Ships as a ready-to-install Antigravity plugin with an embedded MCP server, an interactive SEP-1865 MCP App, a standalone skill, and a real-time local Studio Sheet web UI.

![Flash Design Grid Gen 2 preview](assets/screenshot.png)

## One-Command Install

### Antigravity Plugin (Recommended)

```bash
agy plugin install https://github.com/GoogleCloudPlatform/devrel-demos/tree/main/agents/flash-design-grid
```

Or install directly into your local Antigravity plugins directory with `giget`:

```bash
npx -y giget@latest gh:GoogleCloudPlatform/devrel-demos/agents/flash-design-grid ~/.gemini/config/plugins/flash-design-grid
```

### Standalone Skill Only

```bash
npx -y giget@latest gh:GoogleCloudPlatform/devrel-demos/agents/flash-design-grid ~/.gemini/config/skills/flash-design-grid
```

### Natural-Language Install Prompt

Paste this directly into Antigravity:

> Install the Flash Design Grid plugin from https://github.com/GoogleCloudPlatform/devrel-demos/tree/main/agents/flash-design-grid into ~/.gemini/config/plugins/flash-design-grid and open the Studio Sheet for 16 landing page directions.

## How Prompting Works

Flash Design Grid supports three workflows so you can work with zero API key inside Antigravity or run standalone in your browser.

1. **Antigravity Plugin and MCP App (Zero API Key)**: Ask Antigravity to open Flash Design Grid. The `open_design_grid` tool opens the interactive Studio Sheet inside Antigravity's side pane with real scaled HTML5 and SVG visual card previews rendered directly inside strict-CSP `srcdoc` frames, an in-pane zoom lightbox, generation tabs, and live auto-polling. Click cards to keep them, click **Send**, and the app stages spinners immediately while sending your text prompt back to the active chat via `ui/message`. For voice input or file attachments, use Antigravity's main chat composer.
2. **CLI Environments Without a Side Pane (Zero API Key)**: In terminal hosts without an MCP App pane, chat in CLI ("create 16 options for a coffee bar", "keep 1A and 2B and give me more like them") and view the local Studio Sheet at `http://127.0.0.1:8970` over Server-Sent Events (`/api/events`). Note that the standalone browser tab requires `--live-runner` plus `GEMINI_API_KEY` to submit prompts on its own.
3. **Standalone Browser Web UI with `GEMINI_API_KEY`**: Start the local server with `--live-runner` and `GEMINI_API_KEY` set in your shell environment. Prompts entered in the browser dock run an overlapped 1 Gemini Planner plus up to 8 parallel Gemini Flash builders over the public Gemini Developer API (`https://generativelanguage.googleapis.com/v1beta/models/`).

**Projects and Safe Staging**: Starting a new topic on a populated grid automatically creates an isolated project directory so earlier explorations, generations, and replies stay intact. Click the topic pill in the header to open the compact project switcher, jump between saved projects, or click **+ New project** to open a clean canvas. When the workspace lives under a hidden config or plugin data directory, direct card writes automatically stage through a per-user temporary drop folder that the 40 ms file watcher ingests atomically into the matching project directory.

## Keep and Regenerate Flow

Clicking cards or mentioning cell IDs routes cleanly into four deterministic actions:

- **Initial prompt on an empty grid**: Spins and generates all visible slots (`1A..1P`).
- **Keep favorite cards (`keep 1A and 1B`, `@1A @1B Keep these and give me more like them`, `keep 1A and 2D`)**: Non-destructively spawns the next generation (`Gen 2`, `Gen 3`, ...) while leaving earlier generations 100% untouched on disk and in their tabs. Carried-over cards stay mounted in their original slot letters (`1A`, `1B`) with quiet slate `Kept` badges and zero spinner flicker (switching to a green `Tagged` badge when selected for the next prompt), while unlocked slots spin and write brand-new keys (`2C`, `2D`, or `3B`, `3C`).
- **Targeted cell edit (`@2C make the primary button emerald`, `make 1B dark mode`)**: Revises only the mentioned cell in place (`rev 2` badge) without spawning a new generation.
- **Untagged follow-up (`Make all four feel warmer with bolder editorial type`)**: Regenerates unlocked slots in place on the newest childless tab while preserving kept cards, branches automatically to a new generation on older or parent tabs, and branches explicitly when you mention `next gen`, `new generation`, or `new branch`.

## Parallel Subagents and Model Options

- **Antigravity MCP App Mode (Zero API Key)**: Opens the side pane and stages slots immediately on the first turn, then fans out up to 8 parallel subagents (`TypeName="self"`) where each worker writes its own `<watch_dir>/<KEY>.html` file directly so each card appears in the side pane promptly after finishing via long-poll wakeup (no shared manifest lock or parent batching). `invoke_subagent` accepts `flash`, `pro`, `flash_lite`, and `inherit`: for fast iterations, select `Gemini 4 Hydrogen (Low)` (or `Gemini 4 Neon (Low)`) in the main chat and use `Model="inherit"`, or use `Model="flash"` under High-effort main chats.
- **Standalone Browser / CLI Mode (`GEMINI_API_KEY`)**: Uses `gemini-3.8-flash` by default (configurable in the dock dropdown or via `GEMINI_PLANNER_MODEL` / `GEMINI_WORKER_MODEL`).

## Quick Start (Standalone Browser Mode)

Set your Gemini Developer API key in your shell environment (optional if using Antigravity chat or MCP App mode):

```bash
export GEMINI_API_KEY="your_api_key_here"
# Optional model overrides (default: gemini-3.8-flash)
# export GEMINI_PLANNER_MODEL="gemini-3.8-flash"
# export GEMINI_WORKER_MODEL="gemini-3.8-flash"
```

Supported public Gemini Developer API models in the dock selector:

- `Gemini 3.8 Flash` (`gemini-3.8-flash`, default)
- `Gemini 4 Hydrogen` (`gemini-4-hydrogen`)
- `Gemini 4 Neon` (`gemini-4-neon`)
- `Gemini 4 Carbon` (`gemini-4-carbon`)
- `Gemini 2.5 Flash` (`gemini-2.5-flash`)
- `Gemini 3.5 Flash-Lite` (`gemini-3.5-flash-lite`)

Start the live Studio Sheet server:

```bash
python3 scripts/grid_server.py --dir ./workspace --host 127.0.0.1 --port 8970 --count 16 --live-runner
```

Open `http://127.0.0.1:8970` in your browser and describe what you want to explore.

You can also drive generation and keep-and-regenerate directly from the CLI:

```bash
python3 scripts/run_grid.py "Specialty coffee bar with espresso flights" --dir ./workspace --count 16 --type html
python3 scripts/run_grid.py --dir ./workspace --keep 1A,1B --instruction "Keep 1A and 1B and explore warmer editorial layouts"
python3 scripts/run_grid.py --dir ./workspace --revise 1C --instruction "Make the hero typography bolder"
```

## Running Tests

Run the unit, MCP stdio lifecycle, and Playwright browser end-to-end test suite:

```bash
python3 -m unittest discover -s tests -v
```

## License

Apache License 2.0. See [LICENSE](./LICENSE).
