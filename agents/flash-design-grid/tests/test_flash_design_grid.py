# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit, MCP stdio lifecycle, and Playwright E2E tests for Flash Design Grid."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from typing import Any, Callable

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import grid_server  # noqa: E402
import run_grid  # noqa: E402


class DeterministicFakeBackend(run_grid.GridBackendAdapter):
    """Deterministic zero-network backend with configurable delay for live spinner testing."""

    backend_label = "Fake Flash"

    def __init__(self, plan_delay_s: float = 0.05, cell_delay_s: float = 0.05) -> None:
        self.plan_delay_s = float(plan_delay_s)
        self.cell_delay_s = float(cell_delay_s)
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._seq = 0

    def _next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def plan_briefs(
        self,
        topic: str,
        expected_ids: list[str],
        artifact_type: str,
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_brief: Callable[[int, dict[str, str], float], None] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.calls.append({"fn": "plan_briefs", "topic": topic, "expected_ids": list(expected_ids)})
        if self.plan_delay_s > 0:
            time.sleep(self.plan_delay_s)
        t0 = time.perf_counter()
        briefs: list[dict[str, str]] = []
        brief_times: dict[str, float] = {}
        emitted: set[str] = set()
        palettes = [
            ("#090d16", "#38bdf8", "Midnight Telemetry"),
            ("#0c1812", "#3fb950", "Emerald Grid"),
            ("#f8f5ef", "#dc2626", "Swiss Paper"),
            ("#141022", "#a855f7", "Violet Studio"),
            ("#101725", "#f59e0b", "Amber Craft"),
            ("#08151f", "#14b8a6", "Teal Horizon"),
            ("#171312", "#fb7185", "Coral Atelier"),
            ("#12161e", "#60a5fa", "Cobalt Split"),
        ]
        for idx, cid in enumerate(expected_ids):
            bg, acc, style_base = palettes[idx % len(palettes)]
            b = {
                "id": cid,
                "name": f"{style_base} {cid}",
                "bg": bg,
                "accent": acc,
                "font": "Inter",
                "widget": f"Hero card for {topic[:36]}",
                "spec": f"bg {bg}, accent {acc}, font Inter",
            }
            tb = round(time.perf_counter() - t0, 3)
            emitted.add(cid)
            brief_times[cid] = tb
            briefs.append(b)
            if on_brief is not None:
                on_brief(idx, b, tb)
        return run_grid._complete_planner_briefs(briefs, emitted, brief_times, expected_ids, t0, on_brief)

    def generate_batch(
        self,
        topic: str,
        out_dir: pathlib.Path,
        batch: list[dict[str, str]],
        artifact_type: str,
        t0: float,
        cell_times_s: dict[str, float],
        on_cell_written: Callable[[str, float], None],
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.calls.append({"fn": "generate_batch", "topic": topic, "ids": [b["id"] for b in batch]})
        ext = "svg" if artifact_type == "svg" else "html"
        written: list[str] = []
        for item in batch:
            if self.cell_delay_s > 0:
                time.sleep(self.cell_delay_s)
            cid = item["id"]
            seq = self._next_seq()
            bg = item.get("bg") or "#0d1117"
            acc = item.get("accent") or "#58a6ff"
            fg = "#111827" if bg.lower().startswith("#f") else "#f0f6fc"
            short_topic = re.sub(r"[<>]", "", topic)[:96]
            if ext == "svg":
                doc = (
                    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 240">'
                    f'<rect width="240" height="240" rx="28" fill="{bg}"/>'
                    f'<circle cx="120" cy="100" r="46" fill="{acc}"/>'
                    f'<text x="120" y="188" text-anchor="middle" fill="{fg}" font-family="sans-serif" font-size="18">{cid} #{seq}</text>'
                    "</svg>"
                )
            else:
                doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>{cid} · {item['name']}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    min-height: 100vh;
    background: {bg};
    color: {fg};
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif;
    padding: 48px 56px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .nav {{ display: flex; justify-content: space-between; align-items: center; font-weight: 700; font-size: 18px; }}
  .pill {{ display: inline-block; padding: 6px 14px; border-radius: 999px; background: {acc}22; border: 1px solid {acc}; color: {acc}; font-size: 14px; font-weight: 700; }}
  h1 {{ font-size: 56px; line-height: 1.08; margin: 22px 0 16px; letter-spacing: -0.02em; }}
  p {{ font-size: 20px; opacity: 0.82; max-width: 720px; }}
  .cta-row {{ display: flex; gap: 14px; margin-top: 28px; }}
  .btn {{ padding: 14px 26px; border-radius: 10px; font-weight: 700; font-size: 16px; border: 1px solid {acc}; background: {acc}; color: #0b0f17; }}
  .btn.alt {{ background: transparent; color: {fg}; }}
  .card {{ margin-top: 32px; padding: 24px; border-radius: 16px; border: 1px solid {acc}55; background: rgba(255,255,255,0.04); display: flex; justify-content: space-between; font-size: 16px; }}
</style>
</head>
<body>
  <div class="nav"><span>{item['name']}</span><span class="pill">{cid} · Build #{seq}</span></div>
  <main>
    <h1>{short_topic}</h1>
    <p>Distinct design variation {cid} crafted in {item['name']} with accent {acc}.</p>
    <div class="cta-row">
      <span class="btn">Launch {cid}</span>
      <span class="btn alt">Inspect Specs</span>
    </div>
    <div class="card"><span>Direction: {item['name']}</span><span>Accent: {acc}</span><span>Build #{seq}</span></div>
  </main>
</body>
</html>
"""
            run_grid._atomic_write_text(out_dir / f"{cid}.{ext}", doc)
            tw = round(time.perf_counter() - t0, 3)
            on_cell_written(cid, tw)
            written.append(cid)
        return {"cells": [b["id"] for b in batch], "written": written, "errors_429": 0}

    def revise_cell(
        self,
        cell_meta: dict[str, Any],
        instruction: str,
        artifact_type: str = "html",
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_progress: Callable[[str], None] | None = None,
        model_override: str = "",
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        if self.cell_delay_s > 0:
            time.sleep(self.cell_delay_s)
        dst_key = str(cell_meta["dst_key"])
        seq = self._next_seq()
        safe_instr = re.sub(r"[<>]", "", instruction)[:96]
        return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><title>{dst_key} Revised</title></head>
<body style="background:#091512;color:#f0f6fc;font-family:sans-serif;padding:48px;">
  <h1>Revised {dst_key} (#{seq})</h1>
  <p>{safe_instr}</p>
</body>
</html>
"""


class PackagingAndComplianceTests(unittest.TestCase):
    """Verify Apache 2.0 headers, plugin manifests, and zero forbidden internal strings."""

    def test_plugin_manifest_and_synced_skills(self) -> None:
        plugin_meta = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin_meta["name"], "flash-design-grid")
        self.assertEqual(plugin_meta["displayName"], "Flash Design Grid")
        self.assertEqual(plugin_meta["license"], "Apache-2.0")
        self.assertEqual(len(plugin_meta["suggestedPrompts"]), 3)

        mcp_cfg = json.loads((ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        srv_cfg = mcp_cfg["mcpServers"]["studio"]
        self.assertEqual(srv_cfg["command"], "python3")
        self.assertIn("${PLUGIN_ROOT}/scripts/mcp_server.py", srv_cfg["args"])
        self.assertIn("${PLUGIN_DATA}/workspace", srv_cfg["args"])
        self.assertTrue((ROOT / "assets" / "logo.svg").is_file())

        root_skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        nested_skill = (ROOT / "skills" / "flash-design-grid" / "SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(root_skill, nested_skill)
        self.assertTrue((ROOT / "LICENSE").is_file())
        self.assertTrue((ROOT / ".gitignore").is_file())

    def test_readme_giget_and_skill_immediate_start_rules(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("gh+git:", readme)
        self.assertIn("gh:GoogleCloudPlatform/devrel-demos/agents/flash-design-grid", readme)

        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        nested = (ROOT / "skills" / "flash-design-grid" / "SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(skill, nested)
        imm_idx = skill.find("Immediate First Action")
        fallback_idx = skill.find("Fallback Modes")
        self.assertGreater(imm_idx, 0, "SKILL.md must open with an Immediate First Action section")
        self.assertGreater(fallback_idx, imm_idx, "Fallback CLI/API modes must appear below Immediate First Action")
        self.assertIn("open_design_grid", skill[:fallback_idx])
        self.assertIn("stage_generation", skill[:fallback_idx])
        self.assertIn("write_file", skill[:fallback_idx])
        self.assertIn("target_paths", skill[:fallback_idx])

    def test_apache_headers_and_no_dotenv_reading(self) -> None:
        for ext in ("*.py", "*.js", "*.css", "*.html"):
            for path in ROOT.rglob(ext):
                if "__pycache__" in path.parts or "workspace" in path.parts:
                    continue
                head = path.read_text(encoding="utf-8")[:600]
                self.assertIn("Copyright 2026 Google LLC", head, f"Missing Apache header in {path}")
                self.assertIn("Apache License", head, f"Missing Apache license notice in {path}")

        grid_src = (SCRIPTS_DIR / "grid_server.py").read_text(encoding="utf-8")
        run_src = (SCRIPTS_DIR / "run_grid.py").read_text(encoding="utf-8")
        self.assertNotIn("load_dotenv", grid_src)
        self.assertNotIn("load_dotenv", run_src)
        self.assertEqual(grid_server.DEFAULT_DOCK_MODEL, "Gemini 3.8 Flash")
        self.assertEqual(run_grid.DEFAULT_GEMINI_MODEL, "gemini-3.8-flash")
        css_src = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        self.assertNotIn("FlashPillMono", css_src)
        self.assertNotIn("woff2", css_src.lower())
        self.assertNotIn("d09GMg", css_src)


class KeepAndRegenerateUnitTests(unittest.TestCase):
    """Fail-to-pass tests for resolve_reply_plan and regenerate_around_keepers."""

    def _make_state(self, gens: dict[int, int], ready: bool = True) -> dict[str, Any]:
        generations = []
        total_ready = 0
        for gen_num, cnt in sorted(gens.items()):
            cells = []
            for i in range(cnt):
                k = f"{gen_num}{grid_server.ALL_LETTERS[i]}"
                st = "ready" if ready else "pending"
                if st == "ready":
                    total_ready += 1
                cells.append({"key": k, "gen": gen_num, "letter": grid_server.ALL_LETTERS[i], "status": st})
            generations.append({"gen": gen_num, "count": cnt, "ready_count": cnt if ready else 0, "cells": cells})
        return {
            "topic": "Test Topic",
            "existing_ready_count": total_ready,
            "generations": generations,
        }

    def test_resolve_reply_plan_all_four_modes(self) -> None:
        # 1. Initial empty grid prompt -> generate all slots
        empty_state = self._make_state({1: 8}, ready=False)
        plan_init = grid_server.resolve_reply_plan(
            {"message": "Design 8 coffee bar landing pages", "gen": 1, "count": 8},
            empty_state,
            default_count=8,
        )
        self.assertEqual(plan_init["mode"], "generate")
        self.assertEqual(plan_init["keep"], [])
        self.assertEqual(plan_init["targets"], [f"1{c}" for c in "ABCDEFGH"])

        # 2. Follow-up prompt with no tags -> regenerate_all
        ready_state = self._make_state({1: 8}, ready=True)
        plan_followup = grid_server.resolve_reply_plan(
            {"message": "Now try a retro synthwave music studio", "gen": 1, "count": 8},
            ready_state,
            default_count=8,
        )
        self.assertEqual(plan_followup["mode"], "regenerate_all")
        self.assertEqual(plan_followup["keep"], [])
        self.assertEqual(plan_followup["targets"], [f"1{c}" for c in "ABCDEFGH"])

        # 3. Same-gen auto-filled keep prompt -> non-destructive Gen 2 carrying 1A, 1B and targeting 2C..2P
        ready_16 = self._make_state({1: 16}, ready=True)
        plan_keep_same = grid_server.resolve_reply_plan(
            {"message": "@1A @1B Keep these and give me more like them", "gen": 1, "count": 16},
            ready_16,
            default_count=16,
        )
        self.assertEqual(plan_keep_same["mode"], "keep_and_regenerate")
        self.assertEqual(plan_keep_same["target_gen"], 2)
        self.assertEqual(plan_keep_same["keep"], ["1A", "1B"])
        self.assertEqual(plan_keep_same["slots"][:4], ["1A", "1B", "2C", "2D"])
        self.assertNotIn("1A", plan_keep_same["targets"])
        self.assertNotIn("1B", plan_keep_same["targets"])
        self.assertEqual(plan_keep_same["targets"], [f"2{c}" for c in "CDEFGHIJKLMNOP"])

        # 4. Cross-gen natural language without @ prefix -> Gen 3 keeping 1A (slot A) and 2D (slot D)
        gen2_state = {
            "topic": "Test Topic",
            "existing_ready_count": 6,
            "generations": [
                {
                    "gen": 1,
                    "count": 4,
                    "ready_count": 4,
                    "own_ready_count": 4,
                    "slots": ["1A", "1B", "1C", "1D"],
                    "cells": [{"key": k, "gen": 1, "origin_gen": 1, "status": "ready"} for k in ("1A", "1B", "1C", "1D")],
                },
                {
                    "gen": 2,
                    "count": 4,
                    "ready_count": 4,
                    "own_ready_count": 2,
                    "kept_keys": ["1A", "1B"],
                    "slots": ["1A", "1B", "2C", "2D"],
                    "cells": [
                        {"key": "1A", "gen": 2, "origin_gen": 1, "status": "ready", "kept": True},
                        {"key": "1B", "gen": 2, "origin_gen": 1, "status": "ready", "kept": True},
                        {"key": "2C", "gen": 2, "origin_gen": 2, "status": "ready", "kept": False},
                        {"key": "2D", "gen": 2, "origin_gen": 2, "status": "ready", "kept": False},
                    ],
                },
            ],
        }
        plan_keep_cross = grid_server.resolve_reply_plan(
            {"message": "keep 1A and 2D", "gen": 2, "count": 4},
            gen2_state,
            default_count=4,
        )
        self.assertEqual(plan_keep_cross["mode"], "keep_and_regenerate")
        self.assertEqual(plan_keep_cross["target_gen"], 3)
        self.assertEqual(plan_keep_cross["keep"], ["1A", "2D"])
        self.assertEqual(plan_keep_cross["slots"], ["1A", "3B", "3C", "2D"])
        self.assertEqual(plan_keep_cross["targets"], ["3B", "3C"])

        # 4b. Round 4: keep 2D and 3C from Gen 3 -> Gen 4 with [4A, 4B, 3C, 2D]
        gen3_state = {
            "topic": "Test Topic",
            "existing_ready_count": 8,
            "generations": gen2_state["generations"]
            + [
                {
                    "gen": 3,
                    "count": 4,
                    "ready_count": 4,
                    "own_ready_count": 2,
                    "kept_keys": ["1A", "2D"],
                    "slots": ["1A", "3B", "3C", "2D"],
                    "cells": [
                        {"key": "1A", "gen": 3, "origin_gen": 1, "status": "ready", "kept": True},
                        {"key": "3B", "gen": 3, "origin_gen": 3, "status": "ready", "kept": False},
                        {"key": "3C", "gen": 3, "origin_gen": 3, "status": "ready", "kept": False},
                        {"key": "2D", "gen": 3, "origin_gen": 2, "status": "ready", "kept": True},
                    ],
                }
            ],
        }
        plan_gen4 = grid_server.resolve_reply_plan(
            {"message": "@2D @3C Keep these and give me more like them", "gen": 3, "count": 4},
            gen3_state,
            default_count=4,
        )
        self.assertEqual(plan_gen4["mode"], "keep_and_regenerate")
        self.assertEqual(plan_gen4["target_gen"], 4)
        self.assertEqual(plan_gen4["keep"], ["2D", "3C"])
        self.assertEqual(plan_gen4["slots"], ["4A", "4B", "3C", "2D"])
        self.assertEqual(plan_gen4["targets"], ["4A", "4B"])

        # 4c. Calling resolve_reply_plan again while Gen 2 is staged (0 own ready cells) reuses Gen 2
        staged_gen2_state = {
            "topic": "Test Topic",
            "existing_ready_count": 4,
            "generations": [
                gen2_state["generations"][0],
                {
                    "gen": 2,
                    "count": 4,
                    "ready_count": 2,
                    "own_ready_count": 0,
                    "kept_keys": ["1A", "1B"],
                    "parent_gen": 1,
                    "slots": ["1A", "1B", "2C", "2D"],
                    "cells": [
                        {"key": "1A", "gen": 2, "origin_gen": 1, "status": "ready", "kept": True},
                        {"key": "1B", "gen": 2, "origin_gen": 1, "status": "ready", "kept": True},
                        {"key": "2C", "gen": 2, "origin_gen": 2, "status": "pending", "kept": False},
                        {"key": "2D", "gen": 2, "origin_gen": 2, "status": "pending", "kept": False},
                    ],
                },
            ],
        }
        plan_reuse = grid_server.resolve_reply_plan(
            {"keep_keys": ["1A", "1B"], "mode": "keep_and_regenerate", "message": "Keep 1A and 1B", "count": 4},
            staged_gen2_state,
            default_count=4,
        )
        self.assertEqual(plan_reuse["target_gen"], 2)
        self.assertEqual(plan_reuse["slots"], ["1A", "1B", "2C", "2D"])
        self.assertEqual(plan_reuse["targets"], ["2C", "2D"])

        # 5. Targeted edit without keep intent -> revise ONLY 1B in place
        plan_revise = grid_server.resolve_reply_plan(
            {"message": "@1B make button emerald", "gen": 1, "count": 8},
            ready_state,
            default_count=8,
        )
        self.assertEqual(plan_revise["mode"], "revise")
        self.assertEqual(plan_revise["keep"], [])
        self.assertEqual(plan_revise["targets"], ["1B"])
        self.assertEqual(plan_revise["target_gen"], 1)

        # 6. Explicit keep_keys must NOT be polluted by target cells mentioned in instruction
        ready_4 = self._make_state({1: 4}, ready=True)
        plan_explicit_keep = grid_server.resolve_reply_plan(
            {
                "keep_keys": ["1A", "1B"],
                "mode": "keep_and_regenerate",
                "message": "Keep 1A and 1B and give me more like them for 1C and 1D",
                "gen": 1,
                "count": 4,
            },
            ready_4,
            default_count=4,
        )
        self.assertEqual(plan_explicit_keep["mode"], "keep_and_regenerate")
        self.assertEqual(plan_explicit_keep["keep"], ["1A", "1B"])
        self.assertEqual(plan_explicit_keep["slots"], ["1A", "1B", "2C", "2D"])
        self.assertEqual(plan_explicit_keep["targets"], ["2C", "2D"])
        self.assertEqual(plan_explicit_keep["target_gen"], 2)

        # 7. Natural language keep-vs-target clause split
        plan_clause_split = grid_server.resolve_reply_plan(
            {
                "message": "Keep 1A and 1B and regenerate 1C and 1D",
                "gen": 1,
                "count": 4,
            },
            ready_4,
            default_count=4,
        )
        self.assertEqual(plan_clause_split["mode"], "keep_and_regenerate")
        self.assertEqual(plan_clause_split["keep"], ["1A", "1B"])
        self.assertEqual(plan_clause_split["slots"], ["1A", "1B", "2C", "2D"])
        self.assertEqual(plan_clause_split["targets"], ["2C", "2D"])

        # 8. Keep-vs-target split with "rewrite" verb and earlier "for" in keep clause
        plan_rewrite_split = grid_server.resolve_reply_plan(
            {
                "message": "Keep 1A for layout and 1B untouched, then rewrite 1C and 1D",
                "gen": 1,
                "count": 4,
            },
            ready_4,
            default_count=4,
        )
        self.assertEqual(plan_rewrite_split["mode"], "keep_and_regenerate")
        self.assertEqual(plan_rewrite_split["keep"], ["1A", "1B"])
        self.assertEqual(plan_rewrite_split["slots"], ["1A", "1B", "2C", "2D"])
        self.assertEqual(plan_rewrite_split["targets"], ["2C", "2D"])

    def test_regenerate_around_keepers_preserves_gen1_and_spawns_gen2_gen3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = pathlib.Path(tmp)
            backend = DeterministicFakeBackend(plan_delay_s=0.01, cell_delay_s=0.01)

            # Round 1: Gen 1 (1A, 1B, 1C, 1D)
            run_grid.run_design_grid(
                topic="Coffee bar",
                out_dir=out_dir,
                count=4,
                gen=1,
                backend=backend,
            )
            gen1_hashes = {
                k: hashlib.sha256((out_dir / f"{k}.html").read_bytes()).hexdigest()
                for k in ("1A", "1B", "1C", "1D")
            }

            # Round 2: Keep 1A and 1B -> spawns Gen 2 with [1A, 1B, 2C, 2D], leaving 1C & 1D untouched!
            st1 = grid_server.scan_workspace_state(out_dir, default_count=4)
            plan2 = grid_server.resolve_reply_plan(
                {"message": "keep 1A and 1B and explore warmer espresso tones", "gen": 1, "count": 4},
                st1,
                default_count=4,
            )
            self.assertEqual(plan2["target_gen"], 2)
            self.assertEqual(plan2["slots"], ["1A", "1B", "2C", "2D"])
            self.assertEqual(plan2["targets"], ["2C", "2D"])

            res2 = run_grid.regenerate_around_keepers(
                out_dir=out_dir,
                keep_keys=plan2["keep"],
                target_keys=plan2["targets"],
                instruction=plan2["instruction"],
                backend=backend,
                target_gen=plan2["target_gen"],
                slots=plan2["slots"],
                parent_gen=plan2["parent_gen"],
            )
            self.assertEqual(res2["generation"], 2)
            self.assertEqual(res2["kept_keys"], ["1A", "1B"])
            self.assertEqual(res2["regenerated_cells"], ["2C", "2D"])
            self.assertEqual(res2["slots"], ["1A", "1B", "2C", "2D"])

            # ALL of Gen 1 (1A, 1B, 1C, 1D) must remain 100% byte-identical on disk!
            for k, sha in gen1_hashes.items():
                self.assertEqual(hashlib.sha256((out_dir / f"{k}.html").read_bytes()).hexdigest(), sha)
            self.assertTrue((out_dir / "2C.html").is_file())
            self.assertTrue((out_dir / "2D.html").is_file())
            self.assertIn(b"warmer espresso tones", (out_dir / "2C.html").read_bytes())

            # Round 3: Keep 1A and 2D -> spawns Gen 3 with [1A, 3B, 3C, 2D]
            st2 = grid_server.scan_workspace_state(out_dir, default_count=4)
            self.assertEqual([g["gen"] for g in st2["generations"]], [1, 2])
            self.assertEqual([c["key"] for c in st2["generations"][1]["cells"]], ["1A", "1B", "2C", "2D"])
            self.assertEqual(st2["generations"][1]["kept_keys"], ["1A", "1B"])

            pre_2c_sha = hashlib.sha256((out_dir / "2C.html").read_bytes()).hexdigest()
            pre_2d_sha = hashlib.sha256((out_dir / "2D.html").read_bytes()).hexdigest()
            plan3 = grid_server.resolve_reply_plan(
                {"message": "keep 1A and 2D and try Nordic minimalist layouts", "gen": 2, "count": 4},
                st2,
                default_count=4,
            )
            self.assertEqual(plan3["target_gen"], 3)
            self.assertEqual(plan3["slots"], ["1A", "3B", "3C", "2D"])
            self.assertEqual(plan3["targets"], ["3B", "3C"])

            res3 = run_grid.regenerate_around_keepers(
                out_dir=out_dir,
                keep_keys=plan3["keep"],
                target_keys=plan3["targets"],
                instruction=plan3["instruction"],
                backend=backend,
                target_gen=plan3["target_gen"],
                slots=plan3["slots"],
                parent_gen=plan3["parent_gen"],
            )
            self.assertEqual(res3["generation"], 3)
            self.assertEqual(res3["slots"], ["1A", "3B", "3C", "2D"])
            self.assertEqual(res3["regenerated_cells"], ["3B", "3C"])

            # Gen 1 (1A-1D) AND Gen 2 (2C, 2D) stay 100% byte-identical on disk!
            for k, sha in gen1_hashes.items():
                self.assertEqual(hashlib.sha256((out_dir / f"{k}.html").read_bytes()).hexdigest(), sha)
            self.assertEqual(hashlib.sha256((out_dir / "2C.html").read_bytes()).hexdigest(), pre_2c_sha)
            self.assertEqual(hashlib.sha256((out_dir / "2D.html").read_bytes()).hexdigest(), pre_2d_sha)
            self.assertTrue((out_dir / "3B.html").is_file())
            self.assertTrue((out_dir / "3C.html").is_file())

    def test_concurrent_8way_write_design_cell_manifest_safety(self) -> None:
        import concurrent.futures
        import mcp_server

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp)
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=watch_dir, host="127.0.0.1", port=0, default_count=8)
            try:
                server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "stage_generation", "arguments": {"topic": "Parallel Stress", "count": 8, "gen": 1}},
                    }
                )
                keys = [f"1{ch}" for ch in "ABCDEFGH"]

                def write_one(cid: str) -> dict[str, Any]:
                    resp = server.handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": ord(cid[1]),
                            "method": "tools/call",
                            "params": {
                                "name": "write_design_cell",
                                "arguments": {
                                    "cell_key": cid,
                                    "name": f"Parallel Card {cid}",
                                    "accent": "#3fb950",
                                    "content": f"<!DOCTYPE html><html><body><h1>Card {cid}</h1></body></html>",
                                },
                            },
                        }
                    )
                    assert resp is not None
                    return resp["result"]

                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    results = list(pool.map(write_one, keys))
                for r in results:
                    self.assertFalse(r.get("isError", False))

                manifest = grid_server._read_manifest(watch_dir)
                for cid in keys:
                    self.assertTrue((watch_dir / f"{cid}.html").is_file())
                    self.assertEqual(manifest["briefs"][cid]["name"], f"Parallel Card {cid}")
                    self.assertEqual(manifest["revisions"][cid], 1)
                state = server._full_state()
                self.assertEqual(state["generations"][0]["ready_count"], 8)
                self.assertEqual(state["worker_run"]["phase"], "done")
            finally:
                server.shutdown()

    def test_direct_file_write_wakes_long_poll_instantly(self) -> None:
        import mcp_server

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp)
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=watch_dir, port=0, default_count=4)
            try:
                stage_resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "stage_generation",
                            "arguments": {"topic": "Vancouver Coffee", "count": 4, "gen": 1, "artifact_type": "html"},
                        },
                    }
                )
                assert stage_resp is not None
                sc = stage_resp["result"]["structuredContent"]
                self.assertEqual(pathlib.Path(sc["watch_dir"]).resolve(), watch_dir.resolve())
                self.assertEqual(sorted(sc["target_paths"].keys()), ["1A", "1B", "1C", "1D"])
                self.assertEqual(pathlib.Path(sc["target_paths"]["1A"]).resolve(), (watch_dir / "1A.html").resolve())

                # Initial preview fetch returns current state_version
                init_p = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "app_get_previews", "arguments": {"gen": 1, "known_mtimes": {}}},
                    }
                )
                assert init_p is not None
                init_sc = init_p["result"]["structuredContent"]
                self.assertIn("state_version", init_sc)
                ver0 = int(init_sc["state_version"])

                # Start long-poll waiting up to 1500ms for a change; write 1A.html directly after 80ms
                result_box: dict[str, Any] = {}

                def run_long_poll() -> None:
                    resp = server.handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {
                                "name": "app_get_previews",
                                "arguments": {
                                    "gen": 1,
                                    "known_mtimes": {},
                                    "wait_ms": 1500,
                                    "since_version": ver0,
                                },
                            },
                        }
                    )
                    result_box["t_done"] = time.monotonic()
                    result_box["resp"] = resp

                t_poll = threading.Thread(target=run_long_poll, daemon=True)
                t_poll.start()
                time.sleep(0.08)
                t_write = time.monotonic()
                pathlib.Path(sc["target_paths"]["1A"]).write_text(
                    "<!DOCTYPE html><html><head><title>1A · Cedar Mist Coffee</title></head>"
                    "<body><h1>Cedar Mist</h1></body></html>",
                    encoding="utf-8",
                )
                t_poll.join(timeout=2.0)
                self.assertIn("resp", result_box)
                wake_ms = (result_box["t_done"] - t_write) * 1000.0
                self.assertLess(wake_ms, 450.0, f"Long-poll took {wake_ms:.1f}ms instead of waking instantly")

                psc = result_box["resp"]["result"]["structuredContent"]
                self.assertIn("1A", psc["previews"])
                self.assertIn("Cedar Mist", psc["previews"]["1A"])
                cells_by_key = {c["key"]: c for c in psc["state"]["generations"][0]["cells"]}
                self.assertEqual(cells_by_key["1A"]["status"], "ready")
                self.assertEqual(cells_by_key["1A"]["name"], "Cedar Mist Coffee")
                workers_by_key = {w["key"]: w for w in psc["state"]["worker_run"]["workers"]}
                self.assertEqual(workers_by_key["1A"]["status"], "DONE")
                self.assertNotEqual(workers_by_key["1B"]["status"], "DONE")

                # Verify stage_keep_and_regenerate also returns watch_dir + target_paths for Gen 2
                for k in ("1B", "1C", "1D"):
                    pathlib.Path(sc["target_paths"][k]).write_text(
                        f"<!DOCTYPE html><html><head><title>Style {k}</title></head><body><h1>{k}</h1></body></html>",
                        encoding="utf-8",
                    )
                keep_resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {
                            "name": "stage_keep_and_regenerate",
                            "arguments": {"keep_keys": ["1A", "1B"], "instruction": "More warm wood"},
                        },
                    }
                )
                assert keep_resp is not None
                ksc = keep_resp["result"]["structuredContent"]
                self.assertEqual(pathlib.Path(ksc["watch_dir"]).resolve(), watch_dir.resolve())
                self.assertEqual(sorted(ksc["target_paths"].keys()), ["2C", "2D"])
                self.assertEqual(pathlib.Path(ksc["target_paths"]["2C"]).resolve(), (watch_dir / "2C.html").resolve())
            finally:
                server.shutdown()


