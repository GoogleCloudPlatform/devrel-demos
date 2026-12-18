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
"""Backend tests for multi-project storage, safe staging, and MCP/HTTP contracts."""

from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import http.client
import io
import json
import os
import pathlib
import queue
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import grid_server  # noqa: E402
import mcp_server  # noqa: E402
import run_grid  # noqa: E402


def _call_tool(
    server: mcp_server.FlashDesignGridMcpServer,
    name: str,
    arguments: dict[str, Any] | None = None,
    req_id: int = 1,
) -> dict[str, Any]:
    resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    assert resp is not None, f"Expected response for tool {name}"
    assert "result" in resp, f"Expected result for tool {name}, got {resp}"
    return resp["result"]


def _sha256_file(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _http_json(url: str, method: str = "GET", body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw}
        return err.code, parsed


def _http_text(url: str) -> tuple[int, str, str]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            ctype = resp.headers.get("Content-Type", "")
            return resp.status, ctype, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        ctype = err.headers.get("Content-Type", "") if err.headers else ""
        return err.code, ctype, err.read().decode("utf-8", errors="replace")


def _seed_legacy_coffee_shop_workspace(ws: pathlib.Path) -> dict[str, str]:
    """Populate a legacy flat 16-card Gen 1..3 HTML website workspace and return file SHA-256 map."""
    ws.mkdir(parents=True, exist_ok=True)
    letters = grid_server.ALL_LETTERS
    g1_slots = [f"1{ch}" for ch in letters]
    g2_slots = ["1A", "1B"] + [f"2{ch}" for ch in letters[2:]]
    g3_slots = ["1A", "1B", "2C"] + [f"3{ch}" for ch in letters[3:]]

    briefs: dict[str, dict[str, Any]] = {}
    revisions: dict[str, int] = {}
    all_keys = g1_slots + [f"2{ch}" for ch in letters[2:]] + [f"3{ch}" for ch in letters[3:]]
    hashes: dict[str, str] = {}

    for ck in all_keys:
        html_doc = (
            f"<!DOCTYPE html><html><head><title>{ck} · Vancouver Coffee Roaster</title></head>"
            f"<body><h1>Vancouver Coffee Website {ck}</h1><p>Gastown espresso site {ck}</p></body></html>\n"
        )
        fp = ws / f"{ck}.html"
        fp.write_text(html_doc, encoding="utf-8")
        hashes[fp.name] = _sha256_file(fp)
        briefs[ck] = {"name": f"Vancouver Coffee {ck}", "accent": "#c07a45"}
        revisions[ck] = 1

    manifest = {
        "topic": "Vancouver Coffee Shop Websites",
        "count": 16,
        "status": "ready",
        "artifact_type": "html",
        "kept_keys": ["1A", "1B", "2C"],
        "briefs": briefs,
        "revisions": revisions,
        "generations": {
            "1": {
                "gen": 1,
                "count": 16,
                "slots": g1_slots,
                "kept_keys": [],
                "target_keys": g1_slots,
                "parent_gen": None,
                "instruction": "Vancouver Coffee Shop Websites",
            },
            "2": {
                "gen": 2,
                "count": 16,
                "slots": g2_slots,
                "kept_keys": ["1A", "1B"],
                "target_keys": [f"2{ch}" for ch in letters[2:]],
                "parent_gen": 1,
                "instruction": "Keep 1A and 1B",
            },
            "3": {
                "gen": 3,
                "count": 16,
                "slots": g3_slots,
                "kept_keys": ["1A", "1B", "2C"],
                "target_keys": [f"3{ch}" for ch in letters[3:]],
                "parent_gen": 2,
                "instruction": "Keep 1A, 1B, 2C",
            },
        },
    }
    mpath = ws / "grid_manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    hashes[mpath.name] = _sha256_file(mpath)

    rpath = ws / "replies.jsonl"
    rpath.write_text(json.dumps({"id": "rep-1", "message": "Keep 1A and 1B"}) + "\n", encoding="utf-8")
    hashes[rpath.name] = _sha256_file(rpath)
    return hashes


class MultiProjectIsolationTests(unittest.TestCase):
    """Tests for legacy website-to-SVG logo isolation, Turn-1 races, and lazy migration."""

    def test_legacy_website_to_new_svg_logo_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "workspace"
            legacy_hashes = _seed_legacy_coffee_shop_workspace(ws)
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=16)
            try:
                # Parallel Turn-1 call: open_design_grid + stage_generation for 4 SVG logos
                barrier = threading.Barrier(2)

                def call_open() -> dict[str, Any]:
                    barrier.wait(timeout=5)
                    return _call_tool(
                        server,
                        "open_design_grid",
                        {"topic": "Simple coffee shop logo", "count": 4},
                        req_id=10,
                    )

                def call_stage() -> dict[str, Any]:
                    barrier.wait(timeout=5)
                    return _call_tool(
                        server,
                        "stage_generation",
                        {
                            "topic": "Simple coffee shop logo",
                            "count": 4,
                            "gen": 1,
                            "artifact_type": "svg",
                        },
                        req_id=11,
                    )

                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    fut_open = pool.submit(call_open)
                    fut_stage = pool.submit(call_stage)
                    open_res = fut_open.result()
                    stage_res = fut_stage.result()

                self.assertFalse(open_res.get("isError", False))
                self.assertFalse(stage_res.get("isError", False))
                stage_sc = stage_res["structuredContent"]

                self.assertIn("project_id", stage_sc)
                self.assertIn("project_dir", stage_sc)
                self.assertIn("state_version", stage_sc)
                proj2_id = stage_sc["project_id"]
                self.assertNotEqual(proj2_id, "default")
                self.assertEqual(stage_sc["targets"], ["1A", "1B", "1C", "1D"])

                # Write 4 SVG logos for Project 2
                for key, label in (
                    ("1A", "Nordic Stamp"),
                    ("1B", "Roast Monogram"),
                    ("1C", "Bean Geometry"),
                    ("1D", "Minimal Cup"),
                ):
                    w_res = _call_tool(
                        server,
                        "write_design_cell",
                        {
                            "cell_key": key,
                            "artifact_type": "svg",
                            "name": label,
                            "content": (
                                f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
                                f'<circle cx="100" cy="100" r="64" fill="#d97706"/>'
                                f'<text x="100" y="108" text-anchor="middle">{label}</text></svg>'
                            ),
                        },
                        req_id=20,
                    )
                    self.assertFalse(w_res.get("isError", False))
                    self.assertEqual(w_res["structuredContent"]["project_id"], proj2_id)

                st2 = _call_tool(server, "get_grid_state", {}, req_id=30)["structuredContent"]
                self.assertEqual(st2["project_id"], proj2_id)
                self.assertEqual(st2["topic"], "Simple coffee shop logo")
                self.assertEqual(st2["artifact_type"], "svg")
                self.assertEqual(len(st2["generations"]), 1)
                self.assertEqual(st2["generations"][0]["gen"], 1)
                self.assertEqual(st2["generations"][0]["count"], 4)
                self.assertEqual(st2["generations"][0]["ready_count"], 4)
                for cell in st2["generations"][0]["cells"]:
                    self.assertEqual(cell["kind"], "svg")
                    self.assertEqual(cell["status"], "ready")

                # projects list has both newest-first with exact required schema keys
                projects = st2["projects"]
                self.assertEqual(len(projects), 2)
                expected_keys = {
                    "id",
                    "topic",
                    "gen_count",
                    "ready_count",
                    "slot_count",
                    "artifact_type",
                    "status",
                    "active",
                    "created_at",
                    "updated_at",
                }
                for item in projects:
                    self.assertEqual(set(item.keys()), expected_keys)
                self.assertEqual(projects[0]["id"], proj2_id)
                self.assertTrue(projects[0]["active"])
                self.assertEqual(projects[0]["artifact_type"], "svg")
                self.assertEqual(projects[0]["gen_count"], 1)
                self.assertEqual(projects[0]["ready_count"], 4)
                self.assertEqual(projects[0]["slot_count"], 4)

                proj1 = projects[1]
                proj1_id = proj1["id"]
                self.assertFalse(proj1["active"])
                self.assertEqual(proj1["topic"], "Vancouver Coffee Shop Websites")
                self.assertEqual(proj1["artifact_type"], "html")
                self.assertEqual(proj1["gen_count"], 3)
                self.assertEqual(proj1["slot_count"], 16)

                # Verify exact SHA-256 preservation of every migrated legacy file on disk
                proj1_dir = ws / "projects" / proj1_id
                self.assertTrue(proj1_dir.is_dir())
                for fname, expected_sha in legacy_hashes.items():
                    migrated = proj1_dir / fname
                    self.assertTrue(migrated.is_file(), f"Missing migrated legacy file {fname}")
                    self.assertEqual(_sha256_file(migrated), expected_sha, f"SHA-256 drift on {fname}")

                # Switch back to Project 1 via open_design_grid(project_id=proj1_id)
                sw_res = _call_tool(server, "open_design_grid", {"project_id": proj1_id}, req_id=40)
                self.assertFalse(sw_res.get("isError", False))
                st1 = sw_res["structuredContent"]
                self.assertEqual(st1["project_id"], proj1_id)
                self.assertEqual(st1["topic"], "Vancouver Coffee Shop Websites")
                self.assertEqual([g["gen"] for g in st1["generations"]], [1, 2, 3])
                self.assertEqual(st1["generations"][2]["count"], 16)
                for fname, expected_sha in legacy_hashes.items():
                    self.assertEqual(_sha256_file(proj1_dir / fname), expected_sha)
            finally:
                server.shutdown()

    def test_parallel_turn1_race_stress_no_corruption_or_ghosts(self) -> None:
        for trial in range(4):
            with tempfile.TemporaryDirectory() as tmp:
                ws = pathlib.Path(tmp) / "workspace"
                _seed_legacy_coffee_shop_workspace(ws)
                server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=16)
                try:
                    barrier = threading.Barrier(4)
                    versions: list[int] = []
                    vlock = threading.Lock()

                    def worker(idx: int) -> dict[str, Any]:
                        barrier.wait(timeout=5)
                        if idx == 0:
                            res = _call_tool(
                                server,
                                "stage_generation",
                                {"topic": f"Fresh Logo Trial {trial}", "count": 4, "gen": 1, "artifact_type": "svg"},
                                req_id=100 + idx,
                            )
                        else:
                            res = _call_tool(
                                server,
                                "open_design_grid",
                                {"topic": f"Fresh Logo Trial {trial}", "count": 4},
                                req_id=100 + idx,
                            )
                        sc = res["structuredContent"]
                        with vlock:
                            versions.append(int(sc["state_version"]))
                        return res

                    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                        results = list(pool.map(worker, range(4)))
                    for r in results:
                        self.assertFalse(r.get("isError", False))

                    pjson = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                    self.assertEqual(len(pjson["projects"]), 2, f"Ghost projects created on trial {trial}: {pjson}")
                    topics = {p["topic"] for p in pjson["projects"]}
                    self.assertIn("Vancouver Coffee Shop Websites", topics)
                    self.assertIn(f"Fresh Logo Trial {trial}", topics)

                    legacy_id = pjson["legacy_default_id"]
                    legacy_manifest = grid_server._read_manifest(ws / "projects" / legacy_id)
                    self.assertEqual(legacy_manifest["topic"], "Vancouver Coffee Shop Websites")
                    self.assertEqual(legacy_manifest["count"], 16)

                    # State versions must be positive and monotonic with subsequent mutations
                    st_after = _call_tool(server, "get_grid_state", {}, req_id=200)["structuredContent"]
                    self.assertGreaterEqual(int(st_after["state_version"]), max(versions))
                finally:
                    server.shutdown()


