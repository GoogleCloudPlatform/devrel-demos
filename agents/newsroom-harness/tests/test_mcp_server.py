# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit and security tests for Glowworm Newsroom MCP App UI and stdio MCP server."""

from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from glowworm.critic import CriticHistory, CriticRound, compute_draft_sha256, save_critic_history
from glowworm.cuts import init_ledger
from glowworm.mcp_server import (
    ALLOWED_INTAKE_EXTENSIONS,
    MAX_INTAKE_FILE_BYTES,
    GlowwormMcpServer,
    stage_intake_file,
)
from glowworm.newsroom_app import (
    MCP_APP_MIME_TYPE,
    MCP_APP_URI,
    render_newsroom_mcp_app_html,
)


class TestNewsroomMcpAppHtml(unittest.TestCase):
    def test_render_newsroom_mcp_app_html_is_csp_safe_and_implements_sep1865_bridge(self) -> None:
        html = render_newsroom_mcp_app_html()
        self.assertEqual(MCP_APP_URI, "ui://glowworm/newsroom.html")
        self.assertEqual(MCP_APP_MIME_TYPE, "text/html;profile=mcp-app")
        self.assertIn("<!DOCTYPE html>", html)

        # Strict default-src 'none' CSP compliance: zero external scripts/stylesheets/links
        self.assertIsNone(re.search(r'<script[^>]+src=["\']https?://', html, re.IGNORECASE))
        self.assertIsNone(re.search(r'<link[^>]+href=["\']https?://', html, re.IGNORECASE))

        # Embedded lossless HQ pixel art
        self.assertIn("data:image/png;base64,", html)

        # Zero unsafe DOM sinks, native <form> submission, or web storage
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage", "sessionStorage", "<form"):
            self.assertNotIn(forbidden, html, f"Forbidden construct '{forbidden}' found in MCP App HTML")

        # SEP-1865 JSON-RPC postMessage bridge & security validation
        for token in (
            "ui/initialize",
            "ui/notifications/initialized",
            "ui/notifications/size-changed",
            "ui/notifications/host-context-changed",
            "ui/notifications/tool-result",
            "ui/update-model-context",
            "com.google.antigravity/ui",
            "Newsroom intake",
            "tools/call",
            "stage_intake_file",
            "ping",
            "event.source !== window.parent",
            "--color-background-primary",
            "--color-text-primary",
            "--color-border-primary",
        ):
            self.assertIn(token, html, f"Expected MCP App token '{token}' missing")

        # All 3 intake fields present (no inline submit button — user replies in chat once filled)
        for label in (
            "1. Document to update",
            "2. Writing voice",
            "Executive",
            "Technical",
            "50/50 Blend",
            "3. New Glowworm tab?",
            "Yes",
            "No",
        ):
            self.assertIn(label, html)

    def test_mcp_app_inline_javascript_parses_cleanly_with_no_broken_string_literals(self) -> None:
        html = render_newsroom_mcp_app_html()
        scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
        self.assertEqual(len(scripts), 1)
        js = scripts[0]

        # Pure-Python guard against unescaped newlines breaking single-quoted JS strings
        self.assertNotIn("'Glowworm Newsroom intake:\n", js)
        self.assertIn("colorScheme", js)
        self.assertIn("width:", js)
        self.assertIn("ui/resource-teardown", js)
        self.assertLess(js.index("ui/notifications/initialized"), js.index("startAutoResize();"))

        # Keep Field 1's supported-formats hint, hide errorMsg by default, and sync live via updateModelContext
        self.assertIn("Supports Google Docs URLs, drag-and-drop", html)
        self.assertIn('id="errorMsg" class="status-text err hidden"', html)
        self.assertIn("hostCapabilities.updateModelContext", js)
        self.assertIn("fileStageSeq", js)
        self.assertIn("lastSyncedContextText", js)
        self.assertIn("wasDashboard", js)

        # Unified sharable UI: same masthead/hero/5-tile metrics bar on load & post-grading, clean Open Google Doc button
        for dash_token in (
            'id="metricsBar"',
            'id="dashboardSection"',
            'id="sceneCanvas"',
            'id="metricTrust"',
            'id="metricWriting"',
            'id="metricVoice"',
            'id="metricReview"',
            'id="metricFacts"',
            'id="openDocBtn"',
            ">Workshop<",
            "ui/open-link",
            "res && res.isError",
            "drawRoom5Press",
        ):
            self.assertIn(dash_token, html, f"Expected live dashboard token '{dash_token}' missing in MCP App HTML")
        self.assertLess(html.index('id="heroFrame"'), html.index('id="metricsBar"'))
        self.assertLess(html.index('id="metricsBar"'), html.index('id="intakeView"'))
        self.assertIn("metricVoice.textContent", js)

        # Clean minimal intake & graded card: no redundant subtitles, sub-metrics, station tabs, New doc, or noisy footer copy
        for removed in (
            "voiceHint",
            "tabHint",
            "Flagship executive keynote",
            "Creates &lt;Tab&gt; (glowworm)",
            "Ready — pick a document",
            "Sent to chat! Glowworm Newsroom is starting...",
            "VIRTUAL WORKSHOP",
            "roundPart",
            "statusPill.textContent",
            "metricChairs",
            "metricPacing",
            "stationBar",
            "newDocBtn",
            "Start in Newsroom",
            "submitBtn",
            "ui/message",
        ):
            self.assertNotIn(removed, html, f"Redundant UI copy '{removed}' should stay removed")

        node_bin = shutil.which("node")
        if node_bin:
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as handle:
                handle.write(js)
                js_path = Path(handle.name)
            try:
                proc = subprocess.run([node_bin, "--check", str(js_path)], capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, msg=f"Inline MCP App JS syntax error:\n{proc.stderr}")
            finally:
                js_path.unlink(missing_ok=True)