class McpServerSubprocessTests(unittest.TestCase):
    """Real subprocess stdio JSON-RPC 2.0 MCP server protocol and lifecycle test."""

    def test_mcp_stdio_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "mcp_server.py"),
                    "--workspace",
                    tmp,
                    "--port",
                    "0",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            assert proc.stdin is not None and proc.stdout is not None

            def send_rpc(req: dict[str, Any]) -> dict[str, Any]:
                proc.stdin.write(json.dumps(req) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                self.assertTrue(line, "Expected JSON-RPC response line from MCP server")
                return json.loads(line)

            try:
                # 1. initialize
                init_resp = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "clientInfo": {"name": "test-client", "version": "1.0.0"},
                            "capabilities": {},
                        },
                    }
                )
                self.assertEqual(init_resp["result"]["protocolVersion"], "2025-03-26")
                self.assertIn("tools", init_resp["result"]["capabilities"])
                self.assertIn("resources", init_resp["result"]["capabilities"])

                # Notification (no reply) + ping
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
                proc.stdin.flush()
                ping_resp = send_rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
                self.assertEqual(ping_resp["result"], {})

                # 2. tools/list
                tools_resp = send_rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
                tools = {t["name"]: t for t in tools_resp["result"]["tools"]}
                for req_tool in (
                    "open_design_grid",
                    "get_grid_state",
                    "stage_generation",
                    "stage_keep_and_regenerate",
                    "write_design_cell",
                    "get_pending_replies",
                    "wait_for_grid_feedback",
                    "reset_grid",
                    "app_submit_reply",
                    "app_get_previews",
                ):
                    self.assertIn(req_tool, tools)
                open_meta = tools["open_design_grid"]["_meta"]
                self.assertEqual(open_meta["ui"]["resourceUri"], "ui://flash-design-grid/studio.html")
                aux_entry = open_meta["com.google.antigravity/ui"]["entrypoints"][0]
                self.assertEqual(aux_entry["type"], "aux_pane")
                self.assertEqual(aux_entry["tabKey"], "resourceUri")
                self.assertEqual(tools["app_submit_reply"]["_meta"]["ui"]["visibility"], ["app"])
                self.assertEqual(tools["app_get_previews"]["_meta"]["ui"]["visibility"], ["app"])

                # 3. resources/list and resources/read
                res_list = send_rpc({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
                self.assertEqual(res_list["result"]["resources"][0]["uri"], "ui://flash-design-grid/studio.html")
                self.assertEqual(res_list["result"]["resources"][0]["mimeType"], "text/html;profile=mcp-app")

                res_read = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "resources/read",
                        "params": {"uri": "ui://flash-design-grid/studio.html"},
                    }
                )
                app_content = res_read["result"]["contents"][0]
                app_html = app_content["text"]
                self.assertEqual(app_content["mimeType"], "text/html;profile=mcp-app")
                self.assertEqual(app_content["_meta"], {"ui": {"prefersBorder": False}})
                self.assertNotIn("<form", app_html.lower())
                self.assertNotIn("localStorage", app_html)
                self.assertNotIn("openFullBtn", app_html)
                self.assertNotIn("Open Full Studio", app_html)
                self.assertNotIn("ui/open-link", app_html)
                self.assertNotIn("micBtn", app_html)
                self.assertIn("2026-01-26", app_html)
                self.assertIn("ui/message", app_html)
                self.assertIn("ui/initialize", app_html)
                self.assertIn("app_get_previews", app_html)

                # 4. open_design_grid -> live HTTP 200
                open_resp = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "tools/call",
                        "params": {"name": "open_design_grid", "arguments": {"topic": "Coffee Studio", "count": 4}},
                    }
                )
                live_url = open_resp["result"]["structuredContent"]["live_url"]
                with urllib.request.urlopen(live_url, timeout=5) as http_resp:
                    self.assertEqual(http_resp.status, 200)

                # 5. stage_generation + write_design_cell
                stage_resp = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {
                            "name": "stage_generation",
                            "arguments": {"topic": "Coffee Studio", "count": 4, "gen": 1},
                        },
                    }
                )
                self.assertEqual(stage_resp["result"]["structuredContent"]["targets"], ["1A", "1B", "1C", "1D"])

                for cid in ("1A", "1B", "1C", "1D"):
                    w_resp = send_rpc(
                        {
                            "jsonrpc": "2.0",
                            "id": 10 + ord(cid[1]),
                            "method": "tools/call",
                            "params": {
                                "name": "write_design_cell",
                                "arguments": {
                                    "cell_key": cid,
                                    "name": f"Style {cid}",
                                    "content": f"<!DOCTYPE html><html><body><h1>Card {cid}</h1></body></html>",
                                },
                            },
                        }
                    )
                    self.assertFalse(w_resp["result"].get("isError", False))

                # 5b. app_get_previews returns HTML previews incrementally and skips unchanged cells
                prev_resp = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 85,
                        "method": "tools/call",
                        "params": {"name": "app_get_previews", "arguments": {"gen": 1, "known_mtimes": {}}},
                    }
                )
                prev_sc = prev_resp["result"]["structuredContent"]
                self.assertEqual(sorted(prev_sc["previews"].keys()), ["1A", "1B", "1C", "1D"])
                self.assertIn("Card 1A", prev_sc["previews"]["1A"])
                self.assertEqual(prev_sc["removed"], [])
                self.assertEqual(prev_sc["preview_kinds"]["1A"], "html")
                tokens = dict(prev_sc["preview_mtimes"])

                prev_cached = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 86,
                        "method": "tools/call",
                        "params": {"name": "app_get_previews", "arguments": {"gen": 1, "known_mtimes": tokens}},
                    }
                )
                self.assertEqual(prev_cached["result"]["structuredContent"]["previews"], {})
                self.assertEqual(prev_cached["result"]["structuredContent"]["removed"], [])

                # Rewriting 1C triggers only 1C in the next incremental fetch
                send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 87,
                        "method": "tools/call",
                        "params": {
                            "name": "write_design_cell",
                            "arguments": {
                                "cell_key": "1C",
                                "name": "Style 1C Revised",
                                "content": "<!DOCTYPE html><html><body><h1>Card 1C Updated</h1></body></html>",
                            },
                        },
                    }
                )
                prev_delta = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 88,
                        "method": "tools/call",
                        "params": {"name": "app_get_previews", "arguments": {"gen": 1, "known_mtimes": tokens}},
                    }
                )
                self.assertEqual(list(prev_delta["result"]["structuredContent"]["previews"].keys()), ["1C"])
                self.assertIn("Card 1C Updated", prev_delta["result"]["structuredContent"]["previews"]["1C"])

                # 6. stage_keep_and_regenerate -> spawns non-destructive Gen 2 with [1A, 1B, 2C, 2D]
                keep_resp = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 90,
                        "method": "tools/call",
                        "params": {
                            "name": "stage_keep_and_regenerate",
                            "arguments": {
                                "keep_keys": ["1A", "1B"],
                                "instruction": "Keep 1A and 1B and explore darker themes",
                                "gen": 1,
                                "count": 4,
                            },
                        },
                    }
                )
                keep_sc = keep_resp["result"]["structuredContent"]
                self.assertEqual(keep_sc["generation"], 2)
                self.assertEqual(keep_sc["target_gen"], 2)
                self.assertEqual(keep_sc["keep_keys"], ["1A", "1B"])
                self.assertEqual(keep_sc["targets"], ["2C", "2D"])
                self.assertEqual(keep_sc["target_keys"], ["2C", "2D"])
                self.assertEqual(keep_sc["slots"], ["1A", "1B", "2C", "2D"])
                self.assertEqual([c["key"] for c in keep_sc["kept_cells"]], ["1A", "1B"])
                self.assertIn("Card 1A", keep_sc["kept_cells"][0]["excerpt"])

                # 6b. app_get_previews(gen=2) returns carried-over 1A/1B even before 2C/2D are written
                prev_gen2 = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 905,
                        "method": "tools/call",
                        "params": {"name": "app_get_previews", "arguments": {"gen": 2, "known_mtimes": {}}},
                    }
                )
                prev_gen2_sc = prev_gen2["result"]["structuredContent"]
                self.assertEqual(sorted(prev_gen2_sc["previews"].keys()), ["1A", "1B"])
                gen2_meta = prev_gen2_sc["state"]["generations"][1]
                self.assertEqual(gen2_meta["gen"], 2)
                self.assertEqual(gen2_meta["ready_count"], 2)
                self.assertEqual(gen2_meta["count"], 4)
                self.assertEqual([c["key"] for c in gen2_meta["cells"]], ["1A", "1B", "2C", "2D"])

                # 7. get_grid_state
                state_resp = send_rpc(
                    {"jsonrpc": "2.0", "id": 91, "method": "tools/call", "params": {"name": "get_grid_state", "arguments": {}}}
                )
                self.assertEqual(state_resp["result"]["structuredContent"]["kept_keys"], ["1A", "1B"])

                # 8. reset_grid
                reset_resp = send_rpc(
                    {"jsonrpc": "2.0", "id": 92, "method": "tools/call", "params": {"name": "reset_grid", "arguments": {}}}
                )
                self.assertEqual(reset_resp["result"]["structuredContent"]["existing_ready_count"], 0)

                # 9. app_get_previews reports previously known keys as removed after reset
                prev_after_reset = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 93,
                        "method": "tools/call",
                        "params": {"name": "app_get_previews", "arguments": {"known_mtimes": tokens}},
                    }
                )
                self.assertEqual(prev_after_reset["result"]["structuredContent"]["removed"], ["1A", "1B", "1C", "1D"])

                # 10. SVG cells are wrapped cleanly via wrap_svg_preview_html
                svg_resp = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 94,
                        "method": "tools/call",
                        "params": {
                            "name": "write_design_cell",
                            "arguments": {
                                "cell_key": "1A",
                                "artifact_type": "svg",
                                "name": "Orbit Logo",
                                "content": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><circle cx="50" cy="50" r="40" fill="#3fb950"/></svg>',
                            },
                        },
                    }
                )
                self.assertFalse(svg_resp["result"].get("isError", False))
                svg_prev = send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 95,
                        "method": "tools/call",
                        "params": {"name": "app_get_previews", "arguments": {"gen": 1, "known_mtimes": {}}},
                    }
                )
                svg_sc = svg_prev["result"]["structuredContent"]
                self.assertEqual(svg_sc["preview_kinds"]["1A"], "svg")
                self.assertIn("svg-stage", svg_sc["previews"]["1A"])
                self.assertIn("<circle", svg_sc["previews"]["1A"])
            finally:
                if proc.stdin is not None:
                    proc.stdin.close()
                proc.wait(timeout=5)
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()