class SafeStagingAndBackgroundIngestTests(unittest.TestCase):
    """Tests for dot-dir detection, OS-temp staging, 40ms ingest, background completion, and crash recovery."""

    def test_needs_safe_staging_dir_detection(self) -> None:
        self.assertTrue(grid_server._needs_safe_staging_dir(pathlib.Path("/tmp/u/.gemini/plugin_data/workspace")))
        self.assertTrue(grid_server._needs_safe_staging_dir(pathlib.Path("/Users/alice/Library/Application Support/App/ws")))
        self.assertFalse(grid_server._needs_safe_staging_dir(pathlib.Path(tempfile.gettempdir()) / "fdg-plain-ws"))

    def test_hidden_dotdir_staging_40ms_ingest_and_background_completion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / ".gemini" / "plugin_data" / "workspace"
            _seed_legacy_coffee_shop_workspace(ws)
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=16)
            try:
                stage_res = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Hidden Dotdir SVG Logos", "count": 4, "gen": 1, "artifact_type": "svg"},
                    req_id=1,
                )
                self.assertFalse(stage_res.get("isError", False))
                sc = stage_res["structuredContent"]
                proj2_id = sc["project_id"]
                proj2_dir = pathlib.Path(sc["project_dir"]).resolve()
                stage_dir = pathlib.Path(sc["watch_dir"]).resolve()

                temp_root = pathlib.Path(tempfile.gettempdir()).expanduser().resolve()
                self.assertTrue(stage_dir.is_relative_to(temp_root), f"Expected watch_dir under {temp_root}, got {stage_dir}")
                self.assertNotEqual(stage_dir, proj2_dir)
                for key in ("1A", "1B", "1C", "1D"):
                    tp = pathlib.Path(sc["target_paths"][key]).resolve()
                    self.assertEqual(tp, stage_dir / f"{key}.svg")

                # Switch active project back to Project 1 BEFORE subagents write Project 2's SVGs
                st_now = _call_tool(server, "get_grid_state", {}, req_id=2)["structuredContent"]
                proj1_id = next(p["id"] for p in st_now["projects"] if p["id"] != proj2_id)
                sw_res = _call_tool(server, "app_switch_project", {"project_id": proj1_id}, req_id=3)
                self.assertFalse(sw_res.get("isError", False))
                self.assertEqual(sw_res["structuredContent"]["project_id"], proj1_id)

                # Subagents write 1A.svg..1D.svg into Project 2's staging target_paths while Project 1 is active
                for key in ("1A", "1B", "1C", "1D"):
                    svg_doc = (
                        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
                        f'<rect width="120" height="120" fill="#111"/><text x="60" y="65">{key}</text></svg>\n'
                    )
                    pathlib.Path(sc["target_paths"][key]).write_text(svg_doc, encoding="utf-8")

                # Poll up to 2.5s for 40ms watcher to ingest all 4 into Project 2 and finish background worker
                deadline = time.monotonic() + 2.5
                proj2_done = False
                while time.monotonic() < deadline:
                    st_p2 = _call_tool(server, "get_grid_state", {"project_id": proj2_id}, req_id=4)["structuredContent"]
                    if (
                        st_p2["worker_run"]["phase"] == "done"
                        and st_p2["status"] == "ready"
                        and st_p2["generations"][0]["ready_count"] == 4
                    ):
                        proj2_done = True
                        break
                    time.sleep(0.05)

                self.assertTrue(proj2_done, "Background Project 2 did not finish ingesting/completing while Project 1 was active")

                # Canonical project dir has all 4 SVGs AND staged files were NOT unlinked
                for key in ("1A", "1B", "1C", "1D"):
                    self.assertTrue((proj2_dir / f"{key}.svg").is_file())
                    self.assertTrue(pathlib.Path(sc["target_paths"][key]).is_file())

                # Stale opposite-extension file cleanup during _ingest_staged_files
                stale_html = proj2_dir / "1A.html"
                stale_html.write_text("<!DOCTYPE html><html><body>Stale HTML</body></html>", encoding="utf-8")
                updated_svg = (
                    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
                    '<rect width="120" height="120" fill="#222"/><text x="60" y="65">1A v2</text></svg>\n'
                )
                pathlib.Path(sc["target_paths"]["1A"]).write_text(updated_svg, encoding="utf-8")
                deadline2 = time.monotonic() + 2.0
                while time.monotonic() < deadline2 and stale_html.exists():
                    time.sleep(0.04)
                self.assertFalse(stale_html.exists(), "Staged SVG ingest must unlink stale opposite-extension .html")

                # Project 1 remained active and untouched; projects list shows Project 2 ready (4/4)
                st_active = _call_tool(server, "get_grid_state", {}, req_id=5)["structuredContent"]
                self.assertEqual(st_active["project_id"], proj1_id)
                p2_summary = next(p for p in st_active["projects"] if p["id"] == proj2_id)
                self.assertEqual(p2_summary["status"], "ready")
                self.assertEqual(p2_summary["ready_count"], 4)
            finally:
                server.shutdown()

    def test_startup_staged_file_crash_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / ".gemini" / "plugin_data" / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            # Pre-seed canonical 1A.html (newer) and missing 1B.html
            canonical_1a = ws / "1A.html"
            canonical_1a.write_text("<!DOCTYPE html><html><body><h1>Canonical Newer 1A</h1></body></html>", encoding="utf-8")

            stage_dir = grid_server.resolve_staging_dir(ws, "default")
            staged_1a = stage_dir / "1A.html"
            staged_1a.write_text("<!DOCTYPE html><html><body><h1>Stale Staged 1A</h1></body></html>", encoding="utf-8")
            # Force staged 1A older than canonical 1A
            older_t = canonical_1a.stat().st_mtime - 60.0
            os.utime(staged_1a, (older_t, older_t))

            staged_1b = stage_dir / "1B.html"
            staged_1b.write_text("<!DOCTYPE html><html><body><h1>Recovered Staged 1B</h1></body></html>", encoding="utf-8")

            srv = grid_server.StudioSheetServer(watch_dir=ws, host="127.0.0.1", port=0, default_count=4)
            srv.start()
            try:
                self.assertTrue((ws / "1B.html").is_file())
                self.assertIn("Recovered Staged 1B", (ws / "1B.html").read_text(encoding="utf-8"))
                self.assertIn("Canonical Newer 1A", canonical_1a.read_text(encoding="utf-8"))
            finally:
                srv.stop()


class CrashRecoveryAndAliasTests(unittest.TestCase):
    """Tests for crash-resumable migration and legacy_default_id alias."""

    def test_crash_resumable_migration_marker_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            legacy_id = "p-675a1100-vancouver-coffee-a1b2"
            dest = ws / "projects" / legacy_id
            dest.mkdir(parents=True, exist_ok=True)

            # Simulate half-completed migration: 1A, 1B already moved; 1C, 1D, manifest, replies, attachments still in root
            moved_1a = dest / "1A.html"
            moved_1a.write_text("<!DOCTYPE html><html><body><h1>1A Moved</h1></body></html>", encoding="utf-8")
            moved_1b = dest / "1B.html"
            moved_1b.write_text("<!DOCTYPE html><html><body><h1>1B Moved</h1></body></html>", encoding="utf-8")
            root_1c = ws / "1C.html"
            root_1c.write_text("<!DOCTYPE html><html><body><h1>1C Remaining</h1></body></html>", encoding="utf-8")
            root_1d = ws / "1D.html"
            root_1d.write_text("<!DOCTYPE html><html><body><h1>1D Remaining</h1></body></html>", encoding="utf-8")
            root_manifest = ws / "grid_manifest.json"
            root_manifest.write_text(
                json.dumps({"topic": "Recovered Coffee", "count": 4, "status": "ready"}),
                encoding="utf-8",
            )
            root_replies = ws / "replies.jsonl"
            root_replies.write_text(json.dumps({"id": "r1", "message": "hello"}) + "\n", encoding="utf-8")
            att_dir = ws / "attachments"
            att_dir.mkdir(parents=True, exist_ok=True)
            att_file = att_dir / "ref.png"
            att_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")

            # Unrelated user file must stay untouched in workspace_root
            unrelated = ws / "snapshot.html"
            unrelated.write_text("<!DOCTYPE html><html><body>Snapshot</body></html>", encoding="utf-8")

            expected_hashes = {
                "1A.html": _sha256_file(moved_1a),
                "1B.html": _sha256_file(moved_1b),
                "1C.html": _sha256_file(root_1c),
                "1D.html": _sha256_file(root_1d),
                "grid_manifest.json": _sha256_file(root_manifest),
                "replies.jsonl": _sha256_file(root_replies),
            }
            unrelated_sha = _sha256_file(unrelated)

            (ws / ".migration_in_progress.json").write_text(json.dumps({"legacy_id": legacy_id}), encoding="utf-8")

            resolved_dir = grid_server.resolve_active_project_dir(ws)
            self.assertEqual(resolved_dir, dest.resolve())
            self.assertFalse((ws / ".migration_in_progress.json").exists())
            self.assertTrue((ws / "projects.json").is_file())
            self.assertTrue(unrelated.is_file())
            self.assertEqual(_sha256_file(unrelated), unrelated_sha)
            self.assertTrue((dest / "attachments" / "ref.png").is_file())

            for fname, sha in expected_hashes.items():
                self.assertTrue((dest / fname).is_file(), f"Missing {fname} after recovery")
                self.assertEqual(_sha256_file(dest / fname), sha)

            pjson = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
            self.assertEqual(pjson["legacy_default_id"], legacy_id)
            self.assertEqual(pjson["active_project_id"], legacy_id)

    def test_legacy_default_id_alias_for_staged_write_and_write_design_cell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / ".gemini" / "plugin_data" / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=4)
            try:
                # Start Project 1 in flat mode ("default")
                st1_stage = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Original Flat Project", "count": 4, "gen": 1, "artifact_type": "html"},
                    req_id=1,
                )["structuredContent"]
                self.assertEqual(st1_stage["project_id"], "default")
                default_stage_dir = pathlib.Path(st1_stage["watch_dir"])
                # Write 1A, 1B and a reply in flat mode, acknowledge the reply so _ack_reply_counts["default"] == 1
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1A", "name": "Flat 1A", "content": "<!DOCTYPE html><html><body>1A</body></html>"},
                    req_id=2,
                )
                grid_server.dispatch_reply(ws, {"message": "looks good", "gen": 1}, standalone=True)
                pend_before = _call_tool(server, "get_pending_replies", {"mark_read": True}, req_id=3)["structuredContent"]
                self.assertEqual(pend_before["count"], 1)

                # Promote flat Project 1 by staging Project 2
                st2_stage = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Second Project Logos", "count": 4, "gen": 1, "artifact_type": "svg"},
                    req_id=4,
                )["structuredContent"]
                proj2_id = st2_stage["project_id"]
                pjson = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                legacy_id = pjson["legacy_default_id"]
                self.assertNotEqual(legacy_id, proj2_id)
                legacy_dir = ws / "projects" / legacy_id

                # Subagent A writes to stale <stage_base>/default/1C.html -> MUST ingest into migrated Project 1
                (default_stage_dir / "1C.html").write_text(
                    "<!DOCTYPE html><html><body><h1>Late Staged 1C</h1></body></html>",
                    encoding="utf-8",
                )
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not (legacy_dir / "1C.html").is_file():
                    time.sleep(0.04)
                self.assertTrue((legacy_dir / "1C.html").is_file(), "Staged default/1C.html did not route to legacy_default_id")
                self.assertFalse((ws / "projects" / proj2_id / "1C.html").exists())

                # Subagent B calls write_design_cell(project_id="default", cell_key="1D", ...) -> lands in migrated Project 1
                w1d = _call_tool(
                    server,
                    "write_design_cell",
                    {
                        "project_id": "default",
                        "cell_key": "1D",
                        "name": "Late Tool 1D",
                        "content": "<!DOCTYPE html><html><body><h1>Late Tool 1D</h1></body></html>",
                    },
                    req_id=5,
                )
                self.assertFalse(w1d.get("isError", False))
                self.assertEqual(w1d["structuredContent"]["project_id"], legacy_id)
                self.assertTrue((legacy_dir / "1D.html").is_file())
                self.assertFalse((ws / "projects" / "default").exists())
                self.assertFalse((ws / "projects" / proj2_id / "1D.html").exists())

                # Switching back via project_id="default" resolves to legacy_id AND carries over acked reply count (0 unread)
                sw_back = _call_tool(server, "open_design_grid", {"project_id": "default"}, req_id=6)["structuredContent"]
                self.assertEqual(sw_back["project_id"], legacy_id)
                pend_after = _call_tool(server, "get_pending_replies", {"mark_read": False}, req_id=7)["structuredContent"]
                self.assertEqual(pend_after["count"], 0)
            finally:
                server.shutdown()


