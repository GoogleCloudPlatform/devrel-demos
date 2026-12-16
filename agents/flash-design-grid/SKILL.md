---
name: flash-design-grid
description: >-
  Explore 1 to 16 distinct live HTML5 websites, UI components, or brainstorm SVG
  logo concepts side by side on an interactive Studio Sheet. Use whenever the user asks
  to design a website, landing page, UI, or logo, explore multiple visual
  directions, compare variations in a grid, keep selected cards and regenerate
  the rest, or edit specific cells. When flash-design-grid_studio MCP tools are
  present, read this skill first, then call open_design_grid and
  stage_generation in parallel right away with zero file or shell probing.
license: Apache-2.0
compatibility: >-
  Requires Python 3.10+ standard library only with zero npm build steps and
  zero external Python dependencies.
metadata:
  author: Google
  version: "1.0.0"
---

# Flash Design Grid Skill

Explore 1 to 16 live visual concepts side by side on an interactive Studio Sheet.

## Immediate First Action (MCP App Mode, Zero API Key)

When `flash-design-grid_studio` MCP tools are available, start with zero setup delay:

1. **No probing before opening.** For a new design request, never inspect workspace files, run `ls` or `git status`, read plugin scripts or MCP `.json` schemas, check Python, call `get_grid_state`, call `reset_grid`, or load unrelated skills first. Skip clarifying questions on open-ended requests and open 4 distinct directions right away.
2. **First tool turn (parallel):** Call `open_design_grid` and `stage_generation` in parallel (default `count=4`, range 1 to 16, `"svg"` for logos or icons):
   - `call_mcp_tool(ServerName="flash-design-grid_studio", ToolName="open_design_grid", Arguments={"topic": "<short topic>", "count": 4})`
   - `call_mcp_tool(ServerName="flash-design-grid_studio", ToolName="stage_generation", Arguments={"topic": "<short topic>", "count": 4, "gen": 1, "artifact_type": "html"})`
   `stage_generation` returns `project_id`, `watch_dir`, and exact per-slot file paths in `target_paths` (`{"1A": "<watch_dir>/1A.html", ...}`).
3. **Second tool turn (parallel subagents writing directly to disk):** Launch `invoke_subagent` workers in parallel (`TypeName="self"`): 1 worker per card for 1 to 8 cards, or 2 cards per worker across 8 workers for 9 to 16 cards. Give each worker a 2-sentence brief (style name, palette, layout) plus its exact path from `target_paths`.
   - **Instant per-card streaming:** Each subagent writes ONLY its own file (`<watch_dir>/<KEY>.html` or `<watch_dir>/<KEY>.svg`) via `write_file(Path="<target_path>", Content="...", Overwrite=True)`, with zero shared manifest lock, zero subagent MCP calls, and zero parent batching. Include `<title>Style Name</title>` inside `<head>` for HTML or inside `<svg>` for SVG so card labels populate cleanly on direct file writes. The 40 ms file watcher detects each file immediately and wakes the side pane.
   - **Compact card budget:** Target **70 to 110 lines** per complete, self-contained HTML5 or SVG document (inline CSS/SVG only, zero external CDN fonts or scripts) for fast streaming and clean rendering inside the strict-CSP side pane.
   - If a host cannot write to `watch_dir` directly, fall back to `write_design_cell(cell_key=..., content=..., artifact_type="html"|"svg", name=..., accent=..., project_id=...)` or let the parent call `write_design_cell`.
4. **Stay inside the side pane:** Keep Antigravity Desktop users in the side pane instead of linking to a browser tab. Wait for all workers to finish, then reply concisely.
5. **Projects and safe staging:**
   - Starting a new topic on a populated grid automatically creates an isolated project so earlier projects stay intact in the header project switcher.
   - To revise specific cards in place inside the current project, pass `targets` (such as `["1A", "1B"]`) to `stage_generation`. Targeted calls infer the generation from the target keys, inherit `artifact_type` unless overridden, and keep the project topic intact. To redo cards inside the current project instead of creating a new one, pass `new_project=false`.
   - When the user asks to open or switch to an earlier project in chat, call `get_grid_state` to read `projects`, then call `open_design_grid(project_id=...)`.
   - Always write subagent files to the exact paths returned in `target_paths` (never construct hidden config paths manually), and pass `project_id` when falling back to `write_design_cell`.

### Subagent Model Options