class PlaywrightBrowserE2ETests(unittest.TestCase):
    """Real Chromium Playwright tests at 1440x900 and 390x844 (2x DPR) verifying live spinners and keep flows."""

    def test_full_browser_flows_and_live_spinners(self) -> None:
        from playwright.sync_api import sync_playwright

        screenshot_dir_env = os.environ.get("FDG_SCREENSHOT_DIR", "").strip()
        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp) / "workspace"
            shot_dir = pathlib.Path(screenshot_dir_env) if screenshot_dir_env else (pathlib.Path(tmp) / "shots")
            shot_dir.mkdir(parents=True, exist_ok=True)

            backend = DeterministicFakeBackend(plan_delay_s=0.35, cell_delay_s=0.35)
            srv = grid_server.StudioSheetServer(
                watch_dir=watch_dir,
                host="127.0.0.1",
                port=0,
                default_count=8,
                enable_live_runner=True,
                backend=backend,
            )
            port = srv.start()
            base_url = f"http://127.0.0.1:{port}"
            console_errors: list[str] = []
            page_errors: list[str] = []

            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
                    page = ctx.new_page()
                    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda err: page_errors.append(str(err)))

                    page.goto(base_url, wait_until="networkidle")
                    page.wait_for_selector("#bottomPromptInput")

                    # Check zero horizontal overflow on desktop
                    overflow_desk = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth")
                    self.assertFalse(overflow_desk, "Desktop viewport has horizontal overflow")

                    # --- Flow A: Start empty -> generate 8 coffee bar landing pages ---
                    page.click("#bottomPromptInput")
                    page.keyboard.type("Design 8 coffee bar landing pages")
                    page.click("#sendReplyBtn")

                    # Verify instant spinners appear while runner is in flight
                    page.wait_for_selector('.tile[data-regenerating="true"] .tile-regen-overlay .tile-spinner', timeout=3000)
                    spin_count_a = page.locator('.tile[data-regenerating="true"] .tile-spinner').count()
                    self.assertGreaterEqual(spin_count_a, 1)

                    # Wait for all 8 Gen 1 cards to become ready with zero overlays
                    page.wait_for_function(
                        "() => document.querySelectorAll('#designGrid iframe.cell-iframe').length === 8 && "
                        "document.querySelectorAll('#designGrid .tile-regen-overlay').length === 0",
                        timeout=15000,
                    )
                    self.assertIn("coffee bar", (watch_dir / "1A.html").read_text(encoding="utf-8").lower())

                    # --- Flow B: Untagged follow-up -> regenerate all 8 cards ---
                    page.click("#bottomPromptInput")
                    page.keyboard.type("Now try a retro synthwave music studio")
                    page.click("#sendReplyBtn")

                    page.wait_for_selector('.tile[data-regenerating="true"] .tile-regen-overlay .tile-spinner', timeout=3000)
                    page.wait_for_function(
                        "() => document.querySelectorAll('#designGrid .tile-regen-overlay').length === 0 && "
                        "document.getElementById('agentStatusBar').dataset.phase === 'done'",
                        timeout=15000,
                    )
                    self.assertIn("synthwave", (watch_dir / "1A.html").read_text(encoding="utf-8").lower())
                    self.assertIn("synthwave", (watch_dir / "1H.html").read_text(encoding="utf-8").lower())

                    # --- Flow C: Click 1A & 1B -> non-destructive Gen 2 carrying 1A/1B + new 2C..2H ---
                    gen1_hashes = {
                        f"1{ch}": hashlib.sha256((watch_dir / f"1{ch}.html").read_bytes()).hexdigest()
                        for ch in "ABCDEFGH"
                    }
                    page.evaluate("() => { window.__ref1A = document.querySelector('.tile[data-tile-key=\"1A\"] iframe.cell-iframe'); }")
                    page.click('.tile[data-tile-key="1A"]')
                    page.click('.tile[data-tile-key="1B"]')
                    auto_text = page.evaluate("() => document.getElementById('bottomPromptInput').value")
                    self.assertEqual(auto_text, "@1A @1B Keep these and give me more like them")
                    page.click("#sendReplyBtn")

                    # Verify IMMEDIATELY while runner is in flight:
                    # Auto-switched to Gen 2 with 1A/1B kept (ZERO spinner, same iframe node!), 2C..2H spinning!
                    page.wait_for_selector('.gen-tab.active[data-gen-num="2"]', timeout=4000)
                    page.wait_for_selector('.tile[data-tile-key="1A"][data-kept="true"]', timeout=4000)
                    page.wait_for_selector('.tile[data-tile-key="1B"][data-kept="true"]', timeout=4000)
                    page.wait_for_selector('.tile[data-tile-key="2C"][data-regenerating="true"] .tile-spinner', timeout=4000)

                    same_1a_iframe = page.evaluate(
                        "() => window.__ref1A !== null && window.__ref1A === document.querySelector('.tile[data-tile-key=\"1A\"] iframe.cell-iframe')"
                    )
                    self.assertTrue(same_1a_iframe, "Kept 1A iframe must stay mounted in place across Gen 1 -> Gen 2 with zero reload")

                    for k_kept in ("1A", "1B"):
                        self.assertEqual(page.locator(f'.tile[data-tile-key="{k_kept}"] .tile-regen-overlay').count(), 0)
                        self.assertTrue(page.locator(f'.tile[data-tile-key="{k_kept}"] .kept-pill').is_visible())

                    for other_key in ("2C", "2D", "2E", "2F", "2G", "2H"):
                        self.assertGreaterEqual(
                            page.locator(f'.tile[data-tile-key="{other_key}"] .tile-regen-overlay .tile-spinner').count(),
                            1,
                            f"New Gen 2 card {other_key} should be spinning",
                        )

                    # Header timing badge must reflect live in-flight progress (not stale previous timing)
                    timing_badge_running = page.locator("#splitTimingBadge").evaluate("el => el.classList.contains('running')")
                    timing_badge_txt = page.locator("#splitTimingBadge").inner_text()
                    self.assertTrue(timing_badge_running, "Header timing badge should show .running during live build")
                    self.assertIn("done", timing_badge_txt.lower(), f"Expected live progress in header badge, got: {timing_badge_txt}")

                    # Capture 2x PNG desktop screenshot during live spinning state
                    page.screenshot(path=str(shot_dir / "fdg-public-desktop-spinning.png"), full_page=False)

                    # Wait for Gen 2 keep-and-regenerate run to finish
                    page.wait_for_function(
                        "() => document.querySelectorAll('#designGrid .tile-regen-overlay').length === 0 && "
                        "document.getElementById('agentStatusBar').dataset.phase === 'done' && "
                        "document.querySelectorAll('#designGrid iframe.cell-iframe').length === 8",
                        timeout=15000,
                    )
                    timing_badge_done = page.locator("#splitTimingBadge").inner_text()
                    self.assertIn("Total:", timing_badge_done)

                    # ALL 8 Gen 1 files on disk (including 1C..1H!) must remain 100% byte-identical!
                    for k_g1, sha_g1 in gen1_hashes.items():
                        self.assertEqual(hashlib.sha256((watch_dir / f"{k_g1}.html").read_bytes()).hexdigest(), sha_g1)
                    for k_g2 in ("2C", "2D", "2E", "2F", "2G", "2H"):
                        self.assertTrue((watch_dir / f"{k_g2}.html").is_file())

                    # Flow D: Cross-gen keep 1A and 2D -> spawns Gen 3 keeping 1A (slot A) and 2D (slot D)
                    pre_2d_sha = hashlib.sha256((watch_dir / "2D.html").read_bytes()).hexdigest()
                    page.click("#bottomPromptInput")
                    page.keyboard.type("keep 1A and 2D and give me more like them")
                    page.click("#sendReplyBtn")
                    page.wait_for_selector('.gen-tab.active[data-gen-num="3"]', timeout=4000)
                    page.wait_for_selector('.tile[data-tile-key="1A"][data-kept="true"]', timeout=4000)
                    page.wait_for_selector('.tile[data-tile-key="2D"][data-kept="true"]', timeout=4000)
                    page.wait_for_selector('.tile[data-tile-key="3B"][data-regenerating="true"] .tile-spinner', timeout=4000)
                    page.wait_for_function(
                        "() => document.querySelectorAll('#designGrid .tile-regen-overlay').length === 0 && "
                        "document.getElementById('agentStatusBar').dataset.phase === 'done'",
                        timeout=15000,
                    )
                    self.assertEqual(hashlib.sha256((watch_dir / "2D.html").read_bytes()).hexdigest(), pre_2d_sha)
                    self.assertTrue((watch_dir / "3B.html").is_file())
                    self.assertTrue((watch_dir / "3C.html").is_file())

                    # Capture 2x PNG desktop screenshot after completion
                    page.screenshot(path=str(shot_dir / "fdg-public-desktop-done.png"), full_page=False)
                    ctx.close()

                    # --- Mobile 390x844 (2x DPR) Verification ---
                    mctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
                    mpage = mctx.new_page()
                    mpage.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                    mpage.on("pageerror", lambda err: page_errors.append(str(err)))
                    mpage.goto(base_url, wait_until="networkidle")
                    mpage.wait_for_selector('.gen-tab[data-gen-num="2"]', timeout=5000)
                    mpage.click('.gen-tab[data-gen-num="2"]')
                    mpage.wait_for_selector('.tile[data-tile-key="2C"]', timeout=5000)

                    # Initial hydration must not flash completed cards with .is-just-done
                    just_done_on_load = mpage.locator("#designGrid .tile.is-just-done").count()
                    self.assertEqual(just_done_on_load, 0, "Fresh page hydration must not flash .is-just-done")

                    overflow_mob = mpage.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth")
                    self.assertFalse(overflow_mob, "Mobile 390x844 viewport has horizontal overflow")

                    mpage.screenshot(path=str(shot_dir / "fdg-public-mobile-done.png"), full_page=False)
                    mctx.close()
                    browser.close()
            finally:
                srv.stop()

            self.assertEqual(console_errors, [], f"Browser console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Browser page errors: {page_errors}")