class LocateCellAndInPlaceUpdateTests(unittest.TestCase):
    """Tests for _locate_cell_source precedence, Gen-1 in-place updates, switching, reset, and HTTP routes."""

    def test_locate_cell_source_svg_vs_html_precedence_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp)
            html_1a = d / "1A.html"
            svg_1a = d / "1A.svg"
            html_1a.write_text("<!DOCTYPE html><html><body>Old HTML</body></html>", encoding="utf-8")
            svg_1a.write_text('<svg xmlns="http://www.w3.org/2000/svg"><circle r="10"/></svg>', encoding="utf-8")

            # Make HTML newer to ensure preferred_type="svg" still wins over newer HTML
            newer_t = svg_1a.stat().st_mtime + 10.0
            os.utime(html_1a, (newer_t, newer_t))
            self.assertEqual(grid_server._locate_cell_source(d, "1A", preferred_type="svg"), ("svg", svg_1a))
            self.assertEqual(grid_server._locate_cell_source(d, "1A", preferred_type="html"), ("html", html_1a))
            self.assertEqual(grid_server._locate_cell_source(d, "1A", preferred_type=None), ("html", html_1a))

            # Make SVG newer -> preferred_type=None picks SVG
            even_newer = newer_t + 10.0
            os.utime(svg_1a, (even_newer, even_newer))
            self.assertEqual(grid_server._locate_cell_source(d, "1A", preferred_type=None), ("svg", svg_1a))

            # Subfolder precedence with preferred_type="svg"
            sub = d / "1B"
            sub.mkdir()
            (sub / "index.html").write_text("<!DOCTYPE html><html><body>Sub HTML</body></html>", encoding="utf-8")
            (sub / "logo.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>', encoding="utf-8")
            self.assertEqual(grid_server._locate_cell_source(d, "1B", preferred_type="svg"), ("svg", sub / "logo.svg"))
            self.assertEqual(grid_server._locate_cell_source(d, "1B", preferred_type="html"), ("folder", sub / "index.html"))

            # write_design_cell deletes opposite-extension sibling
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=d, host="127.0.0.1", port=0, default_count=4)
            try:
                _call_tool(
                    server,
                    "write_design_cell",
                    {
                        "cell_key": "1A",
                        "artifact_type": "svg",
                        "name": "Clean SVG",
                        "content": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><circle cx="50" cy="50" r="30"/></svg>',
                    },
                    req_id=1,
                )
                self.assertTrue((d / "1A.svg").is_file())
                self.assertFalse((d / "1A.html").exists())
            finally:
                server.shutdown()

    def test_gen1_inplace_updates_preserve_manifest_and_do_not_fork(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "workspace"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=4)
            try:
                _call_tool(server, "stage_generation", {"topic": "Coffee Cards", "count": 4, "gen": 1}, req_id=1)
                for k in ("1A", "1B", "1C", "1D"):
                    _call_tool(
                        server,
                        "write_design_cell",
                        {"cell_key": k, "name": f"Orig {k}", "content": f"<!DOCTYPE html><html><body>{k}</body></html>"},
                        req_id=2,
                    )
                # 1) Explicit targets=["1A"] stays in flat project and preserves briefs/revisions for 1B..1D
                r_tgt = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Coffee Cards", "targets": ["1A"], "gen": 1},
                    req_id=3,
                )
                self.assertFalse(r_tgt.get("isError", False))
                self.assertEqual(r_tgt["structuredContent"]["project_id"], "default")
                self.assertFalse((ws / "projects.json").exists())
                m1 = grid_server._read_manifest(ws)
                self.assertEqual(m1["briefs"]["1B"]["name"], "Orig 1B")
                self.assertEqual(m1["revisions"]["1B"], 1)

                # 2) new_project=False stays in active project and preserves briefs/revisions
                r_false = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Coffee Cards v2", "count": 4, "gen": 1, "new_project": False},
                    req_id=4,
                )
                self.assertFalse(r_false.get("isError", False))
                self.assertEqual(r_false["structuredContent"]["project_id"], "default")
                self.assertFalse((ws / "projects.json").exists())
                m2 = grid_server._read_manifest(ws)
                self.assertEqual(m2["briefs"]["1C"]["name"], "Orig 1C")
                self.assertEqual(m2["revisions"]["1C"], 1)

                # 3) app_submit_reply Gen-1 staged_handoff followed by stage_generation does NOT fork!
                _call_tool(
                    server,
                    "app_submit_reply",
                    {"message": "Make everything darker and warmer", "gen": 1},
                    req_id=5,
                )
                r_handoff = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Make everything darker and warmer", "count": 4, "gen": 1},
                    req_id=6,
                )
                self.assertFalse(r_handoff.get("isError", False))
                self.assertEqual(r_handoff["structuredContent"]["project_id"], "default")
                self.assertFalse((ws / "projects.json").exists())
                m3 = grid_server._read_manifest(ws)
                self.assertEqual(m3["briefs"]["1D"]["name"], "Orig 1D")
                self.assertEqual(m3["revisions"]["1D"], 1)

                # 4) Invalid parameter combinations fail cleanly
                err_both = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Bad", "project_id": "default", "new_project": True, "gen": 1},
                    req_id=7,
                )
                self.assertTrue(err_both.get("isError", False))
                err_gen2 = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Bad", "new_project": True, "gen": 2},
                    req_id=8,
                )
                self.assertTrue(err_gen2.get("isError", False))
            finally:
                server.shutdown()

    def test_app_switch_project_dedup_1rtt_previews_and_no_updated_at_bump(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "workspace"
            _seed_legacy_coffee_shop_workspace(ws)
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=16)
            try:
                # Ensure tools/list includes app_switch_project with visibility ["app"]
                tools_resp = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                assert tools_resp is not None
                tools = {t["name"]: t for t in tools_resp["result"]["tools"]}
                self.assertIn("app_switch_project", tools)
                self.assertEqual(tools["app_switch_project"]["_meta"]["ui"]["visibility"], ["app"])

                # Create blank project via action="new"
                new1 = _call_tool(server, "app_switch_project", {"action": "new", "topic": "Draft One"}, req_id=2)
                self.assertFalse(new1.get("isError", False))
                n1_sc = new1["structuredContent"]
                draft_id = n1_sc["project_id"]
                self.assertEqual(n1_sc["previews"], {})
                self.assertEqual(len(n1_sc["state"]["projects"]), 2)

                # Calling action="new" again while active project is empty idle MUST deduplicate!
                new2 = _call_tool(server, "app_switch_project", {"action": "new"}, req_id=3)
                self.assertFalse(new2.get("isError", False))
                self.assertEqual(new2["structuredContent"]["project_id"], draft_id)
                self.assertEqual(len(new2["structuredContent"]["state"]["projects"]), 2)

                # Switch back to Project 1 and create another new project -> orphan Draft One is pruned!
                pjson_mid = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                proj1_id_mid = pjson_mid["legacy_default_id"]
                _call_tool(server, "app_switch_project", {"project_id": proj1_id_mid}, req_id=301)
                new3 = _call_tool(server, "app_switch_project", {"action": "new", "topic": "Draft Two"}, req_id=302)
                self.assertFalse(new3.get("isError", False))
                draft2_id = new3["structuredContent"]["project_id"]
                self.assertNotEqual(draft2_id, draft_id)
                self.assertEqual(len(new3["structuredContent"]["state"]["projects"]), 2)
                self.assertFalse((ws / "projects" / draft_id).exists(), "Orphan empty draft must be pruned")
                draft_id = draft2_id

                # Record updated_at before read-only switch back to Project 1
                pjson_before = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                proj1_id = pjson_before["legacy_default_id"]
                updated_before = {p["id"]: p["updated_at"] for p in pjson_before["projects"]}
                time.sleep(0.02)

                # Switch to Project 1 -> 1-RTT previews with project_id-prefixed preview_mtimes, NO updated_at bump
                sw1 = _call_tool(
                    server,
                    "app_switch_project",
                    {"project_id": proj1_id, "known_mtimes": {"1A": "stale-token"}},
                    req_id=4,
                )
                self.assertFalse(sw1.get("isError", False))
                sw1_sc = sw1["structuredContent"]
                self.assertEqual(sw1_sc["project_id"], proj1_id)
                self.assertIn("1A", sw1_sc["previews"])
                self.assertTrue(sw1_sc["preview_mtimes"]["1A"].startswith(f"{proj1_id}:"))
                self.assertTrue(sw1_sc["preview_mtimes"]["1A"].endswith(":html"))

                pjson_after = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                updated_after = {p["id"]: p["updated_at"] for p in pjson_after["projects"]}
                self.assertEqual(updated_after, updated_before, "Read-only switch must NEVER bump updated_at")

                # Test app_get_previews stale project_id bypasses wait_ms immediately and ignores stale gen
                sw2 = _call_tool(server, "app_switch_project", {"project_id": draft_id}, req_id=5)
                self.assertFalse(sw2.get("isError", False))
                t0 = time.monotonic()
                stale_poll = _call_tool(
                    server,
                    "app_get_previews",
                    {
                        "project_id": proj1_id,
                        "gen": 3,
                        "known_mtimes": {"1A": sw1_sc["preview_mtimes"]["1A"]},
                        "wait_ms": 4000,
                    },
                    req_id=6,
                )
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                self.assertLess(elapsed_ms, 800.0, f"Stale project_id poll blocked for {elapsed_ms:.0f}ms")
                sp_sc = stale_poll["structuredContent"]
                self.assertEqual(sp_sc["state"]["project_id"], draft_id)
                self.assertIn("1A", sp_sc["removed"])
            finally:
                server.shutdown()

    def test_reset_grid_clears_only_active_project_preserving_siblings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "workspace"
            legacy_hashes = _seed_legacy_coffee_shop_workspace(ws)
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=4)
            try:
                st2 = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Temp Logo Project", "count": 4, "gen": 1, "artifact_type": "svg"},
                    req_id=1,
                )["structuredContent"]
                proj2_id = st2["project_id"]
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1A", "artifact_type": "svg", "name": "Temp Logo", "content": '<svg xmlns="http://www.w3.org/2000/svg"><circle r="10"/></svg>'},
                    req_id=2,
                )
                pjson = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                proj1_id = pjson["legacy_default_id"]

                # Reset active project (Project 2)
                reset_res = _call_tool(server, "reset_grid", {"topic": "Fresh Start", "count": 4}, req_id=3)
                self.assertFalse(reset_res.get("isError", False))
                r_sc = reset_res["structuredContent"]
                self.assertEqual(r_sc["project_id"], proj2_id)
                self.assertEqual(r_sc["existing_ready_count"], 0)
                self.assertEqual(len(r_sc["projects"]), 2)

                # Project 1 sibling files remain 100% intact with identical SHA-256 hashes!
                proj1_dir = ws / "projects" / proj1_id
                for fname, sha in legacy_hashes.items():
                    self.assertTrue((proj1_dir / fname).is_file())
                    self.assertEqual(_sha256_file(proj1_dir / fname), sha)
            finally:
                server.shutdown()

    def test_standalone_http_routes_and_resolve_active_project_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "workspace"
            _seed_legacy_coffee_shop_workspace(ws)
            # In flat mode, resolve_active_project_dir returns ws directly
            self.assertEqual(grid_server.resolve_active_project_dir(ws), ws.resolve())

            srv = grid_server.StudioSheetServer(watch_dir=ws, host="127.0.0.1", port=0, default_count=4)
            port = srv.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. GET /api/projects in flat mode
                st_code, data = _http_json(f"{base}/api/projects")
                self.assertEqual(st_code, 200)
                self.assertEqual(data["active_project_id"], "default")
                self.assertEqual(len(data["projects"]), 1)

                # 2. POST /api/projects creates & activates Project 2
                st_code, created = _http_json(
                    f"{base}/api/projects",
                    method="POST",
                    body={"action": "new", "topic": "HTTP Logo Studio", "count": 4, "artifact_type": "svg"},
                )
                self.assertEqual(st_code, 200)
                self.assertTrue(created["ok"])
                proj2_id = created["project_id"]
                self.assertNotEqual(proj2_id, "default")
                proj1_id = next(p["id"] for p in created["state"]["projects"] if p["id"] != proj2_id)

                # Write an SVG into Project 2
                proj2_dir = ws / "projects" / proj2_id
                (proj2_dir / "1A.svg").write_text(
                    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><text x="10" y="50">PROJ2_LOGO</text></svg>',
                    encoding="utf-8",
                )

                # resolve_active_project_dir now points to Project 2
                self.assertEqual(grid_server.resolve_active_project_dir(ws), proj2_dir.resolve())

                # export_snapshot_html on workspace_root exports active Project 2 (not legacy flat root)
                snap_out = pathlib.Path(tmp) / "snap.html"
                grid_server.export_snapshot_html(ws, snap_out)
                self.assertIn("PROJ2_LOGO", snap_out.read_text(encoding="utf-8"))

                # preview_url in /api/state includes ?p=<proj2_id>
                _, st_now = _http_json(f"{base}/api/state")
                cell_1a = st_now["generations"][0]["cells"][0]
                self.assertIn(f"?p={proj2_id}", cell_1a["preview_url"])

                # 3. GET /sites/1A/?p=<proj1_id> serves Project 1 even while Project 2 is active
                c1, _, b1 = _http_text(f"{base}/sites/1A/?p={proj1_id}")
                self.assertEqual(c1, 200)
                self.assertIn("Vancouver Coffee Website 1A", b1)

                c2, _, b2 = _http_text(f"{base}/sites/1A/?p={proj2_id}")
                self.assertEqual(c2, 200)
                self.assertIn("PROJ2_LOGO", b2)

                # Active project served when ?p is omitted
                c_def, _, b_def = _http_text(f"{base}/sites/1A/")
                self.assertEqual(c_def, 200)
                self.assertIn("PROJ2_LOGO", b_def)

                # Invalid and unknown ?p rejected cleanly
                c_bad, _, _ = _http_text(f"{base}/sites/1A/?p=../etc")
                self.assertEqual(c_bad, 400)
                c_miss, _, _ = _http_text(f"{base}/sites/1A/?p=p-00000000-missing-0000")
                self.assertEqual(c_miss, 404)

                # 4. POST /api/projects/switch validates, switches without bumping updated_at, handles 400/404
                pjson_before = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                upd_before = {p["id"]: p["updated_at"] for p in pjson_before["projects"]}
                time.sleep(0.02)

                c_sw_bad, _ = _http_json(f"{base}/api/projects/switch", method="POST", body={"project_id": "../evil"})
                self.assertEqual(c_sw_bad, 400)
                c_sw_404, _ = _http_json(
                    f"{base}/api/projects/switch",
                    method="POST",
                    body={"project_id": "p-00000000-missing-0000"},
                )
                self.assertEqual(c_sw_404, 404)

                c_sw_ok, sw_body = _http_json(
                    f"{base}/api/projects/switch",
                    method="POST",
                    body={"project_id": proj1_id},
                )
                self.assertEqual(c_sw_ok, 200)
                self.assertTrue(sw_body["ok"])
                self.assertEqual(sw_body["project_id"], proj1_id)

                pjson_after = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                upd_after = {p["id"]: p["updated_at"] for p in pjson_after["projects"]}
                self.assertEqual(upd_after, upd_before)
                self.assertEqual(grid_server.resolve_active_project_dir(ws), (ws / "projects" / proj1_id).resolve())

                # Verify run_grid.py wires resolve_active_project_dir in main()
                run_grid_src = (SCRIPTS_DIR / "run_grid.py").read_text(encoding="utf-8")
                self.assertIn("resolve_active_project_dir", run_grid_src)
            finally:
                srv.stop()


