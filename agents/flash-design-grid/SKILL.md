---
name: flash-design-grid
description: >-
  Generate 1 to 16 distinct live HTML5 websites, UI components, or SVG brand
  logos side by side on an interactive Studio Sheet. Supports keeping favorite
  cards such as 1A and 2B untouched while regenerating all other slots, live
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

Explore 1 to 16 distinct live visual concepts side by side on an interactive Studio Sheet. Lock favorite cards such as `1A` and `2B` to keep them untouched while regenerating all remaining slots, or revise individual cards in place.

## Three Working Prompting Modes

Choose the mode that matches how the user is running Antigravity.

### Mode 1: Antigravity Plugin and MCP App (Zero API Key)

1. Call `open_design_grid` to start the local workspace server and open the interactive Flash Design Grid MCP App in the side pane. Keep Antigravity Desktop users inside the side pane rather than linking out to a separate browser tab.
2. The side pane renders real scaled HTML5 and SVG visual card previews inside strict-CSP `srcdoc` iframes fed incrementally by `app_get_previews`, with an interactive in-pane zoom lightbox, card selection pills, generation tabs, live auto-polling, emerald `Kept` badges, and amber spinner overlays. Voice input and file attachments stay in Antigravity's main chat composer.
3. When the user clicks cards in the side pane and clicks **Send**, the app stages instant spinners on target cards via `app_submit_reply` and sends the text prompt directly to the owning Antigravity chat through `ui/message`.
4. To generate a fresh grid:
   - Call `stage_generation(topic=..., count=N, gen=1, artifact_type="html"|"svg")` first so every target slot spins right away.
   - Plan `N` distinct creative directions (1 to 16) with varied palettes, fonts, and layouts. Use self-contained inline HTML5, CSS, and SVG without external CDN fonts or scripts so previews render cleanly inside the side pane sandbox.
   - Fan out parallel subagents (`invoke_subagent`) using normal signed-in Antigravity quota, or write batches directly.
   - Call `write_design_cell(cell_key=..., content=..., name=..., accent=...)` for each card as it completes. Each card stops spinning and updates live inside the side pane.
5. To keep favorite cards and regenerate the rest (for example, `keep 1A and 2B` or `@1A @1B Keep these and give me more like them`):
   - Call `stage_keep_and_regenerate(keep_keys=["1A", "2B"], instruction=...)`.
   - This locks `1A` and `2B` with green `Kept` badges, starts spinners only on the other slots in the active generation, and returns the HTML or SVG excerpts of the kept cards plus the exact `targets` list.
   - Never overwrite any file in `keep_keys`.
   - Fan out parallel subagents (`invoke_subagent`) to create distinct new variations inspired by `kept_cells` for each key in `targets`, calling `write_design_cell` for every target.

### Mode 2: CLI Environments Without a Side Pane (Zero API Key)

1. When running from a terminal or CLI without an MCP App side pane, call `open_design_grid` to start or reuse the local Studio Sheet at `http://127.0.0.1:8970` (or the next free port) and share the URL so the user can view cards over Server-Sent Events.
2. Note that the standalone local browser tab cannot send prompts back into Antigravity chat automatically without `GEMINI_API_KEY`. On Antigravity Desktop, always stay inside the MCP App side pane instead.
3. Call `stage_generation` or `stage_keep_and_regenerate`, then write each card with `write_design_cell`.
4. If the user submits a follow-up prompt in the local browser dock, read it via `get_pending_replies` or `wait_for_grid_feedback` and execute the returned `plan` (`generate`, `keep_and_regenerate`, `revise`, or `regenerate_all`).

### Mode 3: Standalone Browser Web UI with `GEMINI_API_KEY` (`--live-runner`)

For fast sub-30-second autonomous runs directly from the browser dock without round-tripping through chat:

```bash
export GEMINI_API_KEY="your_api_key_here"
python3 scripts/grid_server.py --dir ./workspace --host 127.0.0.1 --port 8970 --count 16 --live-runner
```

This runs 1 Gemini Planner streaming compact briefs overlapped with up to 8 parallel Gemini Flash builders over the public Gemini Developer API (`https://generativelanguage.googleapis.com/v1beta/models/`). Default model is `gemini-3.8-flash` (`Gemini 3.8 Flash`).

## Reply Routing Rules

Every prompt is classified into one of four modes by `resolve_reply_plan`:

- `generate`: Workspace has 0 ready cells. Generates all visible slots (`1A..1P`).
- `keep_and_regenerate`: User mentions one or more cells (with or without `@`, same-gen like `1A, 1B` or cross-gen like `1A, 2B`) with keep or inspiration phrasing (`keep`, `more like`, `preserve`, `lock`, `retain`, `regenerate the rest`, `replace others`, `inspired by`, `similar to`). Kept cells stay untouched on disk and display a green `Kept` badge with zero spinner. All other slots in the active generation spin immediately and regenerate.
- `revise`: User mentions specific cells without keep phrasing (for example, `@1B make the button emerald` or `make 1C dark mode`). Revises only those specific cells in place.
- `regenerate_all`: Workspace already has ready cells and the prompt has no cell tags (for example, "Now design a minimalist bookstore instead"). Regenerates all slots in the active generation, or in the next generation if the user asks for `gen 2` or `new generation`.

## CLI Usage

```bash
# Generate 16 landing page directions
python3 scripts/run_grid.py "Specialty coffee bar with espresso flights" --dir ./workspace --count 16 --type html

# Generate 9 geometric SVG logos
python3 scripts/run_grid.py "Modular robotics studio logo" --dir ./workspace --count 9 --type svg

# Keep 1A and 2B untouched and regenerate all remaining slots
python3 scripts/run_grid.py --dir ./workspace --keep 1A,2B --gen 2 --instruction "More editorial serif options inspired by 1A and 2B"

# Revise a single cell in place
python3 scripts/run_grid.py --dir ./workspace --revise 1B --instruction "Switch primary button to emerald"

# Export a self-contained static HTML snapshot
python3 scripts/grid_server.py --dir ./workspace --export-snapshot ./workspace/snapshot.html --live-url http://127.0.0.1:8970
```

## Thinking Effort (`--effort low|medium|high`)

- `low` (default): Fast visual exploration, landing pages, logos, and quick copy or palette edits (`thinkingLevel: LOW`).
- `medium`: Interactive client-side widgets such as tabs, calculators, filters, or deeper cell polish (`thinkingLevel: MEDIUM`).
- `high`: Stateful mini-apps, custom SVG or canvas visuals, and complex data layouts (`thinkingLevel: HIGH`).