class McpAppStrictCspPlaywrightTests(unittest.TestCase):
    """Fail-to-pass Playwright test matching Antigravity 2.39.0 strict CSP and opaque iframe sandbox."""

    EXACT_HOST_CSP = (
        "default-src 'none'; "
        "script-src 'unsafe-inline' 'wasm-unsafe-eval'; "
        "worker-src blob:; "
        "style-src 'unsafe-inline'; "
        "img-src data: blob:; "
        "font-src data:; "
        "media-src data: blob:; "
        "connect-src 'none'; "
        "frame-src 'none'; "
        "base-uri 'none'; "
        "object-src 'none'; "
        "form-action 'none'"
    )

    def test_mcp_app_side_pane_strict_csp_and_visual_previews(self) -> None:
        import mcp_server
        from playwright.sync_api import sync_playwright

        screenshot_dir_env = os.environ.get("FDG_SCREENSHOT_DIR", "").strip()
        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp) / "workspace"
            shot_dir = pathlib.Path(screenshot_dir_env) if screenshot_dir_env else (pathlib.Path(tmp) / "shots")
            shot_dir.mkdir(parents=True, exist_ok=True)

            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=watch_dir, host="127.0.0.1", port=0, default_count=4)
            try:
                backend = DeterministicFakeBackend(plan_delay_s=0.0, cell_delay_s=0.0)
                run_grid.run_design_grid(
                    topic="Artisan Espresso Lab",
                    out_dir=watch_dir,
                    count=4,
                    gen=1,
                    backend=backend,
                )
                open_res = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "open_design_grid", "arguments": {"topic": "Artisan Espresso Lab", "count": 4}},
                    }
                )
                assert open_res is not None
                initial_tool_result = open_res["result"]

                read_res = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "resources/read",
                        "params": {"uri": "ui://flash-design-grid/studio.html"},
                    }
                )
                assert read_res is not None
                raw_app_html = read_res["result"]["contents"][0]["text"]

                # Replicate Antigravity buildMcpAppDocument exactly (prepends CSP meta before app HTML).
                app_doc = (
                    "<!DOCTYPE html><html><head>"
                    f'<meta http-equiv="Content-Security-Policy" content="{self.EXACT_HOST_CSP}">'
                    + raw_app_html
                )

                host_events: dict[str, Any] = {
                    "initialize": None,
                    "initialized": False,
                    "model_context": [],
                    "messages": [],
                    "tool_calls": [],
                    "in_flight": 0,
                    "max_in_flight": 0,
                    "csp_violations": [],
                    "force_message_error": False,
                }
                lock = threading.Lock()

                def bridge_call_tool(name: str, arguments_json: str) -> str:
                    with lock:
                        host_events["in_flight"] += 1
                        host_events["max_in_flight"] = max(host_events["max_in_flight"], host_events["in_flight"])
                        host_events["tool_calls"].append(name)
                    try:
                        args = json.loads(arguments_json) if arguments_json else {}
                        resp = server.handle_request(
                            {
                                "jsonrpc": "2.0",
                                "id": 100,
                                "method": "tools/call",
                                "params": {"name": name, "arguments": args},
                            }
                        )
                        assert resp is not None
                        return json.dumps(resp.get("result") or {})
                    finally:
                        with lock:
                            host_events["in_flight"] -= 1

                def bridge_record(kind: str, payload_json: str) -> str:
                    data = json.loads(payload_json) if payload_json else {}
                    with lock:
                        if kind == "initialize":
                            host_events["initialize"] = data
                            return json.dumps(
                                {
                                    "protocolVersion": "2026-01-26",
                                    "hostInfo": {"name": "antigravity-harness", "version": "2.39.0"},
                                    "hostCapabilities": {
                                        "openLinks": {},
                                        "message": {"text": {}},
                                        "serverTools": {},
                                        "updateModelContext": {"text": {}, "resourceLink": {}},
                                    },
                                    "hostContext": {"theme": "dark"},
                                }
                            )
                        if kind == "initialized":
                            host_events["initialized"] = True
                            return "{}"
                        if kind == "update_model_context":
                            host_events["model_context"].append(data)
                            return "{}"
                        if kind == "message":
                            host_events["messages"].append(data)
                            if host_events["force_message_error"]:
                                return json.dumps({"isError": True})
                            return "{}"
                        if kind == "csp_violation":
                            host_events["csp_violations"].append(data)
                            return "{}"
                    return "{}"

                console_errors: list[str] = []
                page_errors: list[str] = []

                host_html = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
  html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; background: #0d1117; }
  iframe#mcpAppFrame { width: 100%; height: 100%; border: 0; display: block; }