class Round1RegressionTests(unittest.TestCase):
    """Regression coverage for cross-process sync, watcher completion, validation, and CLI isolation."""

    def test_cross_process_same_mtime_sync_resumes_marker_and_rekeys_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "workspace"
            ws.mkdir()
            (ws / "1A.html").write_text("<!DOCTYPE html><html><body>Legacy</body></html>", encoding="utf-8")
            (ws / "grid_manifest.json").write_text(json.dumps({"topic": "Legacy", "count": 4, "status": "ready"}), encoding="utf-8")
            (ws / "replies.jsonl").write_text(
                "".join(json.dumps({"id": f"r{i}", "message": f"msg {i}"}) + "\n" for i in range(4)),
                encoding="utf-8",
            )
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=4)
            try:
                srv = server.ensure_server()
                with srv._worker_lock:
                    srv._worker_runs_by_project["default"]["seq"] = 7
                    srv._staged_target_baselines["default"] = {"1A": (1, 2)}
                with server._reply_lock:
                    server._ack_reply_counts["default"] = 3

                # Simulate interrupted cross-process migration marker.
                legacy_id = "p-11111111-legacy-aaaa"
                (ws / ".migration_in_progress.json").write_text(json.dumps({"legacy_id": legacy_id}), encoding="utf-8")
                res = _call_tool(server, "open_design_grid", {}, req_id=1)
                self.assertFalse(res.get("isError", False))
                self.assertEqual(srv.active_project_id, legacy_id)
                with srv._worker_lock:
                    self.assertNotIn("default", srv._worker_runs_by_project)
                    self.assertEqual(srv._worker_runs_by_project[legacy_id]["seq"], 7)
                    self.assertIn(legacy_id, srv._staged_target_baselines)
                with server._reply_lock:
                    self.assertEqual(server._ack_reply_counts.get(legacy_id), 3)

                # Simulate another process creating and activating project 2 with forced identical mtime+size.
                proj2_id = "p-22222222-second-bbbb"
                p2_dir = ws / "projects" / proj2_id
                p2_dir.mkdir(parents=True)
                (p2_dir / "grid_manifest.json").write_text(json.dumps({"topic": "Two", "count": 4, "status": "idle"}), encoding="utf-8")
                pjson_path = ws / "projects.json"
                idx = json.loads(pjson_path.read_text(encoding="utf-8"))
                idx["projects"].append({"id": proj2_id, "topic": "Two", "artifact_type": "html", "created_at": 10, "updated_at": 20})
                p1_bytes = json.dumps({**idx, "active_project_id": legacy_id}).encode("utf-8")
                p2_bytes = json.dumps({**idx, "active_project_id": proj2_id}).encode("utf-8")
                self.assertEqual(len(p1_bytes), len(p2_bytes))
                pjson_path.write_bytes(p1_bytes)
                fixed_ns = pjson_path.stat().st_mtime_ns
                with srv._project_lock:
                    srv._apply_projects_index_from_disk_locked()
                self.assertEqual(srv.active_project_id, legacy_id)
                pjson_path.write_bytes(p2_bytes)
                os.utime(pjson_path, ns=(fixed_ns, fixed_ns))

                w_res = _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1A", "name": "In Two", "content": "<!DOCTYPE html><html><body>P2</body></html>"},
                    req_id=2,
                )
                self.assertFalse(w_res.get("isError", False))
                self.assertEqual(w_res["structuredContent"]["project_id"], proj2_id)
                self.assertTrue((p2_dir / "1A.html").is_file())
            finally:
                server.shutdown()

    def test_non_staged_background_completion_switch_fingerprint_and_lease_reconcile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "plain-workspace"
            ws.mkdir()
            (ws / "1A.html").write_text("<!DOCTYPE html><html><body>P1</body></html>", encoding="utf-8")
            (ws / "grid_manifest.json").write_text(json.dumps({"topic": "P1", "count": 2, "status": "ready"}), encoding="utf-8")
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=2)
            try:
                st_res = _call_tool(server, "stage_generation", {"topic": "P2", "count": 2, "gen": 1}, req_id=1)["structuredContent"]
                p2_id = st_res["project_id"]
                p2_dir = pathlib.Path(st_res["project_dir"])
                self.assertEqual(pathlib.Path(st_res["watch_dir"]).resolve(), p2_dir.resolve())
                p1_id = next(p["id"] for p in _call_tool(server, "get_grid_state", {}, req_id=2)["structuredContent"]["projects"] if p["id"] != p2_id)

                # Switch away to P1 before direct writes land in P2.
                _call_tool(server, "app_switch_project", {"project_id": p1_id}, req_id=3)
                for ck in ("1A", "1B"):
                    (p2_dir / f"{ck}.html").write_text(f"<!DOCTYPE html><html><body>{ck}</body></html>", encoding="utf-8")
                deadline = time.monotonic() + 2.5
                done = False
                while time.monotonic() < deadline:
                    st2 = _call_tool(server, "get_grid_state", {"project_id": p2_id}, req_id=4)["structuredContent"]
                    if st2["worker_run"]["phase"] == "done" and st2["status"] == "ready":
                        done = True
                        break
                    time.sleep(0.04)
                self.assertTrue(done, "Non-staged inactive project stayed running after direct target writes")

                # Switching right after a file write (refresh_disk_fingerprint) must not swallow completion.
                _call_tool(server, "stage_generation", {"project_id": p2_id, "targets": ["1A"], "gen": 1}, req_id=5)
                (p2_dir / "1A.html").write_text("<!DOCTYPE html><html><body>1A updated longer</body></html>", encoding="utf-8")
                server.ensure_server().refresh_disk_fingerprint()
                deadline2 = time.monotonic() + 2.5
                done2 = False
                while time.monotonic() < deadline2:
                    st2 = _call_tool(server, "get_grid_state", {"project_id": p2_id}, req_id=6)["structuredContent"]
                    if st2["worker_run"]["phase"] == "done" and st2["status"] == "ready":
                        done2 = True
                        break
                    time.sleep(0.04)
                self.assertTrue(done2, "refresh_disk_fingerprint swallowed newly completed target file")

                # Expired worker lease reconciles stale manifest status='running'.
                srv = server.ensure_server()
                _call_tool(server, "stage_generation", {"project_id": p2_id, "targets": ["1B"], "gen": 1}, req_id=7)
                with srv._worker_lock:
                    srv._worker_runs_by_project[p2_id]["lease_deadline_ms"] = 1
                srv.current_worker_status(project_id=p2_id)
                self.assertEqual(grid_server._read_manifest(p2_dir)["status"], "ready")

                # Empty project lease expiry reconciles status='running' back to 'idle'.
                p3 = _call_tool(server, "app_switch_project", {"action": "new", "topic": "Empty Lease"}, req_id=8)["structuredContent"]["project_id"]
                p3_dir = ws / "projects" / p3
                _call_tool(server, "stage_generation", {"project_id": p3, "count": 2, "gen": 1}, req_id=9)
                with srv._worker_lock:
                    srv._worker_runs_by_project[p3]["lease_deadline_ms"] = 1
                srv.current_worker_status(project_id=p3)
                self.assertEqual(grid_server._read_manifest(p3_dir)["status"], "idle")
            finally:
                server.shutdown()

    def test_done_summary_never_stays_running_and_broadcast_follows_manifest_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            ws.mkdir()
            (ws / "1A.html").write_text("<!DOCTYPE html><html><body>Done</body></html>", encoding="utf-8")
            (ws / "grid_manifest.json").write_text(json.dumps({"topic": "T", "count": 1, "status": "running"}), encoding="utf-8")
            summary = grid_server._summarize_project_dir(ws, {"id": "default", "topic": "T"}, worker_run={"phase": "done"}, active=True, default_count=1)
            self.assertEqual(summary["status"], "ready")

            empty_dir = pathlib.Path(tmp) / "empty"
            empty_dir.mkdir()
            (empty_dir / "grid_manifest.json").write_text(json.dumps({"topic": "E", "count": 2, "status": "running"}), encoding="utf-8")
            summary_empty = grid_server._summarize_project_dir(empty_dir, {"id": "default", "topic": "E"}, worker_run={"phase": "done"}, active=True, default_count=2)
            self.assertEqual(summary_empty["status"], "idle")

            ws2 = pathlib.Path(tmp) / "ws2"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws2, host="127.0.0.1", port=0, default_count=1)
            try:
                srv = server.ensure_server()
                _call_tool(server, "stage_generation", {"topic": "One", "count": 1, "gen": 1}, req_id=1)
                observed_manifest_statuses: list[str] = []
                orig_bw = srv._broadcast_workers

                def capture_bw(snap: dict[str, Any]) -> None:
                    observed_manifest_statuses.append(str(grid_server._read_manifest(ws2).get("status") or ""))
                    orig_bw(snap)

                srv._broadcast_workers = capture_bw  # type: ignore[method-assign]
                _call_tool(server, "write_design_cell", {"cell_key": "1A", "content": "<!DOCTYPE html><html><body>Ok</body></html>"}, req_id=2)
                self.assertEqual(observed_manifest_statuses, ["ready"])
            finally:
                server.shutdown()

    def test_telemetry_emitter_guard_project_id_newline_and_worker_event_validation(self) -> None:
        self.assertFalse(grid_server.is_valid_project_id("valid-id\n"))
        self.assertIsNone(grid_server.PROJECT_ID_RE.match("valid-id\n"))
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "repo"
            flat_sub = root / "projects" / "my-demo"
            flat_sub.mkdir(parents=True)
            (root / ".grid_server.json").write_text(json.dumps({"port": 9999}), encoding="utf-8")
            em_flat = run_grid._WorkerTelemetryEmitter(out_dir=flat_sub, run_id="r1", backend_label="Test", targets=["1A"])
            try:
                self.assertEqual(em_flat._discover_endpoint(), "")
                self.assertNotIn("project_id", em_flat._build_payload_locked(1000))
                (root / "projects.json").write_text(json.dumps({"projects": []}), encoding="utf-8")
                self.assertIn("9999/api/worker_event", em_flat._discover_endpoint())
                self.assertEqual(em_flat._build_payload_locked(1000).get("project_id"), "my-demo")
            finally:
                em_flat.close()

            ws = pathlib.Path(tmp) / "ws"
            srv = grid_server.StudioSheetServer(watch_dir=ws, host="127.0.0.1", port=0, default_count=2)
            port = srv.start()
            base = f"http://127.0.0.1:{port}"
            try:
                c_nl, b_nl = _http_json(f"{base}/api/worker_event", method="POST", body={"project_id": "default\n", "phase": "working"})
                self.assertEqual(c_nl, 400)
                self.assertEqual(b_nl, {"ok": False, "error": "Invalid project_id"})
                c_unk, b_unk = _http_json(f"{base}/api/worker_event", method="POST", body={"project_id": "p-00000000-ghost-0000", "phase": "working"})
                self.assertEqual(c_unk, 404)
                self.assertEqual(b_unk, {"ok": False, "error": "Unknown project"})
                with srv._worker_lock:
                    self.assertNotIn("default\n", srv._worker_runs_by_project)
                    self.assertNotIn("p-00000000-ghost-0000", srv._worker_runs_by_project)
            finally:
                srv.stop()

    def test_concurrent_switch_and_http_count_validation_and_svg_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=2)
            try:
                _call_tool(server, "stage_generation", {"topic": "Alpha", "count": 2, "gen": 1}, req_id=1)
                _call_tool(server, "write_design_cell", {"cell_key": "1A", "content": "<!DOCTYPE html><html><body>Alpha</body></html>"}, req_id=2)
                p2 = _call_tool(server, "stage_generation", {"topic": "Beta", "count": 2, "gen": 1, "artifact_type": "svg"}, req_id=3)["structuredContent"]["project_id"]
                _call_tool(server, "write_design_cell", {"cell_key": "1A", "content": '<svg xmlns="http://www.w3.org/2000/svg"><circle r="5"/></svg>'}, req_id=4)
                projects = _call_tool(server, "get_grid_state", {}, req_id=5)["structuredContent"]["projects"]
                p1 = next(p["id"] for p in projects if p["id"] != p2)

                def flip(idx: int) -> tuple[str, str]:
                    target = p1 if idx % 2 == 0 else p2
                    sc = _call_tool(server, "app_switch_project", {"project_id": target}, req_id=10 + idx)["structuredContent"]
                    return sc["project_id"], sc["state"]["project_id"]

                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    pairs = list(pool.map(flip, range(12)))
                for top_pid, state_pid in pairs:
                    self.assertEqual(top_pid, state_pid)

                base = server.ensure_server().public_base_url
                for endpoint in ("/api/projects", "/api/projects/switch"):
                    for bad_cnt in ("abc", True, 2.5):
                        body: dict[str, Any] = {"action": "new", "count": bad_cnt}
                        code, resp = _http_json(f"{base}{endpoint}", method="POST", body=body)
                        self.assertEqual(code, 400)
                        self.assertEqual(resp, {"ok": False, "error": "Invalid count"})

                # Empty SVG draft dedup must not reset artifact_type to html when omitted.
                code, created = _http_json(f"{base}/api/projects", method="POST", body={"topic": "SVG Draft", "artifact_type": "svg"})
                self.assertEqual(code, 200)
                draft_id = created["project_id"]
                self.assertEqual(created["state"]["worker_run"]["ready_count"], 0)
                self.assertEqual(created["state"]["worker_run"]["orchestrator"]["message"], "Empty · ready to start")
                code2, deduped = _http_json(f"{base}/api/projects/switch", method="POST", body={"action": "new"})
                self.assertEqual(code2, 200)
                self.assertEqual(deduped["project_id"], draft_id)
                self.assertEqual(deduped["state"]["artifact_type"], "svg")
            finally:
                server.shutdown()

    def test_write_design_cell_and_stage_generation_inplace_svg_and_titles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=4)
            try:
                # Infer SVG when manifest lacks artifact_type (both <svg and <?xml ... <svg).
                w_xml = _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1A", "content": '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><circle r="8"/></svg>'},
                    req_id=1,
                )["structuredContent"]
                self.assertTrue(w_xml["path"].endswith("1A.svg"))

                # Direct SVG write preserves <title>...</title> in card name.
                (ws / "1B.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><title>Compass Mark</title><rect width="10" height="10"/></svg>', encoding="utf-8")
                st = grid_server.scan_workspace_state(ws, default_count=4)
                cell_1b = next(c for c in st["generations"][0]["cells"] if c["key"] == "1B")
                self.assertEqual(cell_1b["name"], "Compass Mark")

                # Write remaining slots omitting artifact_type -> inherits svg from manifest.
                _call_tool(server, "stage_generation", {"topic": "Nordic Marks", "count": 4, "gen": 1, "artifact_type": "svg", "new_project": False}, req_id=2)
                for ck in ("1A", "1B", "1C", "1D"):
                    wr = _call_tool(server, "write_design_cell", {"cell_key": ck, "content": '<svg xmlns="http://www.w3.org/2000/svg"><rect width="4" height="4"/></svg>'}, req_id=3)["structuredContent"]
                    self.assertTrue(wr["path"].endswith(f"{ck}.svg"))

                # Branch to Gen 2 keeping 1A, 1B.
                _call_tool(server, "stage_keep_and_regenerate", {"keep_keys": ["1A", "1B"]}, req_id=4)
                for ck in ("2C", "2D"):
                    _call_tool(server, "write_design_cell", {"cell_key": ck, "content": '<svg xmlns="http://www.w3.org/2000/svg"><circle r="6"/></svg>'}, req_id=5)

                # In-place target revision omitting gen, artifact_type, and supplying a revision note topic.
                rev = _call_tool(server, "stage_generation", {"targets": ["2C"], "topic": "Make 2C thicker"}, req_id=6)["structuredContent"]
                self.assertEqual(rev["gen"], 2)
                self.assertEqual(rev["artifact_type"], "svg")
                self.assertEqual(rev["topic"], "Nordic Marks")
                self.assertTrue((ws / "2C.svg").is_file())
                manifest = grid_server._read_manifest(ws)
                self.assertEqual(manifest["topic"], "Nordic Marks")
                self.assertEqual(manifest["generations"]["1"]["slots"], ["1A", "1B", "1C", "1D"])
                self.assertEqual(manifest["generations"]["2"]["slots"], ["1A", "1B", "2C", "2D"])
                self.assertEqual(manifest["generations"]["2"]["kept_keys"], ["1A", "1B"])

                # In-place gen=1 redo omitting topic preserves existing topic.
                redo = _call_tool(server, "stage_generation", {"gen": 1, "count": 4, "new_project": False}, req_id=7)["structuredContent"]
                self.assertEqual(redo["topic"], "Nordic Marks")
                self.assertEqual(redo["artifact_type"], "svg")

                # Explicit artifact_type removes opposite-extension sibling ONLY for targeted keys even without manifest artifact_type.
                m_legacy = grid_server._read_manifest(ws)
                m_legacy.pop("artifact_type", None)
                (ws / "grid_manifest.json").write_text(json.dumps(m_legacy), encoding="utf-8")
                _call_tool(server, "stage_generation", {"targets": ["1A"], "artifact_type": "html"}, req_id=8)
                self.assertFalse((ws / "1A.svg").exists())
                self.assertTrue((ws / "1B.svg").is_file())
            finally:
                server.shutdown()

    def test_tool_descriptions_text_summary_and_cli_isolation_and_svg_inheritance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=2)
            try:
                open_res = _call_tool(server, "open_design_grid", {}, req_id=1)
                self.assertIn("project_dir:", open_res["content"][0]["text"])
                self.assertEqual(open_res["structuredContent"]["worker_run"]["ready_count"], 0)
                self.assertEqual(open_res["structuredContent"]["worker_run"]["orchestrator"]["message"], "Empty · ready to start")

                state_res = _call_tool(server, "get_grid_state", {}, req_id=2)
                state_txt = state_res["content"][0]["text"]
                self.assertIn("Projects:", state_txt)
                self.assertIn("default [active]", state_txt)

                tools_resp = server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})
                assert tools_resp is not None
                descs = {t["name"]: t["description"] for t in tools_resp["result"]["tools"]}
                self.assertIn("projects", descs["get_grid_state"])
                self.assertIn(".svg", descs["stage_generation"])
                self.assertIn("new project", descs["stage_generation"])
                for token in ("project_id", "watch_dir", "target_paths"):
                    self.assertIn(token, descs["stage_keep_and_regenerate"])
                self.assertIn("sibling projects untouched", descs["reset_grid"])
            finally:
                server.shutdown()

            cli_ws = pathlib.Path(tmp) / "cli-ws"
            cli_ws.mkdir()
            (cli_ws / "1A.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><circle r="4"/></svg>', encoding="utf-8")
            (cli_ws / "grid_manifest.json").write_text(json.dumps({"topic": "Old Marks", "count": 2, "artifact_type": "svg", "status": "ready"}), encoding="utf-8")

            keep_calls: list[dict[str, Any]] = []
            gen_calls: list[dict[str, Any]] = []
            orig_keep = run_grid.regenerate_around_keepers
            orig_gen = run_grid.run_design_grid
            try:
                def fake_keep(**kwargs: Any) -> dict[str, Any]:
                    keep_calls.append(kwargs)
                    return {"ok": True}

                def fake_gen(**kwargs: Any) -> dict[str, Any]:
                    gen_calls.append(kwargs)
                    return {"ok": True}

                run_grid.regenerate_around_keepers = fake_keep  # type: ignore[assignment]
                run_grid.run_design_grid = fake_gen  # type: ignore[assignment]

                rc_keep = run_grid.main(["--dir", str(cli_ws), "--keep", "1A", "--count", "2"])
                self.assertEqual(rc_keep, 0)
                self.assertEqual(keep_calls[0]["artifact_type"], "svg")

                rc_fresh = run_grid.main(["Fresh Sites", "--dir", str(cli_ws), "--count", "2"])
                self.assertEqual(rc_fresh, 0)
                self.assertNotEqual(gen_calls[0]["out_dir"], cli_ws.resolve())
                self.assertTrue((cli_ws / "projects.json").is_file())
                self.assertEqual(gen_calls[0]["artifact_type"], "html")
            finally:
                run_grid.regenerate_around_keepers = orig_keep  # type: ignore[assignment]
                run_grid.run_design_grid = orig_gen  # type: ignore[assignment]


class Round2BackendFixesTests(unittest.TestCase):
    def test_worker_snapshot_project_id_and_mark_manifest_ready_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=2)
            broadcasts: list[dict[str, Any]] = []
            srv._broadcast_workers = broadcasts.append  # type: ignore[method-assign]

            idle_snap = srv.current_worker_status(broadcast=False)
            self.assertEqual(idle_snap["project_id"], "default")

            snap1 = srv.stage_reply_workers(
                targets=["1A"],
                mode="generate",
                phase="working",
                project_id="default",
                broadcast=False,
            )
            assert snap1 is not None
            self.assertEqual(broadcasts, [])
            self.assertEqual(snap1["project_id"], "default")
            run1_id = snap1["run_id"]

            (ws / "grid_manifest.json").write_text(
                json.dumps({"topic": "Guard Test", "count": 2, "status": "running", "artifact_type": "html"}),
                encoding="utf-8",
            )
            # Active working phase prevents marking manifest ready.
            srv._mark_manifest_ready(ws, project_id="default", expected_run_id=run1_id)
            self.assertEqual(grid_server._read_manifest(ws)["status"], "running")

            done_snap = srv.mark_worker_cell_done("1A", step="Ready", project_id="default", broadcast=False)
            self.assertEqual(done_snap["phase"], "done")
            self.assertEqual(done_snap["project_id"], "default")

            # Mismatched stale run_id must not mark manifest ready.
            srv._mark_manifest_ready(ws, project_id="default", expected_run_id="stale-run-id")
            self.assertEqual(grid_server._read_manifest(ws)["status"], "running")

            # Matching completed run_id updates manifest to ready.
            srv._mark_manifest_ready(ws, project_id="default", expected_run_id=run1_id)
            self.assertEqual(grid_server._read_manifest(ws)["status"], "ready")

            # Rapid re-stage generates a distinct monotonic run_id even in the same millisecond.
            snap2 = srv.stage_reply_workers(
                targets=["1A"],
                mode="generate",
                phase="working",
                project_id="default",
                broadcast=False,
            )
            assert snap2 is not None
            self.assertNotEqual(snap2["run_id"], run1_id)
            self.assertEqual(snap2["project_id"], "default")

            # Same-id working restart after done/error still produces a unique run_id.
            srv.apply_worker_event({"run_id": "dup", "phase": "done"}, project_id="default", broadcast=False)
            restarted = srv.apply_worker_event({"run_id": "dup", "phase": "working"}, project_id="default", broadcast=False)
            self.assertNotEqual(restarted["run_id"], "dup")

    def test_reconcile_expired_manifest_after_restage_and_lock_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=2)
            orig_lock = grid_server.manifest_file_lock
            lock_depth = 0
            stage_observations: list[tuple[int, bool]] = []
            broadcast_depths: list[int] = []
            try:
                srv = server.ensure_server()
                orig_stage = srv.stage_reply_workers
                orig_bw = srv._broadcast_workers
                orig_bs = srv._broadcast_state

                import contextlib

                @contextlib.contextmanager
                def tracked_lock(watch_dir: pathlib.Path):
                    nonlocal lock_depth
                    with orig_lock(watch_dir):
                        lock_depth += 1
                        try:
                            yield
                        finally:
                            lock_depth -= 1

                def tracked_stage(*args: Any, **kwargs: Any):
                    stage_observations.append((lock_depth, bool(kwargs.get("broadcast", True))))
                    return orig_stage(*args, **kwargs)

                def tracked_bw(snap: dict[str, Any]) -> None:
                    broadcast_depths.append(lock_depth)
                    orig_bw(snap)

                def tracked_bs() -> None:
                    broadcast_depths.append(lock_depth)
                    orig_bs()

                grid_server.manifest_file_lock = tracked_lock  # type: ignore[assignment]
                srv.stage_reply_workers = tracked_stage  # type: ignore[method-assign]
                srv._broadcast_workers = tracked_bw  # type: ignore[method-assign]
                srv._broadcast_state = tracked_bs  # type: ignore[method-assign]

                with srv._worker_lock:
                    srv._pending_manifest_reconcile.add("default")
                _call_tool(server, "stage_generation", {"topic": "Fresh Grid", "count": 2}, req_id=1)
                with srv._worker_lock:
                    self.assertNotIn("default", srv._pending_manifest_reconcile)
                srv._reconcile_expired_manifest("default")
                self.assertEqual(grid_server._read_manifest(ws)["status"], "running")

                _call_tool(server, "write_design_cell", {"cell_key": "1A", "content": "<html><body>1A</body></html>"}, req_id=2)
                with srv._worker_lock:
                    srv._pending_manifest_reconcile.add("default")
                _call_tool(server, "stage_keep_and_regenerate", {"keep_keys": ["1A"], "instruction": "More"}, req_id=3)
                with srv._worker_lock:
                    self.assertNotIn("default", srv._pending_manifest_reconcile)
                srv._reconcile_expired_manifest("default")
                self.assertEqual(grid_server._read_manifest(ws)["status"], "running")

                with srv._worker_lock:
                    srv._pending_manifest_reconcile.add("default")
                _call_tool(server, "app_submit_reply", {"message": "Keep going", "tags": ["1A"]}, req_id=4)
                with srv._worker_lock:
                    self.assertNotIn("default", srv._pending_manifest_reconcile)
                srv._reconcile_expired_manifest("default")
                self.assertEqual(grid_server._read_manifest(ws)["status"], "running")

                self.assertEqual(len(stage_observations), 3)
                for depth, bcast in stage_observations:
                    self.assertGreater(depth, 0)
                    self.assertFalse(bcast)
                self.assertTrue(broadcast_depths)
                self.assertTrue(all(d == 0 for d in broadcast_depths))

                # Orphan draft pruning discards pruned project ID from _pending_manifest_reconcile.
                with srv._project_lock:
                    with grid_server.projects_file_lock(ws):
                        draft_id, _draft_dir, legacy_id, _created = srv.create_new_project_locked(topic="Blank Draft")
                        assert legacy_id
                        with srv._worker_lock:
                            srv._pending_manifest_reconcile.add(draft_id)
                        data = grid_server._read_projects_index(ws)
                        assert data is not None
                        pruned = srv._prune_orphan_empty_drafts_locked(data, keep_ids={legacy_id})
                        self.assertTrue(pruned)
                        with srv._worker_lock:
                            self.assertNotIn(draft_id, srv._pending_manifest_reconcile)
            finally:
                grid_server.manifest_file_lock = orig_lock  # type: ignore[assignment]
                server.shutdown()

    def test_staged_ingest_and_recovery_follow_default_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            stage_root = pathlib.Path(tmp) / "stage"
            ws.mkdir()
            (ws / "1A.html").write_text("<html><body>seed</body></html>", encoding="utf-8")
            (ws / "grid_manifest.json").write_text(
                json.dumps({"topic": "Legacy Site", "count": 2, "status": "running", "artifact_type": "html"}),
                encoding="utf-8",
            )
            prev_env = os.environ.get("FLASH_GRID_STAGE_DIR")
            os.environ["FLASH_GRID_STAGE_DIR"] = str(stage_root)
            try:
                srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=2)
                sdir = srv.get_project_staging_dir("default", create=True)
                staged_1b = sdir / "1B.html"
                staged_1b.write_text("<html><body>card 1B</body></html>", encoding="utf-8")

                promoted: list[str] = []
                orig_read_bytes = pathlib.Path.read_bytes

                def promote_mid_ingest(path_obj: pathlib.Path) -> bytes:
                    data = orig_read_bytes(path_obj)
                    if path_obj == staged_1b and not promoted:
                        with srv._project_lock:
                            with grid_server.projects_file_lock(ws):
                                _new_id, _new_dir, legacy_id, _created = srv.create_new_project_locked(topic="Second Site")
                                assert legacy_id
                                promoted.append(legacy_id)
                    return data

                pathlib.Path.read_bytes = promote_mid_ingest  # type: ignore[method-assign]
                try:
                    ingested = srv._ingest_staged_files()
                finally:
                    pathlib.Path.read_bytes = orig_read_bytes  # type: ignore[method-assign]

                self.assertEqual(len(promoted), 1)
                legacy_id = promoted[0]
                self.assertEqual(ingested, [(legacy_id, "1B")])
                self.assertTrue((ws / "projects" / legacy_id / "1B.html").is_file())
                self.assertFalse((ws / "1B.html").exists())
                # Second poll skips already-ingested file keyed under promoted legacy_id.
                self.assertEqual(srv._ingest_staged_files(), [])

                # Startup crash recovery resumes .migration_in_progress.json and targets legacy dir.
                ws2 = pathlib.Path(tmp) / "ws2"
                ws2.mkdir()
                (ws2 / "1A.html").write_text("<html><body>seed2</body></html>", encoding="utf-8")
                (ws2 / "grid_manifest.json").write_text(json.dumps({"topic": "Crash Site", "count": 2}), encoding="utf-8")
                srv2 = grid_server.StudioSheetServer(ws2, host="127.0.0.1", port=0, default_count=2)
                sdir2 = srv2.get_project_staging_dir("default", create=True)
                (sdir2 / "1B.html").write_text("<html><body>recovered 1B</body></html>", encoding="utf-8")
                (ws2 / ".migration_in_progress.json").write_text(json.dumps({"legacy_id": "crash-site-abc1"}), encoding="utf-8")
                srv2._recover_staged_files_on_start()
                self.assertTrue((ws2 / "projects" / "crash-site-abc1" / "1B.html").is_file())
                self.assertFalse((ws2 / "1B.html").exists())
                self.assertFalse((ws2 / ".migration_in_progress.json").exists())
            finally:
                if prev_env is None:
                    os.environ.pop("FLASH_GRID_STAGE_DIR", None)
                else:
                    os.environ["FLASH_GRID_STAGE_DIR"] = prev_env

    def test_http_projects_create_and_switch_alias_state_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            ws.mkdir()
            (ws / "1A.html").write_text("<html><body>one</body></html>", encoding="utf-8")
            (ws / "grid_manifest.json").write_text(json.dumps({"topic": "First", "count": 2, "status": "ready"}), encoding="utf-8")
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=2)
            port = srv.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # Promote while capturing response state atomically under lock.
                code_c, body_c = _http_json(f"{base}/api/projects", method="POST", body={"topic": "Second"})
                self.assertEqual(code_c, 200)
                self.assertEqual(body_c["project_id"], body_c["state"]["project_id"])
                second_id = body_c["project_id"]
                idx = grid_server._read_projects_index(ws)
                assert idx is not None
                legacy_id = idx["legacy_default_id"]

                # Simulate orphan pruning immediately after switch releases locks.
                orig_broadcast_state = srv._broadcast_state

                def prune_on_broadcast() -> None:
                    with srv._project_lock:
                        with grid_server.projects_file_lock(ws):
                            cur_idx = grid_server._read_projects_index(ws)
                            if cur_idx is not None and srv.active_project_id == second_id:
                                srv._prune_orphan_empty_drafts_locked(cur_idx, keep_ids={legacy_id})
                                cur_idx["active_project_id"] = legacy_id
                                grid_server._atomic_write_json(ws / "projects.json", cur_idx)
                    orig_broadcast_state()

                srv._broadcast_state = prune_on_broadcast  # type: ignore[method-assign]
                code_sw_default, body_sw_default = _http_json(
                    f"{base}/api/projects/switch",
                    method="POST",
                    body={"project_id": "default"},
                )
                self.assertEqual(code_sw_default, 200)
                self.assertEqual(body_sw_default["project_id"], legacy_id)
                self.assertEqual(body_sw_default["state"]["project_id"], legacy_id)

                code_sw_draft, body_sw_draft = _http_json(
                    f"{base}/api/projects/switch",
                    method="POST",
                    body={"project_id": second_id},
                )
                self.assertEqual(code_sw_draft, 200)
                self.assertEqual(body_sw_draft["project_id"], second_id)
                self.assertEqual(body_sw_draft["state"]["project_id"], second_id)
            finally:
                srv.stop()

    def test_legacy_svg_inference_comment_prefix_and_reset_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            ws.mkdir()
            svg_markup = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>'
            (ws / "1A.svg").write_text(svg_markup, encoding="utf-8")
            (ws / "1B.svg").write_text(svg_markup, encoding="utf-8")
            # Legacy manifest omits artifact_type entirely.
            (ws / "grid_manifest.json").write_text(json.dumps({"topic": "Legacy Marks", "count": 2, "status": "ready"}), encoding="utf-8")

            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=2)
            try:
                rev = _call_tool(server, "stage_generation", {"targets": ["1B"]}, req_id=1)["structuredContent"]
                self.assertEqual(rev["artifact_type"], "svg")
                self.assertTrue(rev["target_paths"]["1B"].endswith("1B.svg"))
                self.assertTrue((ws / "1B.svg").is_file())

                # Promote so projects.json tracks artifact_type for SVG project.
                second = _call_tool(server, "stage_generation", {"topic": "New Html", "count": 2}, req_id=2)["structuredContent"]
                self.assertEqual(second["artifact_type"], "html")
                idx = grid_server._read_projects_index(ws)
                assert idx is not None
                svg_pid = idx["legacy_default_id"]

                # Resetting the SVG project clears stale artifact_type='svg' in projects summary.
                reset_state = _call_tool(server, "reset_grid", {"project_id": svg_pid}, req_id=3)["structuredContent"]
                summary = next(p for p in reset_state["projects"] if p["id"] == svg_pid)
                self.assertEqual(summary["artifact_type"], "html")
                idx_after = grid_server._read_projects_index(ws)
                assert idx_after is not None
                entry_after = next(p for p in idx_after["projects"] if p["id"] == svg_pid)
                self.assertEqual(entry_after["artifact_type"], "html")

                # Leading HTML/XML comments still infer SVG when manifest artifact_type is absent.
                commented_svg = "<!-- banner comment -->\n<!-- second note --><svg xmlns=\"http://www.w3.org/2000/svg\"><rect width=\"6\" height=\"6\"/></svg>"
                written = _call_tool(
                    server,
                    "write_design_cell",
                    {"project_id": svg_pid, "cell_key": "1A", "content": commented_svg},
                    req_id=4,
                )["structuredContent"]
                self.assertTrue(written["path"].endswith("1A.svg"))
            finally:
                server.shutdown()

            # run_grid --keep and --gen > 1 infer svg on legacy manifest lacking artifact_type.
            cli_ws = pathlib.Path(tmp) / "cli-legacy-svg"
            cli_ws.mkdir()
            (cli_ws / "1A.svg").write_text(svg_markup, encoding="utf-8")
            (cli_ws / "grid_manifest.json").write_text(json.dumps({"topic": "Legacy Marks", "count": 2, "status": "ready"}), encoding="utf-8")
            keep_calls: list[dict[str, Any]] = []
            gen_calls: list[dict[str, Any]] = []
            orig_keep = run_grid.regenerate_around_keepers
            orig_gen = run_grid.run_design_grid
            try:
                run_grid.regenerate_around_keepers = lambda **kw: (keep_calls.append(kw) or {"ok": True})  # type: ignore[assignment]
                run_grid.run_design_grid = lambda **kw: (gen_calls.append(kw) or {"ok": True})  # type: ignore[assignment]
                self.assertEqual(run_grid.main(["--dir", str(cli_ws), "--keep", "1A", "--count", "2"]), 0)
                self.assertEqual(keep_calls[0]["artifact_type"], "svg")
                self.assertEqual(run_grid.main(["Legacy Marks", "--dir", str(cli_ws), "--gen", "2", "--count", "2"]), 0)
                self.assertEqual(gen_calls[0]["artifact_type"], "svg")
            finally:
                run_grid.regenerate_around_keepers = orig_keep  # type: ignore[assignment]
                run_grid.run_design_grid = orig_gen  # type: ignore[assignment]