class TestGlowwormMcpServer(unittest.TestCase):
    def test_mcp_lifecycle_tools_list_resources_list_and_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            mem_dir = Path(tmp) / "memory"
            srv = GlowwormMcpServer(data_dir=data_dir, memory_dir=mem_dir)

            # initialize
            init_resp = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
                }
            )
            self.assertIsNotNone(init_resp)
            self.assertEqual(init_resp["id"], 1)
            self.assertIn("tools", init_resp["result"]["capabilities"])
            self.assertIn("resources", init_resp["result"]["capabilities"])

            # notifications/initialized returns None
            notif_resp = srv.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.assertIsNone(notif_resp)

            # ping
            ping_resp = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
            self.assertEqual(ping_resp["result"], {})

            # resources/list
            rlist = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
            resources = rlist["result"]["resources"]
            self.assertEqual(len(resources), 1)
            self.assertEqual(resources[0]["uri"], MCP_APP_URI)
            self.assertEqual(resources[0]["mimeType"], MCP_APP_MIME_TYPE)
            self.assertEqual(resources[0]["_meta"]["ui"]["prefersBorder"], False)

            # resources/read
            rread = srv.handle_message(
                {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": MCP_APP_URI}}
            )
            contents = rread["result"]["contents"]
            self.assertEqual(len(contents), 1)
            self.assertEqual(contents[0]["mimeType"], MCP_APP_MIME_TYPE)
            self.assertEqual(contents[0]["_meta"]["ui"]["prefersBorder"], False)
            self.assertIn("GLOWWORM NEWSROOM", contents[0]["text"])

            # tools/list
            tlist = srv.handle_message({"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
            tools_by_name = {t["name"]: t for t in tlist["result"]["tools"]}
            self.assertIn("open_newsroom", tools_by_name)
            self.assertIn("stage_intake_file", tools_by_name)
            open_meta = tools_by_name["open_newsroom"]["_meta"]
            self.assertEqual(open_meta["ui"]["resourceUri"], MCP_APP_URI)
            self.assertNotIn("com.google.antigravity/ui", open_meta)
            stage_meta = tools_by_name["stage_intake_file"]["_meta"]
            self.assertEqual(stage_meta["ui"]["visibility"], ["app"])

    def test_open_newsroom_tool_returns_content_and_structured_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = GlowwormMcpServer(data_dir=Path(tmp) / "data", memory_dir=Path(tmp) / "memory")

            # Empty arguments work cleanly
            resp1 = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "open_newsroom", "arguments": {}},
                }
            )
            self.assertFalse(resp1["result"].get("isError", False))
            self.assertTrue(resp1["result"]["content"][0]["text"])
            sc1 = resp1["result"]["structuredContent"]
            self.assertEqual(sc1["station"], 0)
            self.assertEqual(sc1["voice"], "executive")

            # Explicit voice=technical, fresh=True
            resp2 = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "open_newsroom",
                        "arguments": {"voice": "technical", "fresh": True},
                    },
                }
            )
            self.assertFalse(resp2["result"].get("isError", False))
            self.assertEqual(resp2["result"]["structuredContent"]["voice"], "technical")

    def test_stage_intake_file_happy_path_and_security_rejections(self) -> None:
        self.assertEqual(ALLOWED_INTAKE_EXTENSIONS, frozenset({".md", ".txt", ".docx", ".pdf", ".html"}))
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            srv = GlowwormMcpServer(data_dir=data_dir, memory_dir=Path(tmp) / "memory")

            # Happy path
            sample_bytes = b"# Draft Title\n\nSome content."
            b64 = base64.b64encode(sample_bytes).decode("ascii")
            ok_resp = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 20,
                    "method": "tools/call",
                    "params": {
                        "name": "stage_intake_file",
                        "arguments": {"filename": "My Draft (v2).md", "content_base64": b64},
                    },
                }
            )
            self.assertFalse(ok_resp["result"].get("isError", False))
            staged = ok_resp["result"]["structuredContent"]
            staged_path = Path(staged["path"]).resolve()
            intake_dir = (data_dir / "intake").resolve()
            self.assertEqual(staged_path.parent, intake_dir)
            self.assertEqual(staged_path.read_bytes(), sample_bytes)
            self.assertEqual(staged["bytes"], len(sample_bytes))
            if os.name == "posix":
                mode = stat.S_IMODE(staged_path.stat().st_mode)
                self.assertEqual(mode, 0o600)

            # Security rejections (must fail closed and write zero extra files)
            before_files = set(intake_dir.iterdir())
            oversize_b64 = base64.b64encode(b"A" * (MAX_INTAKE_FILE_BYTES + 1)).decode("ascii")
            bad_cases = [
                {"filename": "../../etc/passwd.md", "content_base64": b64},
                {"filename": "..\\..\\evil.md", "content_base64": b64},
                {"filename": ".hidden.md", "content_base64": b64},
                {"filename": "exploit.sh", "content_base64": b64},
                {"filename": "run.exe", "content_base64": b64},
                {"filename": "draft.md", "content_base64": "!!!not-valid-base64!!!"},
                {"filename": "huge.md", "content_base64": oversize_b64},
                {"filename": "", "content_base64": b64},
                {"filename": "draft.md"},
            ]
            for idx, args in enumerate(bad_cases):
                resp = srv.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 30 + idx,
                        "method": "tools/call",
                        "params": {"name": "stage_intake_file", "arguments": args},
                    }
                )
                self.assertTrue(
                    resp["result"].get("isError", False),
                    f"Expected isError=True for adversarial case {args.get('filename')!r}",
                )
            self.assertEqual(set(intake_dir.iterdir()), before_files)

            # Direct helper call also raises ValueError on traversal
            with self.assertRaises(ValueError):
                stage_intake_file("../escape.md", b64, data_dir=data_dir)

    def test_stdio_loop_handles_malformed_json_and_unknown_methods_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = GlowwormMcpServer(data_dir=Path(tmp) / "data", memory_dir=Path(tmp) / "memory")
            stdin_lines = "\n".join(
                [
                    "",
                    "{not valid json",
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "no/such/method"}),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {"name": "no_such_tool", "arguments": {}},
                        }
                    ),
                    json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}),
                ]
            ) + "\n"
            out_buf = io.StringIO()
            rc = srv.serve_stdio(io.StringIO(stdin_lines), out_buf)
            self.assertEqual(rc, 0)
            responses = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
            self.assertEqual(len(responses), 4)
            self.assertEqual(responses[0]["error"]["code"], -32700)
            self.assertEqual(responses[1]["error"]["code"], -32601)
            self.assertEqual(responses[2]["error"]["code"], -32602)
            self.assertEqual(responses[3]["id"], 3)
            self.assertEqual(responses[3]["result"], {})

    def test_bin_glowworm_mcp_wrapper_responds_over_stdio(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        wrapper = repo_root / "bin" / "glowworm-mcp"
        self.assertTrue(wrapper.exists())
        with tempfile.TemporaryDirectory() as tmp:
            req = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}) + "\n"
            proc = subprocess.run(
                [sys.executable, str(wrapper), "--data-dir", str(Path(tmp) / "data")],
                input=req,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            resp = json.loads(proc.stdout.strip())
            self.assertEqual(resp["id"], 99)
            self.assertEqual(resp["result"], {})

    def test_stage_intake_file_rejects_symlinked_intake_dir_and_whitespace_bomb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            outside_dir = tmp_path / "outside"
            outside_dir.mkdir()
            symlink_intake = data_dir / "intake"
            symlink_intake.symlink_to(outside_dir)

            b64 = base64.b64encode(b"hello").decode("ascii")
            with self.assertRaises(ValueError) as ctx:
                stage_intake_file("draft.md", b64, data_dir=data_dir)
            self.assertIn("symlink", str(ctx.exception).lower())
            self.assertEqual(list(outside_dir.iterdir()), [])

            # Whitespace-padded oversized string rejected fast before regex/decode
            fresh_data = tmp_path / "fresh_data"
            huge_ws = (" " * (MAX_INTAKE_FILE_BYTES * 3)) + b64
            with self.assertRaises(ValueError):
                stage_intake_file("draft.md", huge_ws, data_dir=fresh_data)

    def test_open_newsroom_validation_errors_and_unknown_resource_uri(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = GlowwormMcpServer(data_dir=Path(tmp) / "data", memory_dir=Path(tmp) / "memory")

            # Conflicting fresh=True + article_id
            r_conflict = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 50,
                    "method": "tools/call",
                    "params": {"name": "open_newsroom", "arguments": {"article_id": "demo", "fresh": True}},
                }
            )
            self.assertTrue(r_conflict["result"].get("isError"))
            self.assertIn("CONFLICTING_ARGS", r_conflict["result"]["content"][0]["text"])

            # Invalid voice
            r_voice = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 51,
                    "method": "tools/call",
                    "params": {"name": "open_newsroom", "arguments": {"voice": "pirate"}},
                }
            )
            self.assertTrue(r_voice["result"].get("isError"))

            # Unknown argument
            r_unknown_arg = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 52,
                    "method": "tools/call",
                    "params": {"name": "open_newsroom", "arguments": {"bogus": 1}},
                }
            )
            self.assertTrue(r_unknown_arg["result"].get("isError"))

            # Unknown resource URI -> JSON-RPC -32602
            r_bad_uri = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 53,
                    "method": "resources/read",
                    "params": {"uri": "ui://glowworm/does-not-exist.html"},
                }
            )
            self.assertEqual(r_bad_uri["error"]["code"], -32602)

            # Frontend HTML includes content[0].text JSON fallback and only encodes base64 when serverTools is present
            html = render_newsroom_mcp_app_html()
            self.assertIn("JSON.parse(toolRes.content[0].text)", html)
            self.assertLess(html.index("hostCapabilities.serverTools"), html.index("fileToBase64(attachedFile)"))

    def test_resources_read_hot_reloads_ui_module_when_mtime_changes_and_falls_back_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = GlowwormMcpServer(data_dir=Path(tmp) / "data", memory_dir=Path(tmp) / "memory")
            original_mtime = srv._newsroom_app_mtime_ns
            self.assertIsNotNone(original_mtime)

            # Unchanged mtime does not call importlib.reload
            with mock.patch("glowworm.mcp_server.importlib.reload") as mock_reload:
                resp = srv.handle_message(
                    {"jsonrpc": "2.0", "id": 60, "method": "resources/read", "params": {"uri": MCP_APP_URI}}
                )
                self.assertEqual(mock_reload.call_count, 0)
                self.assertIn("GLOWWORM NEWSROOM", resp["result"]["contents"][0]["text"])

            # Changed mtime triggers reload and updates cached mtime
            srv._newsroom_app_mtime_ns = (original_mtime or 0) - 1
            with mock.patch("glowworm.mcp_server.importlib.reload") as mock_reload:
                resp = srv.handle_message(
                    {"jsonrpc": "2.0", "id": 61, "method": "resources/read", "params": {"uri": MCP_APP_URI}}
                )
                self.assertEqual(mock_reload.call_count, 1)
                self.assertEqual(srv._newsroom_app_mtime_ns, original_mtime)
                self.assertIn("GLOWWORM NEWSROOM", resp["result"]["contents"][0]["text"])

            # Reload failure logs to stderr, keeps prior mtime for retry, and still returns valid HTML
            srv._newsroom_app_mtime_ns = (original_mtime or 0) - 2
            err_buf = io.StringIO()
            with mock.patch("glowworm.mcp_server.importlib.reload", side_effect=SyntaxError("broken edit")):
                with mock.patch("glowworm.mcp_server.sys.stderr", err_buf):
                    resp = srv.handle_message(
                        {"jsonrpc": "2.0", "id": 62, "method": "resources/read", "params": {"uri": MCP_APP_URI}}
                    )
            self.assertIn("GLOWWORM NEWSROOM", resp["result"]["contents"][0]["text"])
            self.assertIn("reload of newsroom_app failed", err_buf.getvalue())
            self.assertEqual(srv._newsroom_app_mtime_ns, (original_mtime or 0) - 2)

    def test_open_newsroom_post_grading_returns_live_scores_chair_scores_gdoc_url_and_brevity_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            mem_dir = tmp_path / "memory"
            init_ledger("graded-article", memory_dir=mem_dir)

            draft = tmp_path / "graded_r2.md"
            draft.write_text(
                "# Faster Robots Through Simulation\n\n"
                "We built a repeatable simulation workflow for your robotics teams.\n\n"
                "Short punchy thesis lands cleanly.\n\n"
                "## Governance and cost controls\n\n"
                "Your data stays yours under our published service terms, with strict IAM permissions and billing budgets keeping compute predictable.\n\n"
                "## Putting this into practice\n\n"
                "Start small in one sandbox before rolling out to physical hardware.\n",
                encoding="utf-8",
            )
            draft_sha = compute_draft_sha256(draft.read_text(encoding="utf-8"))
            hist = CriticHistory.new("graded-article")
            hist.rounds.append(
                CriticRound(
                    iteration=2,
                    recorded_at="2026-12-05T22:00:00Z",
                    draft_sha256=draft_sha,
                    builder_model="gemini-4",
                    critic_model="Tech: claude | Writing: gemini",
                    cross_family=True,
                    lint_passed=True,
                    trust_score={"score": 100, "grade": "A+", "passed": True},
                    writing_score={"score": 89, "grade": "B+", "passed": True},
                    publish_ready=True,
                    escalate_to_human=False,
                    blocking_findings=[],
                    summary="Approved.",
                    chair_mode="dual",
                    tech_critic_model="claude",
                    writing_critic_model="gemini",
                    tech_chair_score=33,
                    writing_chair_score=56,
                )
            )
            save_critic_history(hist, memory_dir=mem_dir)

            srv = GlowwormMcpServer(data_dir=data_dir, memory_dir=mem_dir)
            gdoc_url = "https://docs.google.com/document/d/abc123/edit?tab=t.glow"
            resp = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 70,
                    "method": "tools/call",
                    "params": {
                        "name": "open_newsroom",
                        "arguments": {
                            "article_id": "graded-article",
                            "draft_path": str(draft),
                            "gdoc_url": gdoc_url,
                            "fresh": False,
                        },
                    },
                }
            )
            self.assertFalse(resp["result"].get("isError", False))
            sc = resp["result"]["structuredContent"]
            self.assertEqual(sc["article_id"], "graded-article")
            self.assertEqual(sc["writing_score"], 89)
            self.assertEqual(sc["tech_chair_score"], 33)
            self.assertEqual(sc["writing_chair_score"], 56)
            self.assertEqual(sc["gdoc_url"], gdoc_url)
            self.assertIsNotNone(sc["word_count"])
            self.assertIsNotNone(sc["burstiness_cv"])

            # Tool guidance reminds model to keep reply ultra-brief with no Key Upgrades wall
            text = resp["result"]["content"][0]["text"]
            self.assertIn("1-2 sentences", text)
            self.assertIn("Key Upgrades", text)

            # Modified draft marks Writing as Stale and clears chair scores
            draft.write_text(draft.read_text(encoding="utf-8") + "\nExtra ungraded paragraph.\n", encoding="utf-8")
            resp_stale = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 74,
                    "method": "tools/call",
                    "params": {
                        "name": "open_newsroom",
                        "arguments": {"article_id": "graded-article", "draft_path": str(draft), "fresh": False},
                    },
                }
            )
            sc_stale = resp_stale["result"]["structuredContent"]
            self.assertEqual(sc_stale["writing_display"], "Stale")
            self.assertIsNone(sc_stale["tech_chair_score"])
            self.assertIsNone(sc_stale["writing_chair_score"])

            # Security rejections on gdoc_url and draft_path
            for bad_url in (
                "javascript:alert(1)",
                "http://example.com/doc",
                "file:///etc/passwd",
                "https://docs.google.com/bad url",
                "https://docs.google.com/doc\x00evil",
            ):
                r_bad = srv.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 71,
                        "method": "tools/call",
                        "params": {"name": "open_newsroom", "arguments": {"article_id": "graded-article", "gdoc_url": bad_url}},
                    }
                )
                self.assertTrue(r_bad["result"].get("isError"), f"Expected error for unsafe gdoc_url {bad_url!r}")

            bad_ext = tmp_path / "secret.env"
            bad_ext.write_text("SECRET=1", encoding="utf-8")
            oversize_md = tmp_path / "huge.md"
            oversize_md.write_bytes(b"a" * (2 * 1024 * 1024 + 1))
            sym_md = tmp_path / "sym.md"
            sym_md.symlink_to(draft)
            for idx, bad_draft in enumerate(
                (str(bad_ext), str(sym_md), str(oversize_md), str(tmp_path / "missing.md"), str(tmp_path), "bad\npath.md")
            ):
                r_bad_draft = srv.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 75 + idx,
                        "method": "tools/call",
                        "params": {"name": "open_newsroom", "arguments": {"article_id": "graded-article", "draft_path": bad_draft}},
                    }
                )
                self.assertTrue(r_bad_draft["result"].get("isError"), f"Expected error for bad draft_path {bad_draft!r}")

    def test_compact_memory_app_only_tool_and_top_right_broom_button(self) -> None:
        html = render_newsroom_mcp_app_html()
        # Broom button & inline toast live cleanly inside .masthead-right next to Workshop pill
        self.assertIn('class="masthead-right"', html)
        self.assertIn('id="compactBtn"', html)
        self.assertIn('id="compactToast"', html)
        self.assertIn("compact_memory", html)
        self.assertIn("exclude_article_id", html)
        self.assertIn("<svg", html)
        self.assertIn("compactToastTimer", html)
        # Ensure broom button sits inside masthead before heroFrame (not dangling at bottom)
        self.assertLess(html.index('id="compactBtn"'), html.index('id="heroFrame"'))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            mem_dir = tmp_path / "memory"
            mem_dir.mkdir()

            from glowworm.cuts import BaseVoiceConfig, add_cut, ingest_source, init_ledger, save_ledger

            for slug, mtime in (("older-article", 1_700_000_100.0), ("current-article", 1_700_000_900.0)):
                ledger, path = init_ledger(slug, base_voice=BaseVoiceConfig(voice="executive"), memory_dir=mem_dir)
                paras = [f"Paragraph {i}: Verified simulation throughput rose 2.4x across GPU nodes." for i in range(12)]
                ingest_source(ledger, f"gdoc://{slug}/t.0", "\n\n".join(paras), role="root_draft")
                add_cut(
                    ledger,
                    kind="voice_anchor",
                    authority="author_directive",
                    payload={"text": paras[0], "why": "Hook", "preserve_terms": ["simulation"]},
                    source_uri=f"gdoc://{slug}/t.0",
                    excerpt=paras[0],
                )
                save_ledger(ledger, memory_dir=mem_dir)
                os.utime(path, (mtime, mtime))

            cur_before = (mem_dir / "current-article.cuts.json").read_bytes()
            old_before_size = (mem_dir / "older-article.cuts.json").stat().st_size

            srv = GlowwormMcpServer(data_dir=data_dir, memory_dir=mem_dir)
            list_resp = srv.handle_message({"jsonrpc": "2.0", "id": 80, "method": "tools/list", "params": {}})
            tools_by_name = {t["name"]: t for t in list_resp["result"]["tools"]}
            self.assertIn("compact_memory", tools_by_name)
            self.assertEqual(tools_by_name["compact_memory"]["_meta"]["ui"]["visibility"], ["app"])

            resp = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 81,
                    "method": "tools/call",
                    "params": {
                        "name": "compact_memory",
                        "arguments": {"exclude_article_id": "current-article"},
                    },
                }
            )
            self.assertFalse(resp["result"].get("isError", False))
            sc = resp["result"]["structuredContent"]
            self.assertTrue(sc["ok"])
            self.assertEqual(sc["compacted_projects"], 1)
            self.assertEqual(sc["compacted_article_ids"], ["older-article"])
            self.assertIn("current-article", sc["protected_article_ids"])
            self.assertGreater(sc["bytes_saved"], 0)
            self.assertEqual((mem_dir / "current-article.cuts.json").read_bytes(), cur_before)
            self.assertLess((mem_dir / "older-article.cuts.json").stat().st_size, old_before_size)

            # Security rejections: bad slug & unknown args
            for bad_args in ({"exclude_article_id": "../escape"}, {"exclude_article_id": 123}, {"bogus": True}):
                r_bad = srv.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 82,
                        "method": "tools/call",
                        "params": {"name": "compact_memory", "arguments": bad_args},
                    }
                )
                self.assertTrue(r_bad["result"].get("isError"), f"Expected error for bad compact_memory args {bad_args!r}")


if __name__ == "__main__":
    unittest.main()
