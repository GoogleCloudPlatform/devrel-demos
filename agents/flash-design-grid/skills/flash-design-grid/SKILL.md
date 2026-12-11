---
name: flash-design-grid
description: >-
  Generate 1 to 16 distinct live HTML5 websites, UI components, or SVG brand
  logos side by side on an interactive Studio Sheet. Supports non-destructive
  keep-and-regenerate across generations (keep 1A and 1B spawns Gen 2 with 1A
  and 1B kept plus new cards 2C and 2D while leaving Gen 1 untouched), live
  in-place cell edits, and real-time browser SSE updates. Use whenever the user
  asks to explore multiple visual directions, compare landing page or logo
  variations in a grid, keep selected cards and regenerate the rest, or edit
  specific cells.
license: Apache-2.0
compatibility: >-
  Requires Python 3.10+ standard library only with zero npm build steps and
  zero external Python dependencies.
metadata:
  author: Google
  version: "1.0.0"
---

# Flash Design Grid Skill

Explore 1 to 16 distinct live visual concepts side by side on an interactive Studio Sheet. Keep favorite cards such as `1A` and `1B` to spawn a non-destructive next generation (`Gen 2` carrying `1A` and `1B` as `Kept` alongside brand-new slots `2C` and `2D`, leaving `Gen 1` untouched on disk), or revise individual cards in place.

## Three Working Prompting Modes

Choose the mode that matches how the user is running Antigravity.

### Mode 1: Antigravity Plugin and MCP App (Zero API Key)

1. Call `open_design_grid` to start the local workspace server and open the interactive Flash Design Grid MCP App in the side pane. Keep Antigravity Desktop users inside the side pane rather than linking out to a separate browser tab.
2. The side pane renders real scaled HTML5 and SVG visual card previews inside strict-CSP `srcdoc` iframes fed incrementally by `app_get_previews`, with an interactive in-pane zoom lightbox, card selection pills, generation tabs (`Gen 1 (4/4)`, `Gen 2 (2/4) · 2 kept`), live auto-polling, emerald `Kept` badges, and amber spinner overlays. Unchanged kept cards stay mounted in place across tab switches and poll ticks with zero iframe reload flicker. Voice input and file attachments stay in Antigravity's main chat composer.
3. When the user clicks cards in the side pane and clicks **Send**, the app immediately creates the optimistic next-generation tab with kept cards carried forward and amber spinners on the new slots via `app_submit_reply`, then sends the text prompt directly to the owning Antigravity chat through `ui/message`.
4. To generate a fresh grid (`Gen 1`):
   - Call `stage_generation(topic=..., count=N, gen=1, artifact_type="html"|"svg")` first so every target slot (`1A..1P`) spins right away.
   - Plan `N` distinct creative directions (1 to 16) with varied palettes, fonts, and layouts. Use self-contained inline HTML5, CSS, and SVG without external CDN fonts or scripts so previews render cleanly inside the side pane sandbox.
   - Fan out up to 8 parallel subagents (`invoke_subagent` with `TypeName="self"` so each worker inherits MCP tools, and `Model="flash"` by default). For 9 to 16 cards, assign 2 cells per subagent across 8 parallel workers; for 1 to 8 cards, launch 1 subagent per card (or write directly when only 1 card is needed).
   - `invoke_subagent` only accepts four `Model` enum values (`flash`, `pro`, `flash_lite`, `inherit`) and cannot select cross-provider models by name. Honor user model requests cleanly:
     - Default: `Model="flash"` (fast parallel Flash-tier builders).
     - `"use pro"`: `Model="pro"`.
     - `"use flash_lite"` / `"lite"`: `Model="flash_lite"`.
     - `"use inherit"` / `"use current model"` (or to run parallel subagents on Gemini 4 Neon, Claude Opus, Claude Sonnet, or any specific model): set the main chat to that model and pass `Model="inherit"`.
   - Each worker calls `write_design_cell(cell_key=..., content=..., name=..., accent=...)` as soon as its card finishes. `write_design_cell` serializes manifest updates with file locking so all parallel writes land cleanly without lost updates.
   - If a local `PreToolUse` hook blocks a subagent from calling `write_design_cell` directly, have each subagent return its self-contained HTML or SVG markup in its reply and call `write_design_cell` from the parent agent as each worker finishes.