class Round3BackendFixesTests(unittest.TestCase):
    def test_file_lock_is_reentrant_on_same_thread(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = pathlib.Path(tmp) / ".test.lock"
            resolved_key = str(lock_path.resolve())
            entered = threading.Event()
            release_outer = threading.Event()
            other_acquired = threading.Event()

            def holder() -> None:
                with grid_server._file_lock(lock_path):
                    with grid_server._file_lock(lock_path):
                        depths = getattr(grid_server._FILE_LOCK_DEPTHS, "depths", {})
                        self.assertEqual(depths.get(resolved_key), 2)
                        entered.set()
                        release_outer.wait(timeout=2.0)
                    depths_mid = getattr(grid_server._FILE_LOCK_DEPTHS, "depths", {})
                    self.assertEqual(depths_mid.get(resolved_key), 1)
                depths_end = getattr(grid_server._FILE_LOCK_DEPTHS, "depths", {})
                self.assertNotIn(resolved_key, depths_end)

            def waiter() -> None:
                entered.wait(timeout=2.0)
                with grid_server._file_lock(lock_path):
                    other_acquired.set()

            t1 = threading.Thread(target=holder)
            t2 = threading.Thread(target=waiter)
            t1.start()
            t2.start()
            self.assertTrue(entered.wait(timeout=2.0))
            time.sleep(0.03)
            self.assertFalse(other_acquired.is_set())
            release_outer.set()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)
            self.assertTrue(other_acquired.is_set())

    def test_reconcile_and_mark_manifest_ready_follow_default_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws-reconcile"
            ws.mkdir()
            (ws / "1A.html").write_text("<html><body>seed</body></html>", encoding="utf-8")
            (ws / "grid_manifest.json").write_text(
                json.dumps({"topic": "Legacy", "count": 2, "status": "running", "artifact_type": "html"}),
                encoding="utf-8",
            )
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=2)

            # Active migration marker retains pending reconcile entry for a later tick.
            marker = ws / ".migration_in_progress.json"
            marker.write_text(json.dumps({"legacy_id": "p-00000001-legacy-abcd"}), encoding="utf-8")
            with srv._worker_lock:
                srv._pending_manifest_reconcile.add("default")
            srv._reconcile_expired_manifest("default")
            with srv._worker_lock:
                self.assertIn("default", srv._pending_manifest_reconcile)
            marker.unlink()

            promoted: list[str] = []
            orig_lock = grid_server.manifest_file_lock

            @contextlib.contextmanager
            def promote_on_root_lock(target: pathlib.Path):
                with orig_lock(target):
                    if target.resolve() == ws.resolve() and not promoted:
                        with srv._project_lock:
                            with grid_server.projects_file_lock(ws):
                                _new_id, _new_dir, legacy_id, _created = srv.create_new_project_locked(topic="Second")
                                assert legacy_id
                                promoted.append(legacy_id)
                    yield

            grid_server.manifest_file_lock = promote_on_root_lock  # type: ignore[assignment]
            try:
                srv._reconcile_expired_manifest("default")
            finally:
                grid_server.manifest_file_lock = orig_lock  # type: ignore[assignment]

            self.assertEqual(len(promoted), 1)
            legacy_id = promoted[0]
            self.assertEqual(grid_server._read_manifest(ws / "projects" / legacy_id)["status"], "ready")
            self.assertFalse((ws / "grid_manifest.json").exists())
            with srv._worker_lock:
                self.assertNotIn("default", srv._pending_manifest_reconcile)
                self.assertNotIn(legacy_id, srv._pending_manifest_reconcile)

            # _mark_manifest_ready also retries across lazy default promotion without writing vacated root.
            ws2 = pathlib.Path(tmp) / "ws-ready"
            ws2.mkdir()
            (ws2 / "1A.html").write_text("<html><body>seed</body></html>", encoding="utf-8")
            (ws2 / "grid_manifest.json").write_text(
                json.dumps({"topic": "Legacy Ready", "count": 2, "status": "running", "artifact_type": "html"}),
                encoding="utf-8",
            )
            srv2 = grid_server.StudioSheetServer(ws2, host="127.0.0.1", port=0, default_count=2)
            snap = srv2.stage_reply_workers(targets=["1A"], mode="generate", phase="working", project_id="default", broadcast=False)
            assert snap is not None
            run_id = snap["run_id"]
            srv2.mark_worker_cell_done("1A", step="Ready", project_id="default", broadcast=False, expected_run_id=run_id)
            promoted2: list[str] = []

            @contextlib.contextmanager
            def promote_on_root_lock_ready(target: pathlib.Path):
                with orig_lock(target):
                    if target.resolve() == ws2.resolve() and not promoted2:
                        with srv2._project_lock:
                            with grid_server.projects_file_lock(ws2):
                                _new_id, _new_dir, legacy_id2, _created = srv2.create_new_project_locked(topic="Second")
                                assert legacy_id2
                                promoted2.append(legacy_id2)
                    yield

            grid_server.manifest_file_lock = promote_on_root_lock_ready  # type: ignore[assignment]
            try:
                srv2._mark_manifest_ready(ws2, project_id="default", expected_run_id=run_id)
            finally:
                grid_server.manifest_file_lock = orig_lock  # type: ignore[assignment]

            self.assertEqual(len(promoted2), 1)
            self.assertEqual(grid_server._read_manifest(ws2 / "projects" / promoted2[0])["status"], "ready")
            self.assertFalse((ws2 / "grid_manifest.json").exists())

    def test_current_state_captures_state_version_and_skips_stale_broadcast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            ws.mkdir()
            (ws / "1A.html").write_text("<html><body>first</body></html>", encoding="utf-8")
            (ws / "grid_manifest.json").write_text(json.dumps({"topic": "First", "count": 2, "status": "ready"}), encoding="utf-8")
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=2)
            with srv._project_lock:
                with grid_server.projects_file_lock(ws):
                    second_id, _second_dir, legacy_id, _created = srv.create_new_project_locked(topic="Second")
                    assert legacy_id
                    srv.switch_project_locked(legacy_id)

            expected_ver = srv.notify_state_change()
            orig_scan = grid_server.scan_workspace_state
            bumped = False

            def bump_mid_scan(*args: Any, **kwargs: Any) -> dict[str, Any]:
                nonlocal bumped
                if not bumped:
                    bumped = True
                    with srv._project_lock:
                        with grid_server.projects_file_lock(ws):
                            srv.switch_project_locked(second_id)
                    srv.notify_state_change()
                    srv.notify_state_change()
                return orig_scan(*args, **kwargs)

            grid_server.scan_workspace_state = bump_mid_scan  # type: ignore[assignment]
            try:
                st = srv.current_state()
            finally:
                grid_server.scan_workspace_state = orig_scan  # type: ignore[assignment]

            self.assertEqual(st["project_id"], legacy_id)
            self.assertEqual(st["state_version"], expected_ver)
            self.assertGreater(srv.state_version, expected_ver)
            active_entries = [p["id"] for p in st["projects"] if p["active"]]
            self.assertEqual(active_entries, [legacy_id])

            client_q: queue.Queue[tuple[str, str]] = queue.Queue()
            with srv._sse_lock:
                srv._sse_clients.append(client_q)
            orig_current = srv.current_state
            srv.current_state = lambda project_id=None: {"project_id": legacy_id, "state_version": expected_ver}  # type: ignore[method-assign]
            try:
                srv._broadcast_state()
            finally:
                srv.current_state = orig_current  # type: ignore[method-assign]
            self.assertTrue(client_q.empty())

    def test_worker_completion_rejects_stale_expected_run_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            ws.mkdir()
            (ws / "grid_manifest.json").write_text(
                json.dumps({"topic": "Run Guard", "count": 2, "status": "running", "artifact_type": "html"}),
                encoding="utf-8",
            )
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=2)
            broadcasts: list[dict[str, Any]] = []
            srv._broadcast_workers = broadcasts.append  # type: ignore[method-assign]

            run1 = srv.stage_reply_workers(targets=["1A"], mode="generate", phase="working", project_id="default", broadcast=False)
            run2 = srv.stage_reply_workers(targets=["1A"], mode="generate", phase="working", project_id="default", broadcast=False)
            assert run1 is not None and run2 is not None
            run1_id = run1["run_id"]
            run2_id = run2["run_id"]
            self.assertNotEqual(run1_id, run2_id)

            mismatch = srv.mark_worker_cell_done("1A", step="Ready", project_id="default", broadcast=True, expected_run_id=run1_id)
            self.assertIs(mismatch.get("matched"), False)
            self.assertEqual(mismatch["run_id"], run2_id)
            self.assertEqual(mismatch["phase"], "working")
            self.assertEqual(broadcasts, [])

            snap_stale, updated_stale = srv._complete_worker_cells("default", ["1A"], expected_run_id=run1_id)
            self.assertIsNone(snap_stale)
            self.assertFalse(updated_stale)
            self.assertEqual(grid_server._read_manifest(ws)["status"], "running")

            snap_ok, updated_ok = srv._complete_worker_cells("default", ["1A"], expected_run_id=run2_id)
            assert snap_ok is not None
            self.assertTrue(updated_ok)
            self.assertEqual(snap_ok["phase"], "done")
            self.assertEqual(grid_server._read_manifest(ws)["status"], "ready")

    def test_legacy_svg_inference_and_error_message_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_ws = pathlib.Path(tmp) / "empty"
            empty_ws.mkdir()
            self.assertEqual(grid_server.scan_workspace_state(empty_ws, default_count=2)["artifact_type"], "html")

            ws = pathlib.Path(tmp) / "legacy-svg"
            ws.mkdir()
            svg_markup = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>'
            (ws / "1A.svg").write_text(svg_markup, encoding="utf-8")
            (ws / "1B.svg").write_text(svg_markup, encoding="utf-8")
            (ws / "grid_manifest.json").write_text(json.dumps({"topic": "Legacy Marks", "count": 2, "status": "ready"}), encoding="utf-8")

            scanned = grid_server.scan_workspace_state(ws, default_count=2)
            self.assertEqual(scanned["artifact_type"], "svg")

            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=2)
            try:
                staged = _call_tool(server, "stage_keep_and_regenerate", {"keep_keys": ["1A"], "instruction": "Refine"}, req_id=1)["structuredContent"]
                self.assertEqual(staged["kept_cells"][0]["kind"], "svg")
                self.assertTrue(all(p.endswith(".svg") for p in staged["target_paths"].values()))

                missing_mcp = _call_tool(server, "get_grid_state", {"project_id": "p-00000000-ghost-0000"}, req_id=2)
                self.assertTrue(missing_mcp.get("isError"))
                err_txt = missing_mcp["content"][0]["text"]
                self.assertEqual(err_txt, "Unknown project_id: p-00000000-ghost-0000")

                srv = server.ensure_server()
                base = f"http://127.0.0.1:{srv.port}"
                code_sw, body_sw = _http_json(f"{base}/api/projects/switch", method="POST", body={"project_id": "p-00000000-ghost-0000"})
                self.assertEqual(code_sw, 404)
                self.assertEqual(body_sw, {"ok": False, "error": "Unknown project_id: p-00000000-ghost-0000"})

                code_ttl, body_ttl = _http_json(f"{base}/api/worker_event", method="POST", body={"phase": "working", "lease_ttl_ms": "bad"})
                self.assertEqual(code_ttl, 400)
                self.assertEqual(body_ttl, {"ok": False, "error": "Invalid worker event payload"})
            finally:
                server.shutdown()

            seen_pref: list[str | None] = []
            orig_locate = grid_server._locate_cell_source

            class _StopEarly(RuntimeError):
                pass

            def capture_locate(project_dir: pathlib.Path, key: str, preferred_type: str | None = None):
                seen_pref.append(preferred_type)
                raise _StopEarly()

            grid_server._locate_cell_source = capture_locate  # type: ignore[assignment]
            try:
                with self.assertRaises(_StopEarly):
                    run_grid.regenerate_around_keepers(
                        out_dir=ws,
                        keep_keys=["1A"],
                        target_keys=["2B"],
                        instruction="Refine",
                        artifact_type=None,
                    )
            finally:
                grid_server._locate_cell_source = orig_locate  # type: ignore[assignment]
            self.assertEqual(seen_pref, ["svg"])


