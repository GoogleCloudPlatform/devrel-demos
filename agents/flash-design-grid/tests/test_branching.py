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
"""Branching parity, append-only file-hash, CI guard, and MCP App CSP tests."""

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
import unittest
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
TESTS_DIR = ROOT / "tests"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import grid_server  # noqa: E402
import mcp_app_html  # noqa: E402
import mcp_server  # noqa: E402


def _extract_inline_script(html_doc: str) -> str:
    matches = re.findall(r"<script[^>]*>(.*?)</script>", html_doc, flags=re.DOTALL | re.IGNORECASE)
    if not matches:
        raise AssertionError("No inline <script> found in MCP App HTML")
    return "\n".join(matches)


def _run_js_vectors(js_source: str, vectors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run shared JSON vectors against window.__fdgPlanner.resolveReplyPlan inside Node."""
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const args = process.argv.slice(2);
const codePath = args[0];
const vecPath = args[1];
const source = fs.readFileSync(codePath, "utf8");
const vectors = JSON.parse(fs.readFileSync(vecPath, "utf8"));

function makeEl(id) {
  const el = {
    id: id || "",
    tagName: "DIV",
    className: "",
    textContent: "",
    innerHTML: "",
    value: "",
    hidden: false,
    disabled: false,
    dataset: {},
    style: { setProperty() {} },
    children: [],
    childNodes: [],
    clientWidth: 420,
    clientHeight: 240,
    offsetHeight: 40,
    attributes: {},
    classList: {
      add() {},
      remove() {},
      toggle() {},
      contains() { return false; }
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] || null; },
    removeAttribute(k) { delete this.attributes[k]; },
    appendChild(c) { this.children.push(c); this.childNodes.push(c); return c; },
    insertBefore(c) { this.children.push(c); this.childNodes.push(c); return c; },
    remove() {},
    replaceWith() {},
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 100, height: 20 }; },
    focus() {}
  };
  return el;
}

const elCache = new Map();
const document = {
  hidden: false,
  documentElement: makeEl("html"),
  body: makeEl("body"),
  getElementById(id) {
    if (!elCache.has(id)) elCache.set(id, makeEl(id));
    return elCache.get(id);
  },
  createElement(tag) {
    const e = makeEl("");
    e.tagName = String(tag || "DIV").toUpperCase();
    return e;
  },
  createTextNode(t) { return { nodeType: 3, nodeValue: String(t || "") }; },
  createDocumentFragment() { return makeEl("frag"); },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {}
};

const sandbox = {
  console,
  document,
  Node: { TEXT_NODE: 3, ELEMENT_NODE: 1 },
  EventSource: undefined,
  ResizeObserver: undefined,
  setTimeout: () => 0,
  clearTimeout: () => {},
  setInterval: () => 0,
  clearInterval: () => {},
  requestAnimationFrame: () => 0,
  fetch: () => Promise.resolve({ ok: false, json: () => Promise.resolve({}) }),
  location: { protocol: "http:", hostname: "127.0.0.1", href: "http://127.0.0.1/" },
  navigator: {},
  addEventListener() {},
  postMessage() {}
};
sandbox.window = sandbox;
sandbox.parent = sandbox;
sandbox.self = sandbox;

vm.createContext(sandbox);
vm.runInContext(source, sandbox, { filename: codePath });

if (!sandbox.__fdgPlanner || typeof sandbox.__fdgPlanner.resolveReplyPlan !== "function") {
  throw new Error("window.__fdgPlanner.resolveReplyPlan is missing");
}

const results = vectors.map((v) => {
  const plan = sandbox.__fdgPlanner.resolveReplyPlan(v.payload, v.state, v.payload.count || 4);
  return { name: v.name, plan };
});
process.stdout.write(JSON.stringify(results));
"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = pathlib.Path(tmp)
        harness_path = tmp_dir / "harness.js"
        code_path = tmp_dir / "code.js"
        vec_path = tmp_dir / "vectors.json"
        harness_path.write_text(harness, encoding="utf-8")
        code_path.write_text(js_source, encoding="utf-8")
        vec_path.write_text(json.dumps(vectors), encoding="utf-8")
        proc = subprocess.run(
            ["node", str(harness_path), str(code_path), str(vec_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            raise AssertionError(f"Node vector runner failed (rc={proc.returncode}): {proc.stderr or proc.stdout}")
        return json.loads(proc.stdout)


def _snapshot_html_hashes(watch_dir: pathlib.Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(watch_dir.glob("*.html")):
        out[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


class BranchingVectorParityTests(unittest.TestCase):
    """Run shared JSON vector suite across Python, MCP App JS, and web/app.js."""

    def _assert_plan_matches(self, runtime: str, vec: dict[str, Any], plan: dict[str, Any]) -> None:
        exp = vec["expected"]
        ctx = f"[{runtime}::{vec['name']}] got={plan}"
        self.assertEqual(plan.get("mode"), exp["mode"], ctx)
        self.assertEqual(plan.get("target_gen"), exp["target_gen"], ctx)
        self.assertEqual(plan.get("parent_gen"), exp["parent_gen"], ctx)
        if "reason" in exp:
            self.assertEqual(plan.get("reason"), exp["reason"], ctx)
        if "keep" in exp:
            self.assertEqual(plan.get("keep"), exp["keep"], ctx)
        if "targets" in exp:
            self.assertEqual(plan.get("targets"), exp["targets"], ctx)
        if "slots" in exp:
            self.assertEqual(plan.get("slots"), exp["slots"], ctx)
        if "notice_contains" in exp:
            self.assertIn(exp["notice_contains"], str(plan.get("notice") or ""), ctx)

    def test_shared_json_vectors_across_python_mcp_app_and_web(self) -> None:
        raw = json.loads((TESTS_DIR / "branching_vectors.json").read_text(encoding="utf-8"))
        vectors = raw["vectors"]
        self.assertGreaterEqual(len(vectors), 15)

        # 1. Python
        py_results: dict[str, dict[str, Any]] = {}
        for vec in vectors:
            plan = grid_server.resolve_reply_plan(
                vec["payload"],
                vec["state"],
                default_count=int(vec["payload"].get("count") or 4),
            )
            self._assert_plan_matches("python", vec, plan)
            py_results[vec["name"]] = plan

        # 2. MCP App JS
        mcp_js = _extract_inline_script(mcp_app_html.render_mcp_app_html())
        mcp_out = {r["name"]: r["plan"] for r in _run_js_vectors(mcp_js, vectors)}
        for vec in vectors:
            self._assert_plan_matches("mcp_app_js", vec, mcp_out[vec["name"]])

        # 3. Web app.js
        web_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        web_out = {r["name"]: r["plan"] for r in _run_js_vectors(web_js, vectors)}
        for vec in vectors:
            self._assert_plan_matches("web_app_js", vec, web_out[vec["name"]])

        # Cross-runtime exact parity on core fields
        for vec in vectors:
            nm = vec["name"]
            for field in ("mode", "target_gen", "parent_gen", "keep", "targets"):
                self.assertEqual(mcp_out[nm].get(field), py_results[nm].get(field), f"MCP vs Python mismatch {nm}.{field}")
                self.assertEqual(web_out[nm].get(field), py_results[nm].get(field), f"Web vs Python mismatch {nm}.{field}")

    def test_versions_of_keep_intent_parity_across_runtimes(self) -> None:
        state = {
            "existing_ready_count": 4,
            "generations": [
                {
                    "gen": 1,
                    "parent_gen": None,
                    "count": 4,
                    "ready_count": 4,
                    "own_ready_count": 4,
                    "slots": ["1A", "1B", "1C", "1D"],
                    "cells": [
                        {"key": k, "gen": 1, "origin_gen": 1, "status": "ready"}
                        for k in ("1A", "1B", "1C", "1D")
                    ],
                }
            ],
        }
        vectors = [
            {
                "name": "revise_smaller_version_of_logo",
                "state": state,
                "payload": {"message": "@1A use a smaller version of the logo", "gen": 1, "count": 4},
                "expected": {"mode": "revise", "target_gen": 1, "parent_gen": None, "targets": ["1A"]},
            },
            {
                "name": "revise_darker_version_of_hero_button",
                "state": state,
                "payload": {"message": "@1A make a darker version of the hero button", "gen": 1, "count": 4},
                "expected": {"mode": "revise", "target_gen": 1, "parent_gen": None, "targets": ["1A"]},
            },
            {
                "name": "revise_2026_version_of_footer",
                "state": state,
                "payload": {"message": "@1A show the 2026 version of the footer", "gen": 1, "count": 4},
                "expected": {"mode": "revise", "target_gen": 1, "parent_gen": None, "targets": ["1A"]},
            },
            {
                "name": "keep_simpler_versions_of_this",
                "state": state,
                "payload": {"message": "@1B Give me simpler versions of this", "gen": 1, "count": 4},
                "expected": {"mode": "keep_and_regenerate", "target_gen": 2, "parent_gen": 1, "keep": ["1B"]},
            },
            {
                "name": "keep_versions_of_cell_key",
                "state": state,
                "payload": {"message": "@1A give me versions of 1A", "gen": 1, "count": 4},
                "expected": {"mode": "keep_and_regenerate", "target_gen": 2, "parent_gen": 1, "keep": ["1A"]},
            },
            {
                "name": "keep_versions_of_tagged_cell_key",
                "state": state,
                "payload": {"message": "@1A give me versions of @1A", "gen": 1, "count": 4},
                "expected": {"mode": "keep_and_regenerate", "target_gen": 2, "parent_gen": 1, "keep": ["1A"]},
            },
        ]

        mcp_js = _extract_inline_script(mcp_app_html.render_mcp_app_html())
        web_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")

        # Keep-intent regex pattern must remain byte-identical across all three runtimes.
        mcp_match = re.search(r"const KEEP_RE = /(.+)/i;", mcp_js)
        web_match = re.search(r"const KEEP_INTENT_RE = /(.+)/i;", web_js)
        self.assertIsNotNone(mcp_match)
        self.assertIsNotNone(web_match)
        self.assertEqual(grid_server.KEEP_INTENT_RE.pattern, mcp_match.group(1))
        self.assertEqual(grid_server.KEEP_INTENT_RE.pattern, web_match.group(1))

        for vec in vectors:
            plan = grid_server.resolve_reply_plan(vec["payload"], vec["state"], default_count=4)
            self._assert_plan_matches("python", vec, plan)
        mcp_out = {r["name"]: r["plan"] for r in _run_js_vectors(mcp_js, vectors)}
        web_out = {r["name"]: r["plan"] for r in _run_js_vectors(web_js, vectors)}
        for vec in vectors:
            self._assert_plan_matches("mcp_app_js", vec, mcp_out[vec["name"]])
            self._assert_plan_matches("web_app_js", vec, web_out[vec["name"]])


class BranchingBackendInvariantTests(unittest.TestCase):
    """Append-only file-hash gate, legacy hidden-branch fixture, and CI parser guard."""

    def test_append_only_file_hash_gate_across_branching_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp) / "workspace"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=watch_dir, host="127.0.0.1", port=0, default_count=4)
            try:
                def call(name: str, arguments: dict[str, Any], rid: int = 1) -> dict[str, Any]:
                    resp = server.handle_request(
                        {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
                    )
                    assert resp is not None
                    return resp["result"]

                def write_card(key: str, label: str) -> None:
                    res = call(
                        "write_design_cell",
                        {
                            "cell_key": key,
                            "name": label,
                            "content": f"<!DOCTYPE html><html><head><title>{label}</title></head><body><h1>{key} {label}</h1></body></html>",
                        },
                    )
                    self.assertFalse(res.get("isError", False))

                # Gen 1: 1A..1D
                call("stage_generation", {"topic": "Nordic Coffee", "count": 4, "gen": 1})
                for k in ("1A", "1B", "1C", "1D"):
                    write_card(k, f"Seed {k}")
                locked_hashes = _snapshot_html_hashes(watch_dir)
                self.assertEqual(set(locked_hashes.keys()), {"1A.html", "1B.html", "1C.html", "1D.html"})

                # Gen 1 -> Gen 2 (keep 1A, 1B)
                r2 = call("app_submit_reply", {"message": "@1A @1B Keep these and give me more like them", "gen": 1, "tags": ["1A", "1B"]})
                self.assertEqual(r2["structuredContent"]["plan"]["target_gen"], 2)
                self.assertEqual(r2["structuredContent"]["plan"]["parent_gen"], 1)
                self.assertEqual({k: _snapshot_html_hashes(watch_dir)[k] for k in locked_hashes}, locked_hashes)
                s2 = call("stage_keep_and_regenerate", {"keep_keys": ["1A", "1B"], "instruction": "Warmer espresso"})
                self.assertEqual(s2["structuredContent"]["target_gen"], 2)
                self.assertEqual(s2["structuredContent"]["parent_gen"], 1)
                self.assertEqual(s2["structuredContent"]["path"], [1, 2])
                for k in ("2C", "2D"):
                    write_card(k, f"Round 2 {k}")
                locked_hashes.update(_snapshot_html_hashes(watch_dir))

                # Gen 2 -> Gen 3 (keep 1A, 1B, 2C)
                r3 = call("app_submit_reply", {"message": "@1A @1B @2C Keep these", "gen": 2, "tags": ["1A", "1B", "2C"]})
                self.assertEqual(r3["structuredContent"]["plan"]["target_gen"], 3)
                self.assertEqual(r3["structuredContent"]["plan"]["parent_gen"], 2)
                write_card("3D", "Round 3 3D")
                locked_hashes.update(_snapshot_html_hashes(watch_dir))

                # Bug 1: Switch back to Gen 1 and send untagged prompt -> MUST branch to Gen 4 (parent 1), NEVER overwrite Gen 1!
                r4 = call("app_submit_reply", {"message": "Try brutalist monochrome posters", "gen": 1, "tags": []})
                plan4 = r4["structuredContent"]["plan"]
                self.assertEqual(plan4["mode"], "branch_all")
                self.assertEqual(plan4["target_gen"], 4)
                self.assertEqual(plan4["parent_gen"], 1)
                self.assertEqual({k: _snapshot_html_hashes(watch_dir)[k] for k in locked_hashes}, locked_hashes)
                for k in ("4A", "4B", "4C", "4D"):
                    write_card(k, f"Branch 4 {k}")
                locked_hashes.update(_snapshot_html_hashes(watch_dir))

                # Continue from Gen 4 -> Gen 5 keeping 4A
                r5 = call("app_submit_reply", {"message": "@4A Keep this and add copper", "gen": 4, "tags": ["4A"]})
                plan5 = r5["structuredContent"]["plan"]
                self.assertEqual(plan5["mode"], "keep_and_regenerate")
                self.assertEqual(plan5["target_gen"], 5)
                self.assertEqual(plan5["parent_gen"], 4)
                for k in ("5B", "5C", "5D"):
                    write_card(k, f"Branch 5 {k}")
                locked_hashes.update(_snapshot_html_hashes(watch_dir))

                # Bug 2: "branch from gen 2" on Gen 5 -> MUST spawn Gen 6 (parent 2), NEVER overwrite Gen 2!
                r6 = call("app_submit_reply", {"message": "branch from gen 2 with icy frost", "gen": 5, "tags": []})
                plan6 = r6["structuredContent"]["plan"]
                self.assertEqual(plan6["mode"], "branch_all")
                self.assertEqual(plan6["target_gen"], 6)
                self.assertEqual(plan6["parent_gen"], 2)
                self.assertEqual({k: _snapshot_html_hashes(watch_dir)[k] for k in locked_hashes}, locked_hashes)
                for k in ("6A", "6B", "6C", "6D"):
                    write_card(k, f"Branch 6 {k}")
                locked_hashes.update(_snapshot_html_hashes(watch_dir))

                # Bug 5: app_submit_reply omitting gen -> defaults to max_gen (6), NEVER Gen 1!
                r_omit = call("app_submit_reply", {"message": "slightly softer borders"})
                plan_omit = r_omit["structuredContent"]["plan"]
                self.assertEqual(plan_omit["target_gen"], 6)
                self.assertEqual(plan_omit["parent_gen"], 2)

                # Verify get_pending_replies replays that omitted-gen reply consistently (NOT Gen 1 / Gen 7!)
                pend = call("get_pending_replies", {"mark_read": False})["structuredContent"]["replies"]
                self.assertTrue(len(pend) >= 1)
                last_rep = pend[-1]
                self.assertEqual(last_rep["gen"], 6)
                self.assertEqual(last_rep["plan"]["mode"], "regenerate_all")
                self.assertEqual(last_rep["plan"]["target_gen"], 6)
                self.assertEqual(last_rep["plan"]["parent_gen"], 2)

                # Verify EVERY prior generation file (Gens 1..5) stayed 100% byte-identical!
                current_hashes = _snapshot_html_hashes(watch_dir)
                for fname, sha in locked_hashes.items():
                    if not fname.startswith("6"):
                        self.assertEqual(current_hashes[fname], sha, f"Prior generation file {fname} was modified!")

                # Verify derived tree fields in get_grid_state
                st = call("get_grid_state", {})["structuredContent"]
                self.assertTrue(st["has_branches"])
                self.assertEqual(st["max_gen"], 6)
                self.assertEqual(st["gen_cap"], 99)
                by_g = {g["gen"]: g for g in st["generations"]}
                self.assertEqual(by_g[1]["children"], [2, 4])
                self.assertEqual(by_g[4]["parent_gen"], 1)
                self.assertTrue(by_g[4]["jump"])
                self.assertEqual(by_g[5]["path"], [1, 4, 5])
                self.assertEqual(by_g[6]["path"], [1, 2, 6])
                self.assertTrue(by_g[6]["jump"])
            finally:
                server.shutdown()

    def test_hidden_branch_legacy_manifest_lights_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp) / "workspace"
            watch_dir.mkdir(parents=True, exist_ok=True)
            manifest = {
                "topic": "Legacy Branch Test",
                "count": 4,
                "status": "ready",
                "generations": {
                    "1": {"gen": 1, "parent_gen": None, "slots": ["1A", "1B", "1C", "1D"], "kept_keys": []},
                    "2": {"gen": 2, "parent_gen": 1, "slots": ["1A", "1B", "2C", "2D"], "kept_keys": ["1A", "1B"]},
                    "3": {"gen": 3, "parent_gen": 2, "slots": ["1A", "1B", "2C", "3D"], "kept_keys": ["1A", "1B", "2C"]},
                    "4": {"gen": 4, "parent_gen": 1, "slots": ["4A", "4B", "1C", "4D"], "kept_keys": ["1C"]},
                },
            }
            (watch_dir / "grid_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            for k in ("1A", "1B", "1C", "1D", "2C", "2D", "3D", "4A", "4B", "4D"):
                (watch_dir / f"{k}.html").write_text(f"<!DOCTYPE html><html><body><h1>{k}</h1></body></html>", encoding="utf-8")

            st = grid_server.scan_workspace_state(watch_dir, default_count=4)
            self.assertTrue(st["has_branches"])
            self.assertEqual(st["max_gen"], 4)
            self.assertEqual(st["gen_cap"], 99)
            by_g = {g["gen"]: g for g in st["generations"]}
            self.assertEqual(by_g[1]["children"], [2, 4])
            self.assertFalse(by_g[2]["jump"])
            self.assertTrue(by_g[4]["jump"])
            self.assertEqual(by_g[4]["path"], [1, 4])
            self.assertEqual(by_g[4]["depth"], 1)
            # Check cherry-pick origin_on_path=False when a cell comes from off-path branch
            manifest["generations"]["5"] = {
                "gen": 5,
                "parent_gen": 4,
                "slots": ["4A", "5B", "1C", "3D"],
                "kept_keys": ["4A", "1C", "3D"],
            }
            (watch_dir / "5B.html").write_text("<!DOCTYPE html><html><body><h1>5B</h1></body></html>", encoding="utf-8")
            (watch_dir / "grid_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            st2 = grid_server.scan_workspace_state(watch_dir, default_count=4)
            g5 = {g["gen"]: g for g in st2["generations"]}[5]
            self.assertEqual(g5["path"], [1, 4, 5])
            cells5 = {c["key"]: c for c in g5["cells"]}
            self.assertTrue(cells5["1C"]["origin_on_path"])
            self.assertTrue(cells5["4A"]["origin_on_path"])
            self.assertFalse(cells5["3D"]["origin_on_path"])
            self.assertIn("↗", cells5["3D"]["lineage"])

    def test_ci_guard_bans_single_digit_regex_and_raw_key_indexing(self) -> None:
        targets = [
            SCRIPTS_DIR / "grid_server.py",
            SCRIPTS_DIR / "mcp_server.py",
            SCRIPTS_DIR / "mcp_app_html.py",
            SCRIPTS_DIR / "run_grid.py",
            ROOT / "web" / "app.js",
        ]
        banned = [
            (re.compile(r"\[1-9\]\[A-P\]"), "raw [1-9][A-P]"),
            (re.compile(r"\b(?:key|sk|kk|ck|cell_key|tok)\[0\]"), "raw key[0] indexing"),
            (re.compile(r"\b(?:key|sk|kk|ck|cell_key|tok|k)\[1\]"), "raw k[1] indexing"),
            (re.compile(r"(?:Math\.)?min\(\s*9\b"), "raw min(9 cap clamp"),
        ]
        violations: list[str] = []
        for path in targets:
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                for pat, label in banned:
                    if pat.search(line):
                        violations.append(f"{path.name}:{lineno}: {label}: {line.strip()[:100]}")
        self.assertEqual(violations, [], "Forbidden single-digit gen/index patterns:\n" + "\n".join(violations))


class McpAppBranchingStrictCspPlaywrightTests(unittest.TestCase):
    """Strict-CSP MCP App Playwright verification at 360, 390, 480 px (dark + light, 2x DPR)."""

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

    LOCALSTORAGE_POISON_SCRIPT = (
        "<script>"
        "Object.defineProperty(window, 'localStorage', {"
        "  configurable: true,"
        "  get() { throw new Error('FORBIDDEN_LOCALSTORAGE_ACCESS'); }"
        "});"
        "</script>"
    )

    def _write_card(self, watch_dir: pathlib.Path, key: str, title: str, bg: str = "#101622") -> None:
        (watch_dir / f"{key}.html").write_text(
            f"<!DOCTYPE html><html><head><title>{title}</title></head>"
            f"<body style='background:{bg};color:#e6edf3;font-family:sans-serif;padding:42px'>"
            f"<h1>{title}</h1><p>{key}</p></body></html>",
            encoding="utf-8",
        )

    def test_mcp_app_branching_strict_csp_narrow_widths_and_themes(self) -> None:
        from playwright.sync_api import sync_playwright

        shot_dir_env = os.environ.get("FDG_BRANCH_SHOT_DIR", "").strip()
        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp) / "workspace"
            watch_dir.mkdir(parents=True, exist_ok=True)
            shot_dir = pathlib.Path(shot_dir_env) if shot_dir_env else (pathlib.Path(tmp) / "shots")
            shot_dir.mkdir(parents=True, exist_ok=True)

            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=watch_dir, host="127.0.0.1", port=0, default_count=4)
            try:
                # Start linear 1 -> 2 -> 3
                manifest = {
                    "topic": "Nordic Coffee Roasters",
                    "count": 4,
                    "status": "ready",
                    "generations": {
                        "1": {"gen": 1, "parent_gen": None, "slots": ["1A", "1B", "1C", "1D"], "kept_keys": []},
                        "2": {"gen": 2, "parent_gen": 1, "slots": ["1A", "1B", "2C", "2D"], "kept_keys": ["1A", "1B"]},
                        "3": {"gen": 3, "parent_gen": 2, "slots": ["1A", "1B", "2C", "3D"], "kept_keys": ["1A", "1B", "2C"]},
                    },
                }
                (watch_dir / "grid_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                for k, title in (
                    ("1A", "Obsidian Amber"),
                    ("1B", "Ivory Tasting"),
                    ("1C", "Slate Roastery"),
                    ("1D", "Terracotta Crest"),
                    ("2C", "Cobalt Mist"),
                    ("2D", "Amber Emblem"),
                    ("3D", "Copper Flight"),
                ):
                    self._write_card(watch_dir, k, title)

                open_res = server.handle_request(
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "open_design_grid", "arguments": {}}}
                )
                read_res = server.handle_request(
                    {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": mcp_server.MCP_APP_URI}}
                )
                assert open_res is not None and read_res is not None
                initial_tool_result = open_res["result"]
                raw_app_html = read_res["result"]["contents"][0]["text"]
                # Inject CSP + localStorage throw guard right before app HTML
                app_doc = (
                    "<!DOCTYPE html><html><head>"
                    f'<meta http-equiv="Content-Security-Policy" content="{self.EXACT_HOST_CSP}">'
                    + self.LOCALSTORAGE_POISON_SCRIPT
                    + raw_app_html
                )

                host_events: dict[str, Any] = {
                    "csp_violations": [],
                    "reported_heights": [],
                    "messages": [],
                }
                lock = threading.Lock()

                def bridge_call_tool(name: str, arguments_json: str) -> str:
                    args = json.loads(arguments_json) if arguments_json else {}
                    resp = server.handle_request(
                        {"jsonrpc": "2.0", "id": 100, "method": "tools/call", "params": {"name": name, "arguments": args}}
                    )
                    assert resp is not None
                    return json.dumps(resp.get("result") or {})

                def bridge_record(kind: str, payload_json: str) -> str:
                    data = json.loads(payload_json) if payload_json else {}
                    with lock:
                        if kind == "initialize":
                            return json.dumps(
                                {
                                    "protocolVersion": "2026-01-26",
                                    "hostInfo": {"name": "antigravity-harness", "version": "2.39.0"},
                                    "hostCapabilities": {
                                        "message": {"text": {}},
                                        "serverTools": {},
                                        "updateModelContext": {"text": {}},
                                    },
                                    "hostContext": {"theme": "dark"},
                                }
                            )
                        if kind == "size":
                            host_events["reported_heights"].append(data.get("height"))
                            return "{}"
                        if kind == "message":
                            host_events["messages"].append(data)
                            return "{}"
                        if kind == "csp_violation":
                            host_events["csp_violations"].append(data)
                            return "{}"
                    return "{}"

                host_html = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><style>
html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; background: #0d1117; }
iframe#mcpAppFrame { width: 100%; height: 100%; border: 0; display: block; }
</style></head><body>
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
    frame.contentWindow.postMessage({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: initialToolResult }, "*");
    return;
  }
  if (msg.method === "ui/notifications/size-changed") {
    await window.__bridgeRecord("size", JSON.stringify(msg.params || {}));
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
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: {} }, "*");
  }
});
window.__mountApp = function(docHtml) { frame.srcdoc = docHtml; };
window.__setTheme = function(theme) {
  frame.contentWindow.postMessage({
    jsonrpc: "2.0",
    method: "ui/notifications/host-context-changed",
    params: { theme: theme }
  }, "*");
};
</script></body></html>""".replace("__INITIAL_TOOL_RESULT__", json.dumps(initial_tool_result))

                console_errors: list[str] = []
                page_errors: list[str] = []

                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    ctx = browser.new_context(viewport={"width": 390, "height": 860}, device_scale_factor=2)
                    page = ctx.new_page()
                    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.expose_function("__bridgeCallTool", bridge_call_tool)
                    page.expose_function("__bridgeRecord", bridge_record)
                    page.set_content(host_html)
                    page.evaluate("doc => window.__mountApp(doc)", app_doc)

                    app_frame = page.frame_locator("#mcpAppFrame")
                    app_frame.locator('.card[data-card-key="3D"] iframe.card-iframe').wait_for(state="visible", timeout=8000)
                    page.wait_for_timeout(200)

                    # 1. Linear baseline (1 -> 2 -> 3): ZERO branching chrome!
                    self.assertTrue(app_frame.locator("#genTrail").is_hidden(), "Linear run must hide #genTrail")
                    self.assertEqual(app_frame.locator(".gen-btn.off-path").count(), 0)
                    self.assertEqual(app_frame.locator(".jump-mark").count(), 0)
                    self.assertEqual(app_frame.locator("#hintText").get_attribute("data-intent"), "inplace")

                    # Quiet Kept audit on Gen 3 (1A is Kept, not selected): NO green border on card or .status-pill.done
                    child_frames = [f for f in page.frames if f != page.main_frame]
                    app_child = next(f for f in child_frames if f.parent_frame == page.main_frame)
                    quiet_audit = app_child.evaluate(
                        """() => {
                          const c1a = document.querySelector('.card[data-card-key="1A"]');
                          const pill = document.getElementById('statusPill');
                          const ktag = document.querySelector('.gen-kept-tag');
                          const isGreen = (s) => /rgb\\(\\s*(?:35|63|126|26),\\s*(?:134|185|231|127)/i.test(String(s || ''));
                          return {
                            cardBorderGreen: c1a ? isGreen(getComputedStyle(c1a).borderColor) : false,
                            pillColorGreen: pill ? isGreen(getComputedStyle(pill).color) : false,
                            pillBorderGreen: pill ? isGreen(getComputedStyle(pill).borderColor) : false,
                            ktagColorGreen: ktag ? isGreen(getComputedStyle(ktag).color) : false
                          };
                        }"""
                    )
                    self.assertFalse(any(quiet_audit.values()), f"Quiet Kept green audit failed: {quiet_audit}")

                    if shot_dir_env:
                        page.screenshot(path=str(shot_dir / "mcp-branch-linear-390.png"), full_page=False)

                    # 2. Switch to older tab Gen 1 -> live #hintText previews branch as Gen 4 from Gen 1
                    app_frame.locator('.gen-btn[data-gen-num="1"]').click()
                    app_frame.locator('.card[data-card-key="1C"] iframe.card-iframe').wait_for(state="visible", timeout=5000)
                    self.assertEqual(app_frame.locator("#hintText").get_attribute("data-intent"), "branch")
                    self.assertIn("Gen 4 from Gen 1", app_frame.locator("#hintText").inner_text())

                    # Record 1C iframe node before branching so we prove zero iframe reload Gen 1 -> Gen 4 -> Gen 5
                    app_child.evaluate(
                        "() => { window.__ref1C = document.querySelector('.card[data-card-key=\"1C\"] iframe.card-iframe'); }"
                    )

                    # Tag 1C on Gen 1 and Send -> branches as Gen 4 ↳1 keeping 1C!
                    app_frame.locator('.card[data-card-key="1C"]').click()
                    self.assertEqual(app_frame.locator("#hintText").get_attribute("data-intent"), "branch")
                    app_frame.locator("#sendBtn").click()

                    app_frame.locator('.gen-btn.active[data-gen-num="4"]').wait_for(state="visible", timeout=5000)
                    # Child-first jump notation on Gen 4: "Gen 4 ↳1" (never "1↳4")
                    g4_txt = app_frame.locator('.gen-btn.active[data-gen-num="4"]').inner_text()
                    self.assertIn("Gen 4", g4_txt)
                    self.assertIn("↳1", g4_txt)
                    self.assertNotIn("1↳4", g4_txt)

                    # 1C stayed mounted with renderCount === "1"
                    same_1c = app_child.evaluate(
                        "() => { const cur = document.querySelector('.card[data-card-key=\"1C\"] iframe.card-iframe'); "
                        "return cur !== null && cur === window.__ref1C && cur.dataset.renderCount === '1'; }"
                    )
                    self.assertTrue(same_1c, "1C iframe must not reload across Gen 1 -> Gen 4 branch")

                    # Off-path tabs 2 and 3 have dashed class and data-on-path="false"
                    self.assertEqual(app_frame.locator('.gen-btn[data-gen-num="2"]').get_attribute("data-on-path"), "false")
                    self.assertEqual(app_frame.locator('.gen-btn[data-gen-num="3"]').get_attribute("data-on-path"), "false")
                    self.assertIn("off-path", app_frame.locator('.gen-btn[data-gen-num="2"]').get_attribute("class") or "")

                    # Trail is visible and shows Path 1 › Gen 4
                    self.assertTrue(app_frame.locator("#genTrail").is_visible())
                    trail_txt = app_frame.locator("#genTrail").inner_text()
                    self.assertIn("Path", trail_txt)
                    self.assertIn("1", trail_txt)
                    self.assertIn("Gen 4", trail_txt)

                    # Write 4A, 4B, 4D directly, then create Gen 5 keeping 4A and 1C
                    for k, title in (("4A", "Midnight Indigo"), ("4B", "Birch Minimal"), ("4D", "Rose Clay")):
                        self._write_card(watch_dir, k, title)
                    app_frame.locator('.card[data-card-key="4A"] iframe.card-iframe').wait_for(state="visible", timeout=5000)

                    app_frame.locator('.card[data-card-key="4A"]').click()
                    app_frame.locator('.card[data-card-key="1C"]').click()
                    self.assertEqual(app_frame.locator("#hintText").get_attribute("data-intent"), "keep")
                    self.assertIn("Will create Gen 5", app_frame.locator("#hintText").inner_text())
                    app_frame.locator("#sendBtn").click()
                    app_frame.locator('.gen-btn.active[data-gen-num="5"]').wait_for(state="visible", timeout=5000)
                    for k, title in (("5B", "Warm Sand"), ("5D", "Ochre Sunburst")):
                        self._write_card(watch_dir, k, title)
                    app_frame.locator('.card[data-card-key="5D"] iframe.card-iframe').wait_for(state="visible", timeout=5000)

                    # Verify Gen 5 trail = Path 1 › 4 › Gen 5, and inactive Gen 4 chip shows compact "4 ↳1"
                    g4_compact = app_frame.locator('.gen-btn[data-gen-num="4"]').inner_text()
                    self.assertIn("4", g4_compact)
                    self.assertIn("↳1", g4_compact)
                    self.assertIn("Gen 5", app_frame.locator("#genTrail").inner_text())

                    # Verify revise hint shows shared gens when typing "@1C make button gold"
                    app_frame.locator("#promptInput").fill("@1C make button gold")
                    self.assertEqual(app_frame.locator("#hintText").get_attribute("data-intent"), "revise")
                    self.assertIn("Revising 1C in place", app_frame.locator("#hintText").inner_text())
                    self.assertIn("also shown in Gen", app_frame.locator("#hintText").inner_text())

                    # Verify FROM_GEN_RE live preview
                    app_frame.locator("#promptInput").fill("branch from gen 2 with icy tones")
                    self.assertEqual(app_frame.locator("#hintText").get_attribute("data-intent"), "branch")
                    self.assertIn("Gen 6 from Gen 2", app_frame.locator("#hintText").inner_text())
                    app_frame.locator("#promptInput").fill("")

                    # Bug 3 end-to-end in MCP App: untagged follow-up on newest childless Gen 5 (keeping 4A, 1C)
                    # MUST regenerate Gen 5's own keys (5B, 5D) in place, preserving parent_gen=4 and kept 4A/1C (NOT spawning Gen 6!)
                    app_frame.locator("#promptInput").fill("make typography warmer")
                    app_frame.locator("#sendBtn").click()
                    page.wait_for_timeout(250)
                    self.assertEqual(app_frame.locator(".gen-btn").count(), 5, "In-place regenerate on newest childless Gen 5 must NOT spawn Gen 6")
                    self.assertEqual(app_frame.locator('.gen-btn.active').get_attribute("data-gen-num"), "5")
                    self.assertEqual(app_frame.locator('.card[data-card-key="4A"] .card-regen-overlay').count(), 0)
                    self.assertEqual(app_frame.locator('.card[data-card-key="1C"] .card-regen-overlay').count(), 0)
                    self.assertEqual(app_frame.locator('.card[data-card-key="5B"][data-regenerating="true"]').count(), 1)
                    self.assertEqual(app_frame.locator('.card[data-card-key="5D"][data-regenerating="true"]').count(), 1)
                    for k, title in (("5B", "Warm Sand"), ("5D", "Ochre Sunburst")):
                        self._write_card(watch_dir, k, title + " v2")
                    app_frame.locator('.card[data-card-key="5D"] iframe.card-iframe').wait_for(state="visible", timeout=5000)

                    # Click trail crumb "1" -> jumps to Gen 1 and shows "next → 2 · 4"
                    app_frame.locator('#genTrail .trail-crumb[data-trail-gen="1"]').click()
                    app_frame.locator('.gen-btn.active[data-gen-num="1"]').wait_for(state="visible", timeout=3000)
                    self.assertIn("next →", app_frame.locator("#genTrail").inner_text())
                    self.assertEqual(app_frame.locator('#genTrail .trail-next[data-trail-gen="2"]').count(), 1)
                    self.assertEqual(app_frame.locator('#genTrail .trail-next[data-trail-gen="4"]').count(), 1)
                    # Click next -> 4
                    app_frame.locator('#genTrail .trail-next[data-trail-gen="4"]').click()
                    app_frame.locator('.gen-btn.active[data-gen-num="4"]').wait_for(state="visible", timeout=3000)
                    # Back to Gen 5
                    app_frame.locator('.gen-btn[data-gen-num="5"]').click()
                    app_frame.locator('.gen-btn.active[data-gen-num="5"]').wait_for(state="visible", timeout=3000)

                    # Width & theme sweep: 360, 390, 480 in dark & light
                    for width in (360, 390, 480):
                        page.set_viewport_size({"width": width, "height": 860})
                        for theme in ("dark", "light"):
                            page.evaluate("t => window.__setTheme(t)", theme)
                            page.wait_for_timeout(120)
                            overflow = app_child.evaluate(
                                "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
                            )
                            self.assertFalse(overflow, f"Horizontal overflow at {width}px ({theme})")
                            if shot_dir_env and width == 390:
                                page.screenshot(path=str(shot_dir / f"mcp-branch-gen5-390-{theme}.png"), full_page=False)
                            if shot_dir_env and width == 360 and theme == "dark":
                                page.screenshot(path=str(shot_dir / "mcp-branch-gen5-360-dark.png"), full_page=False)
                            if shot_dir_env and width == 480 and theme == "dark":
                                page.screenshot(path=str(shot_dir / "mcp-branch-gen5-480-dark.png"), full_page=False)

                    # 3. 12-gen overflow test: 10A/12C rendering, inline +N chip, middle-truncated trail
                    page.evaluate("t => window.__setTheme(t)", "dark")
                    page.set_viewport_size({"width": 390, "height": 860})
                    m12 = json.loads((watch_dir / "grid_manifest.json").read_text(encoding="utf-8"))
                    extra = {
                        "6": {"gen": 6, "parent_gen": 2, "slots": ["6A", "1B", "6C", "6D"], "kept_keys": ["1B"]},
                        "7": {"gen": 7, "parent_gen": 6, "slots": ["6A", "7B", "6C", "7D"], "kept_keys": ["6A", "6C"]},
                        "8": {"gen": 8, "parent_gen": 5, "slots": ["4A", "8B", "1C", "8D"], "kept_keys": ["4A", "1C"]},
                        "9": {"gen": 9, "parent_gen": 4, "slots": ["9A", "4B", "9C", "9D"], "kept_keys": ["4B"]},
                        "10": {"gen": 10, "parent_gen": 8, "slots": ["10A", "10B", "1C", "10D"], "kept_keys": ["1C"]},
                        "11": {"gen": 11, "parent_gen": 8, "slots": ["11A", "8B", "11C", "11D"], "kept_keys": ["8B"]},
                        "12": {"gen": 12, "parent_gen": 10, "slots": ["10A", "12B", "12C", "12D"], "kept_keys": ["10A"]},
                    }
                    m12["generations"].update(extra)
                    (watch_dir / "grid_manifest.json").write_text(json.dumps(m12), encoding="utf-8")
                    for gk in ("6A", "6C", "6D", "7B", "7D", "8B", "8D", "9A", "9C", "9D", "10A", "10B", "10D", "11A", "11C", "11D", "12B", "12C", "12D"):
                        self._write_card(watch_dir, gk, f"Concept {gk}")
                    app_frame.locator("#refreshBtn").click()
                    app_frame.locator('.gen-btn.active[data-gen-num="12"]').wait_for(state="visible", timeout=5000)
                    app_frame.locator('.card[data-card-key="10A"]').wait_for(state="visible", timeout=4000)
                    app_frame.locator('.card[data-card-key="12C"]').wait_for(state="visible", timeout=4000)
                    # Inline +N overflow toggle present & expands in place
                    ov = app_frame.locator("#overflowToggle")
                    self.assertTrue(ov.is_visible())
                    self.assertTrue(ov.inner_text().startswith("+"))
                    # Trail middle-truncated (path is [1, 4, 5, 8, 10, 12] -> 6 hops > 5)
                    self.assertIn("…", app_frame.locator("#genTrail").inner_text())
                    ov.click()
                    self.assertIn("Hide", ov.inner_text())
                    overflow_12 = app_child.evaluate(
                        "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
                    )
                    self.assertFalse(overflow_12, "Horizontal overflow on 12-gen expanded view at 390px")
                    if shot_dir_env:
                        page.screenshot(path=str(shot_dir / "mcp-branch-12gens-390.png"), full_page=False)

                    # Reported height stays <= 920
                    for h in host_events["reported_heights"]:
                        self.assertLessEqual(h, 920)

                    ctx.close()
                    browser.close()
            finally:
                server.shutdown()

            self.assertEqual(host_events["csp_violations"], [], f"CSP violations: {host_events['csp_violations']}")
            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Page errors: {page_errors}")


class WebBranchingParityPlaywrightTests(unittest.TestCase):
    """Verify desktop standalone web UI (#topGenTabs, #genTrail, indented #railGenTree)."""

    def test_web_branching_tabs_trail_and_indented_rail_tree(self) -> None:
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp) / "workspace"
            watch_dir.mkdir(parents=True, exist_ok=True)
            manifest = {
                "topic": "Nordic Coffee Roasters",
                "count": 4,
                "status": "ready",
                "generations": {
                    "1": {"gen": 1, "parent_gen": None, "slots": ["1A", "1B", "1C", "1D"], "kept_keys": []},
                    "2": {"gen": 2, "parent_gen": 1, "slots": ["1A", "1B", "2C", "2D"], "kept_keys": ["1A", "1B"]},
                    "3": {"gen": 3, "parent_gen": 2, "slots": ["1A", "1B", "2C", "3D"], "kept_keys": ["1A", "1B", "2C"]},
                    "4": {"gen": 4, "parent_gen": 1, "slots": ["4A", "4B", "1C", "4D"], "kept_keys": ["1C"]},
                    "5": {"gen": 5, "parent_gen": 4, "slots": ["4A", "5B", "1C", "5D"], "kept_keys": ["4A", "1C"]},
                },
            }
            (watch_dir / "grid_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            for k in ("1A", "1B", "1C", "1D", "2C", "2D", "3D", "4A", "4B", "4D", "5B", "5D"):
                (watch_dir / f"{k}.html").write_text(
                    f"<!DOCTYPE html><html><head><title>Design {k}</title></head><body><h1>{k}</h1></body></html>",
                    encoding="utf-8",
                )

            srv = grid_server.StudioSheetServer(watch_dir=watch_dir, host="127.0.0.1", port=0, default_count=4)
            port = srv.start()
            console_errors: list[str] = []
            page_errors: list[str] = []
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
                    page = ctx.new_page()
                    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
                    page.wait_for_selector('#topGenTabs .gen-tab[data-gen-num="5"]', timeout=5000)

                    # Full label on branched tab Gen 4 includes "from Gen 1"
                    g4_tab = page.locator('#topGenTabs .gen-tab[data-gen-num="4"]')
                    self.assertIn("from Gen 1", g4_tab.inner_text())

                    # Click Gen 5 -> trail shows Path 1 › 4 › Gen 5, and Gen 2/3 are off-path
                    page.click('#topGenTabs .gen-tab[data-gen-num="5"]')
                    self.assertTrue(page.locator("#genTrail").is_visible())
                    trail_txt = page.locator("#genTrail").inner_text()
                    self.assertIn("Path", trail_txt)
                    self.assertIn("Gen 5", trail_txt)
                    self.assertEqual(page.locator('#topGenTabs .gen-tab[data-gen-num="2"]').get_attribute("data-on-path"), "false")

                    # Switch to Split Rail -> verify indented branch tree with tree connectors (├─, └─)
                    page.click('[data-layout="split"]')
                    page.wait_for_selector("#railGenTree .tree-node", timeout=3000)
                    tree_txt = page.locator("#railGenTree").inner_text()
                    self.assertTrue("├─" in tree_txt or "└─" in tree_txt, f"Expected indented tree connectors in rail: {tree_txt}")
                    # Verify Gen 4 is indented under Gen 1 (depth 1) and Gen 5 under Gen 4 (depth 2)
                    self.assertEqual(page.locator('#railGenTree .tree-node[data-gen-num="1"]').get_attribute("data-depth"), "0")
                    self.assertEqual(page.locator('#railGenTree .tree-node[data-gen-num="4"]').get_attribute("data-depth"), "1")
                    self.assertEqual(page.locator('#railGenTree .tree-node[data-gen-num="5"]').get_attribute("data-depth"), "2")

                    # Bug 3 end-to-end in Web UI: untagged follow-up on newest childless Gen 5 (keeping 4A, 1C)
                    # MUST POST regenerate_all on Gen 5 (parent_gen=4, keep=["4A","1C"], targets=["5B","5D"]), NOT spawn Gen 6!
                    page.click('[data-layout="studio"]')
                    page.click('#topGenTabs .gen-tab[data-gen-num="5"]')
                    page.click("#bottomPromptInput")
                    page.keyboard.type("make typography bolder")
                    page.click("#sendReplyBtn")
                    page.wait_for_function("() => window.__lastReplyResponse && window.__lastReplyResponse.plan", timeout=4000)
                    web_plan = page.evaluate("() => window.__lastReplyResponse.plan")
                    self.assertEqual(web_plan["mode"], "regenerate_all")
                    self.assertEqual(web_plan["target_gen"], 5)
                    self.assertEqual(web_plan["parent_gen"], 4)
                    self.assertEqual(web_plan["keep"], ["4A", "1C"])
                    self.assertEqual(web_plan["targets"], ["5B", "5D"])
                    self.assertEqual(page.locator('#topGenTabs .gen-tab').count(), 5)

                    ctx.close()
                    browser.close()
            finally:
                srv.stop()

            self.assertEqual(console_errors, [])
            self.assertEqual(page_errors, [])


if __name__ == "__main__":
    unittest.main()