</style>
</head>
<body>
<iframe id="mcpAppFrame" sandbox="allow-scripts"></iframe>
<script>
const frame = document.getElementById("mcpAppFrame");
const initialToolResult = __INITIAL_TOOL_RESULT__;
window.addEventListener("securitypolicyviolation", (e) => {
  window.__bridgeRecord("csp_violation", JSON.stringify({ directive: e.violatedDirective, uri: e.blockedURI }));
});
window.addEventListener("message", async (ev) => {
  if (ev.source !== frame.contentWindow) return;
  const msg = ev.data;
  if (!msg || msg.jsonrpc !== "2.0") return;
  if (msg.method === "ui/initialize") {
    const resStr = await window.__bridgeRecord("initialize", JSON.stringify(msg.params || {}));
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: JSON.parse(resStr) }, "*");
    return;
  }
  if (msg.method === "ui/notifications/initialized") {
    await window.__bridgeRecord("initialized", "{}");
    frame.contentWindow.postMessage({
      jsonrpc: "2.0",
      method: "ui/notifications/tool-result",
      params: initialToolResult
    }, "*");
    return;
  }
  if (msg.method === "ui/notifications/size-changed") {
    return;
  }
  if (msg.method === "ui/update-model-context") {
    await window.__bridgeRecord("update_model_context", JSON.stringify(msg.params || {}));
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: {} }, "*");
    return;
  }
  if (msg.method === "ui/message") {
    const resStr = await window.__bridgeRecord("message", JSON.stringify(msg.params || {}));
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: JSON.parse(resStr) }, "*");
    return;
  }
  if (msg.method === "tools/call") {
    const p = msg.params || {};
    const resStr = await window.__bridgeCallTool(p.name || "", JSON.stringify(p.arguments || {}));
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: JSON.parse(resStr) }, "*");
    return;
  }
  if (msg.id !== undefined) {
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: "Unsupported method: " + msg.method } }, "*");
  }
});
window.__mountApp = function(docHtml) {
  frame.srcdoc = docHtml;
};
</script>
</body>
</html>
""".replace("__INITIAL_TOOL_RESULT__", json.dumps(initial_tool_result))

                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    ctx = browser.new_context(viewport={"width": 520, "height": 860}, device_scale_factor=2)
                    page = ctx.new_page()
                    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.expose_function("__bridgeCallTool", bridge_call_tool)
                    page.expose_function("__bridgeRecord", bridge_record)
                    page.set_content(host_html)
                    page.evaluate("doc => window.__mountApp(doc)", app_doc)

                    app_frame = page.frame_locator("#mcpAppFrame")
                    # Wait for all 4 real visual <iframe srcdoc> cards to load inside the opaque sandbox
                    app_frame.locator('.card[data-card-key="1D"] iframe.card-iframe').wait_for(state="visible", timeout=8000)
                    page.wait_for_timeout(350)

                    # (a) Protocol version is exactly "2026-01-26"
                    self.assertIsNotNone(host_events["initialize"])
                    self.assertEqual(host_events["initialize"]["protocolVersion"], "2026-01-26")
                    self.assertTrue(host_events["initialized"])
                    self.assertLessEqual(host_events["max_in_flight"], 4)

                    # (b) Zero dead/broken controls (#openFullBtn, external links, mic, file upload, <form>)
                    self.assertEqual(app_frame.locator("#openFullBtn").count(), 0)
                    self.assertEqual(app_frame.locator("a[href^='http']").count(), 0)
                    self.assertEqual(app_frame.locator("#micBtn").count(), 0)
                    self.assertEqual(app_frame.locator("input[type='file']").count(), 0)
                    self.assertEqual(app_frame.locator("form").count(), 0)

                    # (c) All 4 inner card srcdoc iframes render real visible HTML content with non-zero size
                    self.assertEqual(app_frame.locator("iframe.card-iframe").count(), 4)
                    for key in ("1A", "1B", "1C", "1D"):
                        card_iframe_loc = app_frame.locator(f'.card[data-card-key="{key}"] iframe.card-iframe')
                        self.assertEqual(card_iframe_loc.get_attribute("sandbox"), "allow-scripts")
                        self.assertTrue(
                            app_frame.locator(f'.card[data-card-key="{key}"] .card-placeholder').is_hidden(),
                            f"Card {key} loading placeholder must be hidden once preview is ready",
                        )
                        inner = app_frame.frame_locator(f'.card[data-card-key="{key}"] iframe.card-iframe')
                        inner_text = inner.locator("h1").inner_text(timeout=4000)
                        self.assertIn("Artisan Espresso Lab", inner_text)
                        pill_txt = inner.locator(".pill").inner_text(timeout=4000)
                        self.assertIn(key, pill_txt)

                    # Check zero horizontal overflow at side pane 520x860
                    child_frames = [f for f in page.frames if f != page.main_frame]
                    app_child = next(f for f in child_frames if f.parent_frame == page.main_frame)
                    overflow_pane = app_child.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth")
                    self.assertFalse(overflow_pane, "Side pane 520x860 has horizontal overflow")

                    # Save crisp 2x PNG showing rendered visual cards in side pane
                    page.screenshot(path=str(shot_dir / "fdg-sidepane-visual-cards.png"), full_page=False)

                    # (d) Zoom lightbox opens, previews 1A interactively, steps Next -> 1B, closes via Escape
                    app_frame.locator('.card[data-card-key="1A"] .card-zoom-btn').click()
                    app_frame.locator("#lightboxModal").wait_for(state="visible", timeout=3000)
                    self.assertEqual(app_frame.locator("#lbKey").inner_text(), "1A")
                    lb_pill_a = app_frame.frame_locator("#lbIframe").locator(".pill").inner_text(timeout=4000)
                    self.assertIn("1A", lb_pill_a)
                    page.screenshot(path=str(shot_dir / "fdg-sidepane-lightbox.png"), full_page=False)
                    app_frame.locator("#lbNextBtn").click()
                    self.assertEqual(app_frame.locator("#lbKey").inner_text(), "1B")
                    lb_pill_b = app_frame.frame_locator("#lbIframe").locator(".pill").inner_text(timeout=4000)
                    self.assertIn("1B", lb_pill_b)
                    app_frame.locator("#lbCloseBtn").click()
                    self.assertTrue(app_frame.locator("#lightboxModal").is_hidden())

                    # (e) Keep-vs-target clause split typing + toggleSelect/chip sync (no silent drop!)
                    app_frame.locator("#promptInput").fill("Keep 1A and 1B and regenerate 1C")
                    self.assertEqual(app_frame.locator('.card.selected').count(), 2)
                    self.assertEqual(app_frame.locator("#clearSelBtn").is_visible(), True)
                    app_frame.locator("#clearSelBtn").click()

                    # Type custom text first, then click 1A -> input must sync @1A; click chip x -> must strip @1A
                    app_frame.locator("#promptInput").fill("warmer editorial palette")
                    app_frame.locator('.card[data-card-key="1A"]').click()
                    self.assertEqual(
                        app_frame.locator("#promptInput").input_value(),
                        "@1A warmer editorial palette",
                    )
                    app_frame.locator('.sel-chip').first.click()
                    self.assertEqual(
                        app_frame.locator("#promptInput").input_value(),
                        "warmer editorial palette",
                    )
                    app_frame.locator("#promptInput").fill("")

                    # (f) Round 2 (Side pane Send): Keep 1A and 1B -> spawns Gen 2 (2/4, 2 kept) with [1A, 1B, 2C, 2D]
                    # leaving Gen 1 (1A..1D) 100% untouched on disk AND preserving 1A's iframe DOM node (zero flicker)!
                    gen1_hashes = {
                        k: hashlib.sha256((watch_dir / f"{k}.html").read_bytes()).hexdigest()
                        for k in ("1A", "1B", "1C", "1D")
                    }
                    app_child.evaluate(
                        "() => { window.__ref1A = document.querySelector('.card[data-card-key=\"1A\"] iframe.card-iframe'); }"
                    )

                    app_frame.locator('.card[data-card-key="1A"]').click()
                    app_frame.locator('.card[data-card-key="1B"]').click()
                    self.assertEqual(
                        app_frame.locator("#promptInput").input_value(),
                        "@1A @1B Keep these and give me more like them",
                    )
                    self.assertGreaterEqual(len(host_events["model_context"]), 2)
                    last_ctx_labels = [
                        blk["_meta"]["com.google.antigravity/ui"]["label"]
                        for blk in host_events["model_context"][-1]["content"]
                    ]
                    self.assertEqual(last_ctx_labels, ["@1A", "@1B"])

                    app_frame.locator("#sendBtn").click()
                    app_frame.locator('.gen-btn.active[data-gen-num="2"]').filter(has_text="Gen 2 (2/4)").wait_for(
                        state="visible", timeout=4000
                    )
                    app_frame.locator('.gen-btn.active[data-gen-num="2"] .gen-kept-tag').filter(has_text="2 kept").wait_for(
                        state="visible", timeout=4000
                    )
                    app_frame.locator('.card[data-card-key="1A"][data-kept="true"]').wait_for(timeout=4000)
                    app_frame.locator('.card[data-card-key="1B"][data-kept="true"]').wait_for(timeout=4000)
                    app_frame.locator('.card[data-card-key="2C"][data-regenerating="true"] .card-spinner').wait_for(state="visible", timeout=4000)
                    app_frame.locator('.card[data-card-key="2D"][data-regenerating="true"] .card-spinner').wait_for(state="visible", timeout=4000)
                    self.assertEqual(app_frame.locator('.card[data-card-key="1A"] .card-regen-overlay').count(), 0)
                    self.assertEqual(app_frame.locator('.card[data-card-key="1B"] .card-regen-overlay').count(), 0)
                    self.assertEqual(app_frame.locator('.card[data-card-key="1A"] .card-badge').inner_text(), "Kept")
                    self.assertEqual(app_frame.locator('.card[data-card-key="1B"] .card-badge').inner_text(), "Kept")

                    # Anti-flicker guarantee: 1A's <iframe srcdoc> node stayed identical with renderCount === "1"
                    same_1a_iframe = app_child.evaluate(
                        "() => { const cur = document.querySelector('.card[data-card-key=\"1A\"] iframe.card-iframe'); "
                        "return cur !== null && cur === window.__ref1A && cur.dataset.renderCount === '1'; }"
                    )
                    self.assertTrue(same_1a_iframe, "1A iframe must stay mounted in place without reloading on Gen 1 -> Gen 2")

                    # Wait for ui/message completion notice
                    app_frame.locator("#noticeText").filter(has_text="Sent to chat").wait_for(state="visible", timeout=4000)
                    self.assertEqual(len(host_events["messages"]), 1)
                    sent_msg = host_events["messages"][0]
                    self.assertEqual(sent_msg["role"], "user")
                    self.assertEqual(
                        sent_msg["content"],
                        [{"type": "text", "text": "@1A @1B Keep these and give me more like them"}],
                    )
                    self.assertIn("app_submit_reply", host_events["tool_calls"])

                    page.screenshot(path=str(shot_dir / "fdg-sidepane-spinning.png"), full_page=False)

                    # Chat agent executes stage_keep_and_regenerate -> must REUSE staged Gen 2 (not jump to Gen 3!)
                    stage_g2 = server.handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 98,
                            "method": "tools/call",
                            "params": {
                                "name": "stage_keep_and_regenerate",
                                "arguments": {"keep_keys": ["1A", "1B"], "instruction": "More warm editorial options"},
                            },
                        }
                    )
                    assert stage_g2 is not None
                    stage_g2_sc = stage_g2["result"]["structuredContent"]
                    self.assertEqual(stage_g2_sc["generation"], 2)
                    self.assertEqual(stage_g2_sc["slots"], ["1A", "1B", "2C", "2D"])
                    self.assertEqual(stage_g2_sc["target_keys"], ["2C", "2D"])

                    # (g) Write 2C and 2D -> Gen 2 becomes (4/4) while Gen 1 stays (4/4) completely untouched!
                    for gid, title, bg in (
                        ("2C", "Velvet Crema 2C", "#081611"),
                        ("2D", "Copper Roast 2D", "#1b100c"),
                    ):
                        server.handle_request(
                            {
                                "jsonrpc": "2.0",
                                "id": 99 + ord(gid[1]),
                                "method": "tools/call",
                                "params": {
                                    "name": "write_design_cell",
                                    "arguments": {
                                        "cell_key": gid,
                                        "name": title,
                                        "accent": "#3fb950",
                                        "content": (
                                            f"<!DOCTYPE html><html><body style='background:{bg};color:#e6edf3;"
                                            f"font-family:sans-serif;padding:48px'><h1>{title} Live</h1></body></html>"
                                        ),
                                    },
                                },
                            }
                        )
                    app_frame.locator('.gen-btn.active[data-gen-num="2"]').filter(has_text="Gen 2 (4/4)").wait_for(
                        state="visible", timeout=6000
                    )
                    app_frame.frame_locator('.card[data-card-key="2C"] iframe.card-iframe').locator("h1").filter(
                        has_text="Velvet Crema 2C Live"
                    ).wait_for(state="visible", timeout=5000)
                    self.assertEqual(app_frame.locator('.card[data-card-key="2C"] .card-regen-overlay').count(), 0)
                    self.assertEqual(app_frame.locator('.card[data-card-key="2D"] .card-regen-overlay').count(), 0)

                    # Verify 1A iframe STILL stayed untouched after poll ticks & Gen 2 completion
                    same_1a_after_poll = app_child.evaluate(
                        "() => { const cur = document.querySelector('.card[data-card-key=\"1A\"] iframe.card-iframe'); "
                        "return cur !== null && cur === window.__ref1A && cur.dataset.renderCount === '1'; }"
                    )
                    self.assertTrue(same_1a_after_poll, "1A iframe must never reload during polling ticks")

                    # Verify ALL Gen 1 files (1A, 1B, 1C, 1D) are byte-identical on disk and viewable in Gen 1 tab
                    for k_g1, sha_g1 in gen1_hashes.items():
                        self.assertEqual(hashlib.sha256((watch_dir / f"{k_g1}.html").read_bytes()).hexdigest(), sha_g1)
                    app_frame.locator('.gen-btn[data-gen-num="1"]').click()
                    app_frame.locator('.card[data-card-key="1C"] iframe.card-iframe').wait_for(state="visible", timeout=4000)
                    orig_1c_pill = app_frame.frame_locator('.card[data-card-key="1C"] iframe.card-iframe').locator(".pill").inner_text(timeout=4000)
                    self.assertIn("1C", orig_1c_pill)
                    # Lightbox works on original Gen 1 1C too
                    app_frame.locator('.card[data-card-key="1C"] .card-zoom-btn').click()
                    self.assertEqual(app_frame.locator("#lbKey").inner_text(), "1C")
                    app_frame.locator("#lbCloseBtn").click()
                    app_frame.locator('.gen-btn[data-gen-num="2"]').click()
                    app_frame.locator('.card[data-card-key="2D"] iframe.card-iframe').wait_for(state="visible", timeout=4000)

                    # (g2) Round 3 (Main chat directly): keep 1A and 2D -> spawns Gen 3 with [1A, 3B, 3C, 2D]
                    pre_2c_sha = hashlib.sha256((watch_dir / "2C.html").read_bytes()).hexdigest()
                    pre_2d_sha = hashlib.sha256((watch_dir / "2D.html").read_bytes()).hexdigest()
                    stage_g3 = server.handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 201,
                            "method": "tools/call",
                            "params": {
                                "name": "stage_keep_and_regenerate",
                                "arguments": {"keep_keys": ["1A", "2D"], "instruction": "Keep 1A and 2D, try Nordic styles"},
                            },
                        }
                    )
                    assert stage_g3 is not None
                    stage_g3_sc = stage_g3["result"]["structuredContent"]
                    self.assertEqual(stage_g3_sc["generation"], 3)
                    self.assertEqual(stage_g3_sc["slots"], ["1A", "3B", "3C", "2D"])
                    self.assertEqual(stage_g3_sc["target_keys"], ["3B", "3C"])

                    app_frame.locator('.gen-btn.active[data-gen-num="3"]').filter(has_text="Gen 3 (2/4)").wait_for(
                        state="visible", timeout=6000
                    )
                    app_frame.locator('.card[data-card-key="1A"][data-kept="true"]').wait_for(timeout=4000)
                    app_frame.locator('.card[data-card-key="2D"][data-kept="true"]').wait_for(timeout=4000)
                    app_frame.locator('.card[data-card-key="3B"][data-regenerating="true"] .card-spinner').wait_for(state="visible", timeout=4000)
                    app_frame.locator('.card[data-card-key="3C"][data-regenerating="true"] .card-spinner').wait_for(state="visible", timeout=4000)
                    for gid, title in (("3B", "Nordic Frost 3B"), ("3C", "Slate Mono 3C")):
                        server.handle_request(
                            {
                                "jsonrpc": "2.0",
                                "id": 210 + ord(gid[1]),
                                "method": "tools/call",
                                "params": {
                                    "name": "write_design_cell",
                                    "arguments": {
                                        "cell_key": gid,
                                        "name": title,
                                        "content": f"<!DOCTYPE html><html><body style='background:#0d1a26;color:#e6edf3;padding:48px'><h1>{title}</h1></body></html>",
                                    },
                                },
                            }
                        )
                    app_frame.locator('.gen-btn.active[data-gen-num="3"]').filter(has_text="Gen 3 (4/4)").wait_for(
                        state="visible", timeout=6000
                    )

                    # (g3) Round 4 (Side pane Send on Gen 3): click 2D and 3C -> Send -> spawns Gen 4 with [4A, 4B, 3C, 2D]
                    pre_3b_sha = hashlib.sha256((watch_dir / "3B.html").read_bytes()).hexdigest()
                    pre_3c_sha = hashlib.sha256((watch_dir / "3C.html").read_bytes()).hexdigest()
                    app_frame.locator('.card[data-card-key="2D"]').click()
                    app_frame.locator('.card[data-card-key="3C"]').click()
                    self.assertEqual(
                        app_frame.locator("#promptInput").input_value(),
                        "@2D @3C Keep these and give me more like them",
                    )
                    app_frame.locator("#sendBtn").click()
                    app_frame.locator('.gen-btn.active[data-gen-num="4"]').filter(has_text="Gen 4 (2/4)").wait_for(
                        state="visible", timeout=4000
                    )
                    app_frame.locator('.card[data-card-key="4A"][data-regenerating="true"] .card-spinner').wait_for(state="visible", timeout=4000)
                    app_frame.locator('.card[data-card-key="4B"][data-regenerating="true"] .card-spinner').wait_for(state="visible", timeout=4000)
                    app_frame.locator('.card[data-card-key="3C"][data-kept="true"]').wait_for(timeout=4000)
                    app_frame.locator('.card[data-card-key="2D"][data-kept="true"]').wait_for(timeout=4000)

                    # Chat agent calls stage_keep_and_regenerate -> reuses Gen 4, writes 4A & 4B
                    stage_g4 = server.handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 220,
                            "method": "tools/call",
                            "params": {
                                "name": "stage_keep_and_regenerate",
                                "arguments": {"keep_keys": ["2D", "3C"], "instruction": "Final polish"},
                            },
                        }
                    )
                    assert stage_g4 is not None
                    self.assertEqual(stage_g4["result"]["structuredContent"]["generation"], 4)
                    self.assertEqual(stage_g4["result"]["structuredContent"]["slots"], ["4A", "4B", "3C", "2D"])
                    self.assertEqual(stage_g4["result"]["structuredContent"]["target_keys"], ["4A", "4B"])
                    for gid, title in (("4A", "Espresso Gold 4A"), ("4B", "Warm Linen 4B")):
                        server.handle_request(
                            {
                                "jsonrpc": "2.0",
                                "id": 225 + ord(gid[1]),
                                "method": "tools/call",
                                "params": {
                                    "name": "write_design_cell",
                                    "arguments": {
                                        "cell_key": gid,
                                        "name": title,
                                        "content": f"<!DOCTYPE html><html><body style='background:#15110d;color:#f6f1e8;padding:48px'><h1>{title}</h1></body></html>",
                                    },
                                },
                            }
                        )
                    app_frame.locator('.gen-btn.active[data-gen-num="4"]').filter(has_text="Gen 4 (4/4)").wait_for(
                        state="visible", timeout=6000
                    )

                    # Verify all 4 tabs show exact slot orders and ZERO drift on disk across Gen 1..4!
                    expected_by_gen = {
                        1: ["1A", "1B", "1C", "1D"],
                        2: ["1A", "1B", "2C", "2D"],
                        3: ["1A", "3B", "3C", "2D"],
                        4: ["4A", "4B", "3C", "2D"],
                    }
                    for gnum, exp_keys in expected_by_gen.items():
                        app_frame.locator(f'.gen-btn[data-gen-num="{gnum}"]').click()
                        actual_keys = app_child.evaluate(
                            "() => Array.from(document.querySelectorAll('#cardGrid .card')).map(el => el.dataset.cardKey)"
                        )
                        self.assertEqual(actual_keys, exp_keys, f"Gen {gnum} slot mismatch")

                    for k_g1, sha_g1 in gen1_hashes.items():
                        self.assertEqual(hashlib.sha256((watch_dir / f"{k_g1}.html").read_bytes()).hexdigest(), sha_g1)
                    self.assertEqual(hashlib.sha256((watch_dir / "2C.html").read_bytes()).hexdigest(), pre_2c_sha)
                    self.assertEqual(hashlib.sha256((watch_dir / "2D.html").read_bytes()).hexdigest(), pre_2d_sha)
                    self.assertEqual(hashlib.sha256((watch_dir / "3B.html").read_bytes()).hexdigest(), pre_3b_sha)
                    self.assertEqual(hashlib.sha256((watch_dir / "3C.html").read_bytes()).hexdigest(), pre_3c_sha)

                    # Targeted single-card revision updates 2C in place (rev 2) without spawning Gen 5
                    app_frame.locator('.gen-btn[data-gen-num="2"]').click()
                    server.handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 240,
                            "method": "tools/call",
                            "params": {
                                "name": "write_design_cell",
                                "arguments": {
                                    "cell_key": "2C",
                                    "name": "Velvet Crema 2C v2",
                                    "content": "<!DOCTYPE html><html><body style='background:#081611;color:#e6edf3;padding:48px'><h1>Velvet Crema Rev 2</h1></body></html>",
                                },
                            },
                        }
                    )
                    app_frame.locator("#refreshBtn").click()
                    app_frame.locator('.card[data-card-key="2C"] .card-meta').filter(has_text="rev 2").wait_for(
                        state="visible", timeout=4000
                    )
                    self.assertEqual(app_frame.locator(".gen-btn").count(), 4)

                    # (h) Check {isError: true} from ui/message shows error notice (does NOT claim "Sent to chat")
                    host_events["force_message_error"] = True
                    app_frame.locator("#promptInput").fill("@2D make border emerald")
                    app_frame.locator("#sendBtn").click()
                    app_frame.locator("#noticeText.err").wait_for(state="visible", timeout=4000)
                    self.assertNotIn("Sent to chat", app_frame.locator("#noticeText").inner_text())

                    # (i) Desktop wide viewport 1440x900 zero horizontal overflow
                    page.set_viewport_size({"width": 1440, "height": 900})
                    page.wait_for_timeout(200)
                    overflow_wide = app_child.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth")
                    self.assertFalse(overflow_wide, "Desktop 1440x900 viewport has horizontal overflow")

                    ctx.close()
                    browser.close()
            finally:
                server.shutdown()

            self.assertEqual(host_events["csp_violations"], [], f"CSP violations: {host_events['csp_violations']}")
            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Page errors: {page_errors}")

    def test_mcp_app_instant_direct_write_and_quiet_kept_loud_tagged_badges(self) -> None:
        import mcp_server
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp) / "workspace"
            watch_dir.mkdir(parents=True, exist_ok=True)
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=watch_dir, port=0, default_count=4)
            try:
                open_resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "open_design_grid", "arguments": {"topic": "Vancouver Coffee", "count": 4}},
                    }
                )
                stage_resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "stage_generation",
                            "arguments": {"topic": "Vancouver Coffee", "count": 4, "gen": 1, "artifact_type": "html"},
                        },
                    }
                )
                res_resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "resources/read",
                        "params": {"uri": mcp_server.MCP_APP_URI},
                    }
                )
                assert open_resp is not None and stage_resp is not None and res_resp is not None
                app_doc = res_resp["result"]["contents"][0]["text"]
                stage_sc = stage_resp["result"]["structuredContent"]
                initial_tool_result = server.handle_request(
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_grid_state", "arguments": {}}}
                )["result"]

                import http.server
                import socketserver

                class _HostBridgeServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
                    daemon_threads = True
                    allow_reuse_address = True

                csp_violations: list[dict[str, Any]] = []
                bridge_host_html = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><style>
html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; background: #0d1117; }
iframe#mcpAppFrame { width: 100%; height: 100%; border: 0; display: block; }
</style></head><body>
<iframe id="mcpAppFrame" sandbox="allow-scripts"></iframe>
<script>
const frame = document.getElementById("mcpAppFrame");
const initialToolResult = __INITIAL_TOOL_RESULT__;
window.addEventListener("securitypolicyviolation", (e) => {
  fetch("/__csp", { method: "POST", body: JSON.stringify({ directive: e.violatedDirective, uri: e.blockedURI }) });
});
window.addEventListener("message", async (ev) => {
  if (ev.source !== frame.contentWindow) return;
  const msg = ev.data;
  if (!msg || msg.jsonrpc !== "2.0") return;
  if (msg.method === "ui/initialize") {
    frame.contentWindow.postMessage({
      jsonrpc: "2.0",
      id: msg.id,
      result: {
        protocolVersion: "2026-01-26",
        hostInfo: { name: "antigravity-harness", version: "2.39.0" },
        hostCapabilities: { openLinks: {}, message: { text: {} }, serverTools: {}, updateModelContext: { text: {}, resourceLink: {} } },
        hostContext: { theme: "dark" }
      }
    }, "*");
    return;
  }
  if (msg.method === "ui/notifications/initialized") {
    frame.contentWindow.postMessage({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: initialToolResult }, "*");
    return;
  }
  if (msg.method === "tools/call") {
    const p = msg.params || {};
    const resp = await fetch("/__mcp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: p.name || "", arguments: p.arguments || {} })
    });
    const res = await resp.json();
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: res }, "*");
    return;
  }
  if (msg.id !== undefined) {
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: {} }, "*");
  }
});
window.__mountApp = function(docHtml) { frame.srcdoc = docHtml; };
</script></body></html>""".replace("__INITIAL_TOOL_RESULT__", json.dumps(initial_tool_result))

                class _BridgeHandler(http.server.BaseHTTPRequestHandler):
                    def log_message(self, _fmt: str, *_args: Any) -> None:
                        return

                    def do_GET(self) -> None:
                        data = bridge_host_html.encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)

                    def do_POST(self) -> None:
                        ln = int(self.headers.get("Content-Length") or 0)
                        raw = self.rfile.read(ln).decode("utf-8", errors="replace") if ln > 0 else "{}"
                        body = json.loads(raw)
                        if self.path == "/__csp":
                            csp_violations.append(body)
                            out = b"{}"
                        else:
                            resp = server.handle_request(
                                {
                                    "jsonrpc": "2.0",
                                    "id": 100,
                                    "method": "tools/call",
                                    "params": {"name": body.get("name", ""), "arguments": body.get("arguments") or {}},
                                }
                            )
                            assert resp is not None
                            out = json.dumps(resp.get("result") or {}).encode("utf-8")
                        try:
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json; charset=utf-8")
                            self.send_header("Content-Length", str(len(out)))
                            self.end_headers()
                            self.wfile.write(out)
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            pass

                bridge_srv = _HostBridgeServer(("127.0.0.1", 0), _BridgeHandler)
                bridge_port = int(bridge_srv.server_address[1])
                bridge_thread = threading.Thread(target=bridge_srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
                bridge_thread.start()
                try:
                    with sync_playwright() as p:
                        browser = p.chromium.launch()
                        ctx = browser.new_context(viewport={"width": 520, "height": 860}, device_scale_factor=2)
                        page = ctx.new_page()
                        page.goto(f"http://127.0.0.1:{bridge_port}/", wait_until="domcontentloaded")
                        page.evaluate("doc => window.__mountApp(doc)", app_doc)

                        app_frame = page.frame_locator("#mcpAppFrame")
                        app_frame.locator('.card[data-card-key="1A"][data-regenerating="true"] .card-spinner').wait_for(
                            state="visible", timeout=4000
                        )
                        self.assertEqual(
                            app_frame.locator("#hintText").inner_text().strip(),
                            "Click cards to tag them for your next prompt",
                        )

                        # Allow long-poll to arm, then write 1A.html directly to disk and measure pop-in latency
                        page.wait_for_timeout(80)
                        t_write = time.monotonic()
                        pathlib.Path(stage_sc["target_paths"]["1A"]).write_text(
                            "<!DOCTYPE html><html><head><title>Gastown Pour-Over</title></head>"
                            "<body style='background:#18120e;color:#f5ede3;font-family:sans-serif;padding:48px'>"
                            "<h1>Gastown Pour-Over</h1></body></html>",
                            encoding="utf-8",
                        )
                        app_frame.locator('.card[data-card-key="1A"] iframe.card-iframe').wait_for(
                            state="visible", timeout=3000
                        )
                        visible_after_write_ms = (time.monotonic() - t_write) * 1000.0
                        self.assertLess(
                            visible_after_write_ms,
                            350.0,
                            f"Direct write took {visible_after_write_ms:.0f}ms to show in side pane",
                        )

                        for k, title in (("1B", "Mount Pleasant Roasters"), ("1C", "Seawall Espresso"), ("1D", "Kitsilano Matcha")):
                            pathlib.Path(stage_sc["target_paths"][k]).write_text(
                                f"<!DOCTYPE html><html><head><title>{title}</title></head>"
                                f"<body style='background:#12171e;color:#e6edf3;font-family:sans-serif;padding:48px'><h1>{title}</h1></body></html>",
                                encoding="utf-8",
                            )
                        app_frame.locator('.card[data-card-key="1D"] iframe.card-iframe').wait_for(
                            state="visible", timeout=4000
                        )

                        # State 1: Plain (no badge)
                        self.assertTrue(app_frame.locator('.card[data-card-key="1A"] .card-badge').is_hidden())

                        # Click 1A -> Tagged (solid green, zero check marks)
                        app_frame.locator('.card[data-card-key="1A"]').click()
                        b1a = app_frame.locator('.card[data-card-key="1A"] .card-badge')
                        self.assertTrue(b1a.is_visible())
                        self.assertEqual(b1a.inner_text(), "Tagged")
                        self.assertIn("is-tagged", b1a.get_attribute("class") or "")
                        self.assertNotIn("✓", b1a.inner_text())

                        # Click 1B + Send -> Gen 2 with 1A/1B Kept (quiet slate) and 2C/2D Generating (no badge)
                        app_frame.locator('.card[data-card-key="1B"]').click()
                        app_frame.locator("#sendBtn").click()
                        app_frame.locator('.gen-btn.active[data-gen-num="2"]').wait_for(state="visible", timeout=4000)

                        # State 2: Kept (unselected) -> soft slate "Kept", zero check marks, provenance footer
                        b1a_kept = app_frame.locator('.card[data-card-key="1A"] .card-badge')
                        self.assertTrue(b1a_kept.is_visible())
                        self.assertEqual(b1a_kept.inner_text(), "Kept")
                        self.assertIn("is-kept", b1a_kept.get_attribute("class") or "")
                        self.assertNotIn("✓", b1a_kept.inner_text())
                        self.assertIn("Kept from Gen 1", app_frame.locator('.card[data-card-key="1A"] .card-meta').inner_text())

                        # State 3: Generating -> no badge + amber spinner
                        self.assertTrue(app_frame.locator('.card[data-card-key="2C"] .card-badge').is_hidden())
                        self.assertTrue(app_frame.locator('.card[data-card-key="2C"] .card-spinner').is_visible())

                        # State 4: Kept + Selected -> EXCLUSIVE "Tagged" (replaces "Kept", zero check marks, keeps provenance footer)
                        app_frame.locator('.card[data-card-key="1A"]').click()
                        self.assertTrue(b1a_kept.is_visible())
                        self.assertEqual(b1a_kept.inner_text(), "Tagged")
                        self.assertIn("is-tagged", b1a_kept.get_attribute("class") or "")
                        self.assertNotIn("Kept", b1a_kept.inner_text())
                        self.assertNotIn("✓", b1a_kept.inner_text())
                        self.assertIn("Kept from Gen 1", app_frame.locator('.card[data-card-key="1A"] .card-meta').inner_text())

                        # Lightbox badge parity: Tagged when selected, Kept when deselected, zero check marks
                        app_frame.locator('.card[data-card-key="1A"] .card-zoom-btn').click()
                        app_frame.locator("#lightboxModal").wait_for(state="visible", timeout=3000)
                        self.assertEqual(app_frame.locator("#lbBadge").inner_text(), "Tagged")
                        self.assertNotIn("✓", app_frame.locator("#lbBadge").inner_text())
                        app_frame.locator("#lbKeepBtn").click()
                        self.assertEqual(app_frame.locator("#lbBadge").inner_text(), "Kept")
                        self.assertNotIn("✓", app_frame.locator("#lbBadge").inner_text())
                        app_frame.locator("#lbCloseBtn").click()

                        ctx.close()
                        browser.close()
                finally:
                    bridge_srv.shutdown()
                    bridge_srv.server_close()
                    bridge_thread.join(timeout=2.0)
                self.assertEqual(csp_violations, [])
            finally:
                server.shutdown()


if __name__ == "__main__":
    unittest.main()