class RedteamRegressionTests(unittest.TestCase):
    """Focused regression tests for open_design_grid isolation, neutral slot labels, and keep-intent routing."""

    def test_open_design_grid_isolates_new_topic_on_populated_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "workspace"
            _seed_legacy_coffee_shop_workspace(ws)
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=16)
            try:
                open_sc = _call_tool(
                    server,
                    "open_design_grid",
                    {"topic": "Coffee shop logo", "count": 4},
                    req_id=1,
                )["structuredContent"]
                self.assertEqual(open_sc["topic"], "Coffee shop logo")
                self.assertEqual(open_sc["existing_ready_count"], 0)
                new_pid = open_sc["project_id"]
                self.assertNotEqual(new_pid, "default")

                # Re-opening the same project with empty topic or same topic keeps the same project.
                reopen_sc = _call_tool(
                    server,
                    "open_design_grid",
                    {"topic": "Coffee shop logo", "count": 4},
                    req_id=2,
                )["structuredContent"]
                self.assertEqual(reopen_sc["project_id"], new_pid)

                # Calling stage_generation right after reuses the newly opened empty project without ghost forks.
                stage_sc = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Coffee shop logo", "count": 4, "gen": 1, "artifact_type": "svg"},
                    req_id=3,
                )["structuredContent"]
                self.assertEqual(stage_sc["project_id"], new_pid)
                pjson = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                self.assertEqual(len(pjson["projects"]), 2)
            finally:
                server.shutdown()

    def test_pending_slots_use_neutral_labels_instead_of_web_archetypes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_svg = pathlib.Path(tmp) / "svg_ws"
            ws_svg.mkdir()
            (ws_svg / "grid_manifest.json").write_text(
                json.dumps({"topic": "Coffee logo", "count": 4, "artifact_type": "svg"}),
                encoding="utf-8",
            )
            st_svg = grid_server.scan_workspace_state(ws_svg, default_count=4)
            names_svg = [c["name"] for c in st_svg["generations"][0]["cells"]]
            self.assertEqual(names_svg, ["Logo concept 1A", "Logo concept 1B", "Logo concept 1C", "Logo concept 1D"])
            for preset in ("Obsidian Telemetry", "Kinetic Brutalist", "Swiss Editorial", "Orbital AI"):
                self.assertNotIn(preset, names_svg)

            ws_html = pathlib.Path(tmp) / "html_ws"
            ws_html.mkdir()
            (ws_html / "grid_manifest.json").write_text(
                json.dumps({"topic": "Landing page", "count": 2, "artifact_type": "html"}),
                encoding="utf-8",
            )
            st_html = grid_server.scan_workspace_state(ws_html, default_count=2)
            names_html = [c["name"] for c in st_html["generations"][0]["cells"]]
            self.assertEqual(names_html, ["Concept 1A", "Concept 1B"])

    def test_keep_intent_routes_variation_and_combination_prompts(self) -> None:
        state = {
            "existing_ready_count": 4,
            "generations": [
                {
                    "gen": 1,
                    "count": 4,
                    "slots": ["1A", "1B", "1C", "1D"],
                    "cells": [{"key": k, "status": "ready"} for k in ("1A", "1B", "1C", "1D")],
                }
            ],
        }
        p1 = grid_server.resolve_reply_plan({"message": "@1B Give me simpler versions of this", "gen": 1, "count": 4}, state)
        self.assertEqual(p1["mode"], "keep_and_regenerate")
        self.assertEqual(p1["keep"], ["1B"])
        self.assertEqual(p1["target_gen"], 2)

        p2 = grid_server.resolve_reply_plan({"message": "@1A @1C Give me a combination of these", "gen": 1, "count": 4}, state)
        self.assertEqual(p2["mode"], "keep_and_regenerate")
        self.assertEqual(p2["keep"], ["1A", "1C"])

        # Explicit targeted in-place edit remains revise.
        p3 = grid_server.resolve_reply_plan({"message": "@1C make the primary button emerald", "gen": 1, "count": 4}, state)
        self.assertEqual(p3["mode"], "revise")
        self.assertEqual(p3["targets"], ["1C"])