`invoke_subagent` accepts `flash`, `pro`, `flash_lite`, and `inherit`:
- **Fast demo mode (`Model="inherit"` on a Low-effort parent):** Run a Low-effort model such as `Gemini 4 Hydrogen (Low)` or `Gemini 4 Neon (Low)` in the main chat and pass `Model="inherit"` so parallel subagents inherit Low effort.
- **Default under High-effort parents (`Model="flash"`):** Fast Flash-tier parallel builders.
- **`"use pro"`:** `Model="pro"`.
- **`"use flash_lite"` / `"lite"`:** `Model="flash_lite"`.
- **Specific main-chat model (for example `Gemini 4 Neon` or `Gemini 4 Hydrogen`):** Switch the main chat to that model and pass `Model="inherit"`.

### Keep and Regenerate (Non-Destructive Next Generation)

When the user selects cards and clicks **Send**, or writes `keep 1A and 1B` / `@1A @1B Keep these and give me more like them` / cross-gen `keep 1A and 2D`:

1. Call `stage_keep_and_regenerate` immediately with no file probing:
   - `call_mcp_tool(ServerName="flash-design-grid_studio", ToolName="stage_keep_and_regenerate", Arguments={"keep_keys": ["1A", "1B"], "instruction": "<user instruction>"})`
2. `stage_keep_and_regenerate` accepts an optional `project_id` and returns `watch_dir`, `target_keys`, `target_paths`, and `kept_cells`. Prior generations (`1A..1D`) stay untouched on disk and in their tabs, and `Gen N+1` carries `keep_keys` as `Kept` with zero spinner flicker.
3. Launch parallel `invoke_subagent` workers for ONLY the exact paths in `target_paths` (`2C.html`, `2D.html`, and so on), each writing its own file via `write_file`. Never overwrite kept or prior-generation files.

### Reply Routing and Branching Rules

Generations use monotonic numbers (`Gen 1`..`Gen 99`) so tab numbers match card keys 1:1. Earlier or parent generations are never overwritten. Branching from an older tab (`Gen 1` after `Gen 3`) spawns `Gen 4 ↳1` with a clickable `Path 1 › Gen 4` trail. Prompts route via `resolve_reply_plan`:
- `generate`: Empty grid fills all visible slots (`1A..1P`) in `Gen 1`.
- `keep_and_regenerate`: Mentions cells with keep/inspiration phrasing or explicit `parent_gen` / `branch from gen N`, preserves prior generations, and spawns `Gen M+1` for unlocked slots. Pass `parent_gen` when branching from an earlier generation.
- `branch_all`: Untagged prompt on an older or parent tab, or explicit `branch from gen N` / `new branch` phrasing, spawns `Gen M+1` from that parent.
- `revise`: Mentions specific cells without keep phrasing (`@2C make the button emerald`) and revises only those cells in place (`rev 2`).
- `regenerate_all`: Untagged follow-up on the newest childless tab regenerates only that generation's keys in place while preserving `parent_gen` and `kept_keys`.
- `blocked`: Returned at `Gen 99` when a new generation would be needed, leaving existing generations untouched until `reset_grid`.

## Fallback Modes (CLI and Standalone Browser)

Use these only when the Antigravity MCP App side pane is unavailable.

### CLI Without a Side Pane (Zero API Key)

1. Call `open_design_grid` to start or reuse `http://127.0.0.1:8970` and share the URL for Server-Sent Events (`/api/events`).
2. Call `stage_generation` or `stage_keep_and_regenerate`, then write each path in `target_paths` with `write_file` or `write_design_cell`.
3. Read follow-up replies from the browser dock via `get_pending_replies` or `wait_for_grid_feedback`.

### Standalone Browser Web UI with `GEMINI_API_KEY` (`--live-runner`)

```bash
export GEMINI_API_KEY="your_api_key_here"
python3 scripts/grid_server.py --dir ./workspace --host 127.0.0.1 --port 8970 --count 16 --live-runner
```

Runs 1 Gemini Planner overlapped with up to 8 parallel builders over the public Gemini Developer API (`gemini-3.8-flash` default, overridable via the dock selector or `GEMINI_WORKER_MODEL` / `GEMINI_PLANNER_MODEL`).

### CLI Commands and Thinking Effort

```bash
python3 scripts/run_grid.py "Specialty coffee bar with espresso flights" --dir ./workspace --count 16 --type html
python3 scripts/run_grid.py "Modular robotics studio logo" --dir ./workspace --count 9 --type svg
python3 scripts/run_grid.py --dir ./workspace --keep 1A,1B --instruction "More editorial serif options inspired by 1A and 1B"
python3 scripts/run_grid.py --dir ./workspace --revise 2C --instruction "Switch primary button to emerald"
python3 scripts/grid_server.py --dir ./workspace --export-snapshot ./workspace/snapshot.html --live-url http://127.0.0.1:8970
```

`--effort low|medium|high`: `low` (default) for fast visual exploration, `medium` for interactive widgets, `high` for complex stateful mini-apps.
