---
name: flash-design-grid
description: >-
  Generate 1 to 16 distinct live HTML5 websites, UI components, or SVG brand
  logos side by side on an interactive Studio Sheet. Use whenever the user asks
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

Explore 1 to 16 distinct live visual concepts side by side on an interactive Studio Sheet.

## Immediate First Action (MCP App Mode, Zero API Key)

When the `flash-design-grid_studio` MCP tools are available, follow this fast path with zero setup delay:

1. **Do NOT probe before opening.** Never inspect workspace files, run `ls` or `git status`, read plugin scripts, read MCP `.json` schema files, check Python, call `get_grid_state`, call `reset_grid`, or load unrelated skills before opening the grid. Do not ask clarifying questions on open-ended design requests: open 4 distinct directions right away so the user can react visually.
2. **First tool turn (parallel):** Call `open_design_grid` and `stage_generation` in parallel using these exact parameters (default `count=4` unless the user asks for another count from 1 to 16):
   - `call_mcp_tool(ServerName="flash-design-grid_studio", ToolName="open_design_grid", Arguments={"topic": "<short topic>", "count": 4})`
   - `call_mcp_tool(ServerName="flash-design-grid_studio", ToolName="stage_generation", Arguments={"topic": "<short topic>", "count": 4, "gen": 1, "artifact_type": "html"})`
   Use `"svg"` for logos or icons. `stage_generation` returns `watch_dir` and exact per-slot file paths in `target_paths` (such as `{"1A": "<watch_dir>/1A.html", ...}`).
3. **Second tool turn (parallel subagents writing directly to disk):** Launch parallel `invoke_subagent` workers at once (`TypeName="self"`): 1 worker per card for 1 to 8 cards, or 2 cards per worker across 8 workers for 9 to 16 cards. Keep each worker brief to 2 short sentences (style name, palette, layout) plus its exact file path from `target_paths`.
   - **Instant per-card streaming:** Have each subagent write ONLY its own file (`<watch_dir>/<KEY>.html` or `<watch_dir>/<KEY>.svg`) directly with `write_file(Path="<target_path>", Content="...", Overwrite=True)` (zero shared manifest lock, zero subagent MCP calls, zero parent batching). Include a concise `<title>Style Name</title>` inside `<head>` so the Studio Sheet displays the card name automatically. The local 40 ms file watcher detects each file the instant it lands and wakes the side pane right away.
   - Every card must be a complete, self-contained HTML5 or SVG document (around 120 to 200 lines, inline CSS/SVG only, zero external CDN fonts or scripts) so it generates quickly and renders cleanly inside the strict-CSP side pane.
   - If a host cannot write to `watch_dir` directly, fall back to `write_design_cell(cell_key=..., content=..., name=..., accent=...)` (or return the HTML in the subagent reply and let the parent call `write_design_cell`).
4. **Stay inside the side pane:** Keep Antigravity Desktop users inside the interactive side pane instead of linking out to a separate browser tab. Wait for all workers to finish, then give a concise summary.

### Subagent Model Options

`invoke_subagent` accepts four `Model` values (`flash`, `pro`, `flash_lite`, `inherit`):
- **Recommended fast demo mode (`Model="inherit"` on a Low-effort parent):** Select a Low-effort model such as `Gemini 4 Hydrogen (Low)` (or `Gemini 4 Neon (Low)`) in the main chat and pass `Model="inherit"` so every parallel subagent inherits Low thinking effort, finishing 4 full designs in ~15 to 20 seconds of generation with full visual quality.
- **Default under High-effort parents (`Model="flash"`):** Fast parallel Flash-tier builders when the main chat is running on a High-effort model.
- **`"use pro"`:** `Model="pro"`.
- **`"use flash_lite"` / `"lite"`:** `Model="flash_lite"`.
- **Specific main-chat model (Gemini 4 Neon, Claude Opus, Claude Sonnet):** Switch the main chat to that model and pass `Model="inherit"`.

### Keep and Regenerate (Non-Destructive Next Generation)

When the user clicks cards in the side pane and clicks **Send**, or writes `keep 1A and 1B` / `@1A @1B Keep these and give me more like them` / cross-gen `keep 1A and 2D`:

1. Immediately call `stage_keep_and_regenerate` without probing files first:
   - `call_mcp_tool(ServerName="flash-design-grid_studio", ToolName="stage_keep_and_regenerate", Arguments={"keep_keys": ["1A", "1B"], "instruction": "<user instruction>"})`
2. Earlier generations (`1A..1D`) remain 100% untouched on disk and in their tabs. `Gen N+1` carries `keep_keys` as `Kept` (zero spinner, zero iframe reload flicker) and returns `watch_dir`, `target_keys`, `target_paths`, and `kept_cells`.
3. Launch parallel `invoke_subagent` workers for ONLY the exact paths in `target_paths` (such as `2C.html` and `2D.html`, or `3B.html` and `3C.html` on Gen 3), each writing its own file directly with `write_file`. Never overwrite any kept or prior-generation file.

### Reply Routing and Branching Rules

Generations use monotonic numbers (`Gen 1`..`Gen 99`) so tab numbers match card keys 1:1. Earlier or parent generations are never overwritten; branching from an older tab (such as `Gen 1` after `Gen 3`) spawns `Gen 4 ↳1` with a clickable one-line `Path 1 › Gen 4` trail. Every prompt maps via `resolve_reply_plan`:
- `generate`: Empty grid generates all visible slots (`1A..1P`) in `Gen 1`.
- `keep_and_regenerate`: Mentions cells with keep/inspiration phrasing (or explicit `parent_gen` / `branch from gen N`), leaves prior generations untouched, and spawns `Gen M+1` for unlocked slots. Pass `parent_gen` when branching from an earlier generation.
- `branch_all`: Untagged prompt on an older or parent tab, or explicit `branch from gen N` / `new branch` phrasing, spawns `Gen M+1` from that parent without overwriting existing generations.
- `revise`: Mentions specific cells without keep phrasing (such as `@2C make the button emerald`) and revises only those cells in place (`rev 2`) without spawning a new generation.
- `regenerate_all`: Untagged follow-up on the newest childless tab regenerates only that generation's own keys in place while preserving its `parent_gen` and `kept_keys`.
- `blocked`: Returned when `Gen 99` is reached and a new generation would be required, leaving existing generations untouched until `reset_grid`.

## Fallback Modes (CLI and Standalone Browser)

Use these only when the Antigravity MCP App side pane is not available.

### CLI Without a Side Pane (Zero API Key)

1. Call `open_design_grid` to start or reuse the local Studio Sheet at `http://127.0.0.1:8970` and share the URL for Server-Sent Events (`/api/events`).
2. Call `stage_generation` or `stage_keep_and_regenerate`, then write each path in `target_paths` directly with `write_file` (or `write_design_cell`).
3. Read follow-up replies from the local browser dock via `get_pending_replies` or `wait_for_grid_feedback`.

### Standalone Browser Web UI with `GEMINI_API_KEY` (`--live-runner`)

```bash
export GEMINI_API_KEY="your_api_key_here"
python3 scripts/grid_server.py --dir ./workspace --host 127.0.0.1 --port 8970 --count 16 --live-runner
```

Runs 1 Gemini Planner overlapped with up to 8 parallel Gemini builders over the public Gemini Developer API (`gemini-3.8-flash` default, overridable via the dock selector or `GEMINI_WORKER_MODEL` / `GEMINI_PLANNER_MODEL`).

### CLI Commands and Thinking Effort

```bash
python3 scripts/run_grid.py "Specialty coffee bar with espresso flights" --dir ./workspace --count 16 --type html
python3 scripts/run_grid.py "Modular robotics studio logo" --dir ./workspace --count 9 --type svg
python3 scripts/run_grid.py --dir ./workspace --keep 1A,1B --instruction "More editorial serif options inspired by 1A and 1B"
python3 scripts/run_grid.py --dir ./workspace --revise 2C --instruction "Switch primary button to emerald"
python3 scripts/grid_server.py --dir ./workspace --export-snapshot ./workspace/snapshot.html --live-url http://127.0.0.1:8970
```

`--effort low|medium|high`: `low` (default) for fast visual exploration, `medium` for interactive widgets, `high` for complex stateful mini-apps.