5. To keep favorite cards and regenerate the rest (for example, `keep 1A and 1B`, `@1A @1B Keep these and give me more like them`, or cross-gen `keep 1A and 2D`):
   - Call `stage_keep_and_regenerate(keep_keys=["1A", "1B"], instruction=...)`.
   - This **never overwrites** `Gen 1` (`1A.html`, `1B.html`, `1C.html`, `1D.html` all stay 100% untouched on disk and viewable in the `Gen 1` tab).
   - Instead, it spawns `Gen N+1` (auto-switching the active tab to `Gen 2`), carrying `1A` and `1B` in their original slot letters (`A`, `B`) with green `Kept` badges and zero spinner, while starting spinners on brand-new target keys `2C` and `2D` (`target_keys: ["2C", "2D"]`, `slots: ["1A", "1B", "2C", "2D"]`, `generation: 2`).
   - Across rounds, this generalizes cleanly: on `Gen 2` (`1A, 1B, 2C, 2D`), keeping `1A` and `2D` spawns `Gen 3` with slots `[1A, 3B, 3C, 2D]` and `target_keys: ["3B", "3C"]`. Keeping `2D` and `3C` on `Gen 3` spawns `Gen 4` with slots `[4A, 4B, 3C, 2D]` and `target_keys: ["4A", "4B"]`.
   - Always write **only** the exact keys returned in `target_keys` (such as `2C`, `2D` or `3B`, `3C`) using `write_design_cell`. Never overwrite any file in `keep_keys` or prior generations.
   - Fan out parallel `invoke_subagent` (`TypeName="self"`, `Model="flash"` by default) workers to create distinct new variations inspired by `kept_cells` for each key in `target_keys`.

### Mode 2: CLI Environments Without a Side Pane (Zero API Key)

1. When running from a terminal or CLI without an MCP App side pane, call `open_design_grid` to start or reuse the local Studio Sheet at `http://127.0.0.1:8970` (or the next free port) and share the URL so the user can view cards over Server-Sent Events.
2. Note that the standalone local browser tab cannot send prompts back into Antigravity chat automatically without `GEMINI_API_KEY`. On Antigravity Desktop, always stay inside the MCP App side pane instead.
3. Call `stage_generation` or `stage_keep_and_regenerate`, then write each key in `target_keys` with `write_design_cell`.
4. If the user submits a follow-up prompt in the local browser dock, read it via `get_pending_replies` or `wait_for_grid_feedback` and execute the returned `plan` (`generate`, `keep_and_regenerate`, `revise`, or `regenerate_all`).

### Mode 3: Standalone Browser Web UI with `GEMINI_API_KEY` (`--live-runner`)

For fast sub-30-second autonomous runs directly from the browser dock without round-tripping through chat:

```bash
export GEMINI_API_KEY="your_api_key_here"
python3 scripts/grid_server.py --dir ./workspace --host 127.0.0.1 --port 8970 --count 16 --live-runner
```

This runs 1 Gemini Planner streaming compact briefs overlapped with up to 8 parallel Gemini Flash builders over the public Gemini Developer API (`https://generativelanguage.googleapis.com/v1beta/models/`). Default model is `gemini-3.8-flash` (`Gemini 3.8 Flash`), overridable via the browser dock selector or `GEMINI_WORKER_MODEL` / `GEMINI_PLANNER_MODEL`.

## Reply Routing Rules

Every prompt is classified into one of four modes by `resolve_reply_plan`:

- `generate`: Workspace has 0 ready cells. Generates all visible slots (`1A..1P`) in `Gen 1`.
- `keep_and_regenerate`: User mentions one or more cells (with or without `@`, same-gen like `1A, 1B` or cross-gen like `1A, 2D`) with keep or inspiration phrasing (`keep`, `more like`, `preserve`, `lock`, `retain`, `regenerate the rest`, `replace others`, `inspired by`, `similar to`). Leaves all earlier generations completely untouched on disk and spawns `Gen N+1` carrying kept cells in their original slot letters (`Kept` badge, zero spinner) while spinning fresh keys (`2C`, `2D`, `3B`, `3C`, ...) in every unlocked slot.
- `revise`: User mentions specific cells without keep phrasing (for example, `@2C make the button emerald` or `make 1B dark mode`). Revises only those specific cells in place (`rev 2` badge) inside their owning generation without spawning a new generation.
- `regenerate_all`: Workspace already has ready cells and the prompt has no cell tags (for example, "Now design a minimalist bookstore instead"). Regenerates all slots in the active generation, or in the next generation if the user asks for `gen 2` or `new generation`.

## CLI Usage

```bash
# Generate 16 landing page directions
python3 scripts/run_grid.py "Specialty coffee bar with espresso flights" --dir ./workspace --count 16 --type html

# Generate 9 geometric SVG logos
python3 scripts/run_grid.py "Modular robotics studio logo" --dir ./workspace --count 9 --type svg

# Keep 1A and 1B untouched and spawn Gen 2 with 1A, 1B kept and new cards 2C..2P
python3 scripts/run_grid.py --dir ./workspace --keep 1A,1B --instruction "More editorial serif options inspired by 1A and 1B"

# Revise a single cell in place
python3 scripts/run_grid.py --dir ./workspace --revise 2C --instruction "Switch primary button to emerald"

# Export a self-contained static HTML snapshot
python3 scripts/grid_server.py --dir ./workspace --export-snapshot ./workspace/snapshot.html --live-url http://127.0.0.1:8970
```

## Thinking Effort (`--effort low|medium|high`)

- `low` (default): Fast visual exploration, landing pages, logos, and quick copy or palette edits (`thinkingLevel: LOW`).
- `medium`: Interactive client-side widgets such as tabs, calculators, filters, or deeper cell polish (`thinkingLevel: MEDIUM`).
- `high`: Stateful mini-apps, custom SVG or canvas visuals, and complex data layouts (`thinkingLevel: HIGH`).