class ReviewBlockerRegressionTests(unittest.TestCase):
    """Regression tests for HTTP CSRF/DNS-rebinding guards, keep-intent scoping, and CLI key validation."""

    @staticmethod
    def _raw_http_request(
        port: int,
        method: str,
        path: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        *,
        skip_host: bool = False,
        read_body: bool = True,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=skip_host or any(k.lower() == "host" for k in (headers or {})))
            for k, v in (headers or {}).items():
                conn.putheader(k, v)
            if body is not None and not any(k.lower() == "content-length" for k in (headers or {})):
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            resp = conn.getresponse()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            data = resp.read() if read_body else b""
            return resp.status, hdrs, data
        finally:
            conn.close()

    def test_http_rejects_cross_origin_and_strips_wildcard_cors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=4)
            port = srv.start()
            try:
                replies_path = ws / "replies.jsonl"
                payload = json.dumps({"message": "pwned", "gen": 1, "count": 4}).encode("utf-8")
                other_port = port + 1 if port < 65535 else port - 1

                # Cross-origin simple POST (text/plain) is rejected and writes nothing.
                status, hdrs, _ = self._raw_http_request(
                    port,
                    "POST",
                    "/api/reply",
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": "https://evil.example",
                        "Content-Type": "text/plain",
                    },
                    body=payload,
                )
                self.assertIn(status, (403, 415))
                self.assertNotIn("access-control-allow-origin", hdrs)
                self.assertFalse(replies_path.exists())

                # Null, cross-port, and portless loopback origins are rejected.
                for bad_origin in (
                    "null",
                    f"http://127.0.0.1:{other_port}",
                    "http://127.0.0.1",
                    f"http://evil.example:{port}",
                    f"http://user@127.0.0.1:{port}",
                    f"http://127.0.0.1:{port}/extra",
                ):
                    with self.subTest(origin=bad_origin):
                        st, h, raw = self._raw_http_request(
                            port,
                            "POST",
                            "/api/reply",
                            headers={
                                "Host": f"127.0.0.1:{port}",
                                "Origin": bad_origin,
                                "Content-Type": "application/json",
                            },
                            body=payload,
                        )
                        self.assertEqual(st, 403)
                        self.assertNotIn("access-control-allow-origin", h)
                        self.assertFalse(json.loads(raw.decode("utf-8")).get("ok", True))
                        self.assertFalse(replies_path.exists())

                # Cross-origin GET /api/state is rejected with no wildcard CORS header.
                st_get, h_get, raw_get = self._raw_http_request(
                    port,
                    "GET",
                    "/api/state",
                    headers={"Host": f"127.0.0.1:{port}", "Origin": "https://evil.example"},
                )
                self.assertEqual(st_get, 403)
                self.assertNotEqual(h_get.get("access-control-allow-origin"), "*")
                self.assertNotIn("access-control-allow-origin", h_get)
                self.assertFalse(json.loads(raw_get.decode("utf-8")).get("ok", True))

                # Cross-origin OPTIONS and SSE GET are rejected with no wildcard CORS header.
                st_opt_bad, h_opt_bad, _ = self._raw_http_request(
                    port,
                    "OPTIONS",
                    "/api/reply",
                    headers={"Host": f"127.0.0.1:{port}", "Origin": "https://evil.example"},
                )
                self.assertEqual(st_opt_bad, 403)
                self.assertNotIn("access-control-allow-origin", h_opt_bad)

                st_sse_bad, h_sse_bad, _ = self._raw_http_request(
                    port,
                    "GET",
                    "/api/events",
                    headers={"Host": f"127.0.0.1:{port}", "Origin": "https://evil.example"},
                    read_body=False,
                )
                self.assertEqual(st_sse_bad, 403)
                self.assertNotIn("access-control-allow-origin", h_sse_bad)

                # Same-origin GET, OPTIONS, and SSE succeed without wildcard CORS headers.
                st_ok, h_ok, _ = self._raw_http_request(
                    port,
                    "GET",
                    "/api/state",
                    headers={"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"},
                )
                self.assertEqual(st_ok, 200)
                self.assertNotIn("access-control-allow-origin", h_ok)

                st_opt_ok, h_opt_ok, _ = self._raw_http_request(
                    port,
                    "OPTIONS",
                    "/api/reply",
                    headers={"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"},
                )
                self.assertEqual(st_opt_ok, 204)
                self.assertNotIn("access-control-allow-origin", h_opt_ok)

                st_sse_ok, h_sse_ok, _ = self._raw_http_request(
                    port,
                    "GET",
                    "/api/events",
                    headers={"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"},
                    read_body=False,
                )
                self.assertEqual(st_sse_ok, 200)
                self.assertNotIn("access-control-allow-origin", h_sse_ok)
            finally:
                srv.stop()

    def test_http_rejects_spoofed_or_missing_host_and_allows_public_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=4)
            port = srv.start()
            try:
                for bad_host in ("evil.example", f"evil.example:{port}", "127.0.0.1.evil.example", "localhost@evil.example", ""):
                    with self.subTest(host=bad_host):
                        st, _, raw = self._raw_http_request(port, "GET", "/api/state", headers={"Host": bad_host})
                        self.assertEqual(st, 403)
                        self.assertFalse(json.loads(raw.decode("utf-8")).get("ok", True))

                # Missing Host header is rejected on GET, HEAD, OPTIONS, and POST.
                for method, path in (("GET", "/api/state"), ("HEAD", "/api/state"), ("OPTIONS", "/api/reply"), ("POST", "/api/reply")):
                    with self.subTest(missing_host=method):
                        st, _, _ = self._raw_http_request(port, method, path, skip_host=True)
                        self.assertEqual(st, 403)

                # Loopback aliases (localhost, [::1]) are accepted.
                for good_host, good_origin in (
                    (f"localhost:{port}", f"http://localhost:{port}"),
                    ("LOCALHOST", f"http://localhost:{port}"),
                    (f"[::1]:{port}", f"http://[::1]:{port}"),
                    ("[::1]", f"http://[::1]:{port}"),
                ):
                    with self.subTest(good_host=good_host):
                        st, _, _ = self._raw_http_request(
                            port,
                            "GET",
                            "/api/state",
                            headers={"Host": good_host, "Origin": good_origin},
                        )
                        self.assertEqual(st, 200)
            finally:
                srv.stop()

            # Configured --public-host (without and with explicit port).
            srv_pub = grid_server.StudioSheetServer(
                ws, host="127.0.0.1", port=0, default_count=4, public_host="Studio.Example.COM"
            )
            pub_port = srv_pub.start()
            try:
                other_port = pub_port + 1 if pub_port < 65535 else pub_port - 1
                st_ok, _, _ = self._raw_http_request(
                    pub_port,
                    "GET",
                    "/api/state",
                    headers={"Host": f"studio.example.com:{pub_port}", "Origin": f"http://studio.example.com:{pub_port}"},
                )
                self.assertEqual(st_ok, 200)
                st_proxy, _, _ = self._raw_http_request(
                    pub_port,
                    "GET",
                    "/api/state",
                    headers={"Host": "studio.example.com", "Origin": "https://studio.example.com"},
                )
                self.assertEqual(st_proxy, 200)
                st_wrong_port, _, _ = self._raw_http_request(
                    pub_port,
                    "GET",
                    "/api/state",
                    headers={"Host": f"studio.example.com:{pub_port}", "Origin": f"http://studio.example.com:{other_port}"},
                )
                self.assertEqual(st_wrong_port, 403)
                st_evil, _, _ = self._raw_http_request(
                    pub_port,
                    "GET",
                    "/api/state",
                    headers={"Host": "evil.example"},
                )
                self.assertEqual(st_evil, 403)
            finally:
                srv_pub.stop()

            srv_pub_port = grid_server.StudioSheetServer(
                ws, host="127.0.0.1", port=0, default_count=4, public_host="studio.example.com:8443"
            )
            pp = srv_pub_port.start()
            try:
                st_match, _, _ = self._raw_http_request(
                    pp,
                    "GET",
                    "/api/state",
                    headers={"Host": "studio.example.com:8443", "Origin": "https://studio.example.com:8443"},
                )
                self.assertEqual(st_match, 200)
                st_mismatch, _, _ = self._raw_http_request(
                    pp,
                    "GET",
                    "/api/state",
                    headers={"Host": "studio.example.com:8443", "Origin": "https://studio.example.com:9443"},
                )
                self.assertEqual(st_mismatch, 403)
            finally:
                srv_pub_port.stop()

    def test_http_post_requires_json_content_type_and_valid_content_length(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=4)
            port = srv.start()
            try:
                replies_path = ws / "replies.jsonl"
                payload = json.dumps({"message": "hello", "gen": 1, "count": 4}).encode("utf-8")

                for ctype in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", None):
                    with self.subTest(content_type=ctype):
                        hdrs = {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"}
                        if ctype is not None:
                            hdrs["Content-Type"] = ctype
                        st, _, raw = self._raw_http_request(port, "POST", "/api/reply", headers=hdrs, body=payload)
                        self.assertEqual(st, 415)
                        self.assertFalse(json.loads(raw.decode("utf-8")).get("ok", True))
                        self.assertFalse(replies_path.exists())

                for bad_len in ("-1", "not-a-number", "", "+5", "1_0"):
                    with self.subTest(content_length=bad_len):
                        st, _, raw = self._raw_http_request(
                            port,
                            "POST",
                            "/api/reply",
                            headers={
                                "Host": f"127.0.0.1:{port}",
                                "Content-Type": "application/json",
                                "Content-Length": bad_len,
                            },
                        )
                        self.assertEqual(st, 400)
                        err_body = json.loads(raw.decode("utf-8"))
                        self.assertFalse(err_body.get("ok", True))
                        self.assertIn("Content-Length", err_body.get("error", ""))

                self.assertTrue(hasattr(grid_server, "MAX_POST_BODY_BYTES"))
                too_big = int(grid_server.MAX_POST_BODY_BYTES) + 1
                with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                    req = (
                        f"POST /api/reply HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        f"Content-Type: application/json\r\n"
                        f"Content-Length: {too_big}\r\n"
                        f"Connection: close\r\n\r\n"
                    ).encode("ascii")
                    sock.sendall(req)
                    sock.shutdown(socket.SHUT_WR)
                    resp_bytes = sock.recv(4096)
                status_line = resp_bytes.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
                self.assertIn(" 413 ", status_line)
                self.assertFalse(replies_path.exists())
            finally:
                srv.stop()

    def test_http_same_origin_post_reply_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=4)
            port = srv.start()
            try:
                for ctype, msg in (
                    ("application/json", "Warm bakery landing page"),
                    ("application/json; charset=utf-8", "Make it brighter"),
                ):
                    payload = json.dumps({"message": msg, "gen": 1, "count": 4}).encode("utf-8")
                    st, hdrs, raw = self._raw_http_request(
                        port,
                        "POST",
                        "/api/reply",
                        headers={
                            "Host": f"127.0.0.1:{port}",
                            "Origin": f"http://127.0.0.1:{port}",
                            "Content-Type": ctype,
                        },
                        body=payload,
                    )
                    self.assertEqual(st, 200)
                    self.assertNotIn("access-control-allow-origin", hdrs)
                    self.assertTrue(json.loads(raw.decode("utf-8")).get("ok"))
                lines = (ws / "replies.jsonl").read_text(encoding="utf-8").strip().splitlines()
                self.assertEqual(len(lines), 2)
            finally:
                srv.stop()

    def test_keep_intent_scopes_versions_of_to_pronouns_and_cell_keys(self) -> None:
        state = {
            "existing_ready_count": 4,
            "generations": [
                {
                    "gen": 1,
                    "count": 4,
                    "slots": ["1A", "1B", "1C", "1D"],
                    "cells": [{"key": k, "status": "ready"} for k in ("1A", "1B", "1C", "1D")],
                }
            ],
        }
        for msg in (
            "@1A use a smaller version of the logo",
            "@1A make a darker version of the hero button",
            "@1A show the 2026 version of the footer",
        ):
            with self.subTest(revise_msg=msg):
                plan = grid_server.resolve_reply_plan({"message": msg, "gen": 1, "count": 4}, state)
                self.assertEqual(plan["mode"], "revise")
                self.assertEqual(plan["targets"], ["1A"])

        for msg, expected_keep in (
            ("@1B Give me simpler versions of this", ["1B"]),
            ("@1A give me versions of 1A", ["1A"]),
            ("@1A give me versions of @1A", ["1A"]),
        ):
            with self.subTest(keep_msg=msg):
                plan = grid_server.resolve_reply_plan({"message": msg, "gen": 1, "count": 4}, state)
                self.assertEqual(plan["mode"], "keep_and_regenerate")
                self.assertEqual(plan["keep"], expected_keep)

    def test_run_grid_cli_rejects_empty_and_invalid_keep_and_revise_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cli_ws = pathlib.Path(tmp) / "cli-ws"
            cli_ws.mkdir()
            (cli_ws / "1A.html").write_text("<!doctype html><html><body>1A</body></html>", encoding="utf-8")
            (cli_ws / "1B.html").write_text("<!doctype html><html><body>1B</body></html>", encoding="utf-8")
            (cli_ws / "grid_manifest.json").write_text(
                json.dumps({"topic": "Gen 1", "count": 2, "artifact_type": "html", "status": "ready"}),
                encoding="utf-8",
            )
            before = {p.name: _sha256_file(p) for p in sorted(cli_ws.iterdir()) if p.is_file()}
            before_entries = sorted(p.name for p in cli_ws.iterdir())

            calls: list[tuple[str, dict[str, Any]]] = []
            orig_keep = run_grid.regenerate_around_keepers
            orig_rev_one = run_grid.revise_single_cell
            orig_rev_batch = run_grid.revise_cells_batch
            orig_gen = run_grid.run_design_grid

            def _record(name: str):
                def _fn(**kwargs: Any) -> dict[str, Any]:
                    calls.append((name, kwargs))
                    return {"ok": True}
                return _fn

            run_grid.regenerate_around_keepers = _record("keep")  # type: ignore[assignment]
            run_grid.revise_single_cell = _record("rev_one")  # type: ignore[assignment]
            run_grid.revise_cells_batch = _record("rev_batch")  # type: ignore[assignment]
            run_grid.run_design_grid = _record("gen")  # type: ignore[assignment]
            try:
                bad_cases = [
                    (["--dir", str(cli_ws), "--keep", "", "--count", "2"], "--keep"),
                    (["--dir", str(cli_ws), "--keep", ",", "--count", "2"], "--keep"),
                    (["--dir", str(cli_ws), "--keep", "   ", "--count", "2"], "--keep"),
                    (["--dir", str(cli_ws), "--keep", "1Z", "--count", "2"], "--keep"),
                    (["--dir", str(cli_ws), "--keep", "A1", "--count", "2"], "--keep"),
                    (["--dir", str(cli_ws), "--keep", "1A,1Z", "--count", "2"], "--keep"),
                    (["--dir", str(cli_ws), "--revise", "", "--instruction", "warmer"], "--revise"),
                    (["--dir", str(cli_ws), "--revise", ",", "--instruction", "warmer"], "--revise"),
                    (["--dir", str(cli_ws), "--revise", "   ", "--instruction", "warmer"], "--revise"),
                    (["--dir", str(cli_ws), "--revise", "1Z", "--instruction", "warmer"], "--revise"),
                    (["--dir", str(cli_ws), "--revise", "A1", "--instruction", "warmer"], "--revise"),
                    (["--dir", str(cli_ws), "--revise", "1A,1Z", "--instruction", "warmer"], "--revise"),
                ]
                for argv, flag in bad_cases:
                    with self.subTest(argv=argv):
                        stderr_buf = io.StringIO()
                        stdout_buf = io.StringIO()
                        with contextlib.redirect_stderr(stderr_buf), contextlib.redirect_stdout(stdout_buf):
                            with self.assertRaises(SystemExit) as ctx:
                                run_grid.main(argv)
                        self.assertNotEqual(ctx.exception.code, 0)
                        err_text = stderr_buf.getvalue()
                        self.assertIn(flag, err_text)
                        self.assertEqual(calls, [])
                        after_entries = sorted(p.name for p in cli_ws.iterdir())
                        after = {p.name: _sha256_file(p) for p in sorted(cli_ws.iterdir()) if p.is_file()}
                        self.assertEqual(after_entries, before_entries)
                        self.assertEqual(after, before)

                # Valid prefixed/lowercase keys still pass and normalize cleanly.
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(run_grid.main(["--dir", str(cli_ws), "--keep", "@1a", "--count", "2"]), 0)
                    self.assertEqual(run_grid.main(["--dir", str(cli_ws), "--revise", "@1b", "--instruction", "warmer"]), 0)
                self.assertEqual([c[0] for c in calls], ["keep", "rev_one"])
                self.assertEqual(calls[0][1]["keep_keys"], ["1A"])
                self.assertEqual(calls[1][1]["cell_key"], "1B")
            finally:
                run_grid.regenerate_around_keepers = orig_keep  # type: ignore[assignment]
                run_grid.revise_single_cell = orig_rev_one  # type: ignore[assignment]
                run_grid.revise_cells_batch = orig_rev_batch  # type: ignore[assignment]
                run_grid.run_design_grid = orig_gen  # type: ignore[assignment]


if __name__ == "__main__":
    unittest.main()
