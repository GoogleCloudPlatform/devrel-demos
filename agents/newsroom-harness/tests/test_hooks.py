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
"""Unit tests for the Glowworm Newsroom native Antigravity subharness (hooks + bundled agents)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from glowworm.critic import CriticHistory, CriticRound, compute_draft_sha256, save_critic_history
from glowworm.cuts import BaseVoiceConfig, add_cut, ingest_source, init_ledger, save_ledger
from glowworm.hooks_cli import (
    _state_file_path,
    bind_conversation,
    handle_post_tool_use,
    handle_pre_invocation,
    handle_pre_tool_use,
    handle_stop,
    unbind_conversation,
)
from glowworm.newsroom import enter_newsroom, leave_newsroom
from tests.test_newsroom import FAILING_DRAFT, PASSING_EXECUTIVE_DRAFT


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestSubharnessBundleFiles(unittest.TestCase):
    def test_hooks_json_valid_antigravity_schema(self) -> None:
        hooks_path = REPO_ROOT / "hooks.json"
        self.assertTrue(hooks_path.exists(), "hooks.json must live at the plugin root")
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertIn("glowworm-subharness", data)
        cfg = data["glowworm-subharness"]

        # Flat events: PreInvocation and Stop
        for flat_event in ("PreInvocation", "Stop"):
            self.assertIsInstance(cfg.get(flat_event), list)
            self.assertGreaterEqual(len(cfg[flat_event]), 1)
            handler = cfg[flat_event][0]
            self.assertEqual(handler.get("type"), "command")
            self.assertTrue(str(handler.get("command", "")).startswith("./bin/glowworm hook "))

        # Grouped events: PreToolUse and PostToolUse
        for grouped_event in ("PreToolUse", "PostToolUse"):
            self.assertIsInstance(cfg.get(grouped_event), list)
            self.assertGreaterEqual(len(cfg[grouped_event]), 1)
            group = cfg[grouped_event][0]
            self.assertTrue(group.get("matcher"))
            self.assertIsInstance(group.get("hooks"), list)
            self.assertGreaterEqual(len(group["hooks"]), 1)
            self.assertEqual(group["hooks"][0].get("type"), "command")

    def test_bundled_critic_agents_have_valid_frontmatter(self) -> None:
        expected = {
            "glowworm-technical-chair": ["read_file", "search_web"],
            "glowworm-writing-chair": ["read_file"],
        }
        for name, expected_tools in expected.items():
            path = REPO_ROOT / "agents" / f"{name}.md"
            self.assertTrue(path.exists(), f"Missing bundled agent {path}")
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"))
            fm = text.split("---\n", 2)[1]
            self.assertIn(f"name: {name}", fm)
            self.assertIn("subagent: true", fm)
            self.assertIn("mainAgent: false", fm)
            for tool in expected_tools:
                self.assertIn(tool, fm)
            # Writer-blind critics must never have write or shell tools
            self.assertNotIn("write_file", fm)
            self.assertNotIn("edit_file", fm)
            self.assertNotIn("run_command", fm)


class TestSubharnessHooks(unittest.TestCase):
    def _setup_active_session(
        self,
        mem_dir: Path,
        article_id: str = "subharness-demo",
        *,
        conversation_id: str = "",
        voice: str = "executive",
    ) -> None:
        ledger, _ = init_ledger(
            article_id,
            base_voice=BaseVoiceConfig(voice=voice),
            memory_dir=mem_dir,
        )
        ingest_source(ledger, "doc://brief", PASSING_EXECUTIVE_DRAFT, role="root_draft")
        add_cut(
            ledger,
            kind="prohibition",
            authority="publisher_policy",
            source_uri="doc://brief",
            excerpt="enterprise security",
            payload={
                "claim_or_entity": "NDA partner",
                "forbidden_terms": ["SecretPartnerCorp"],
                "reason": "NDA not cleared",
            },
        )
        add_cut(
            ledger,
            kind="voice_anchor",
            authority="author_directive",
            source_uri="doc://brief",
            excerpt="Work now starts with governed orchestration.",
            payload={
                "text": "Work now starts with governed orchestration.",
                "why": "Signature opening pivot",
                "preserve_terms": ["governed orchestration"],
            },
        )
        save_ledger(ledger, memory_dir=mem_dir)
        enter_newsroom(article_id=article_id, voice=voice, memory_dir=mem_dir)
        if conversation_id:
            bind_conversation(
                conversation_id,
                article_id=article_id,
                voice=voice,
                memory_dir=mem_dir,
            )

    def _cleanup_conv_state(self, conv_id: str, mem_dir: Path) -> None:
        p = _state_file_path(conv_id, memory_dir=mem_dir)
        if p.exists():
            p.unlink()

    def test_all_hooks_noop_when_session_inactive_or_unbound(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            conv_id = "conv-inactive"
            self.addCleanup(self._cleanup_conv_state, conv_id, mem)

            # Empty memory dir (no session)
            self.assertEqual(handle_pre_invocation({"conversationId": conv_id, "invocationNum": 1}, memory_dir=mem), {})
            self.assertEqual(
                handle_pre_tool_use(
                    {
                        "conversationId": conv_id,
                        "toolCall": {
                            "name": "run_command",
                            "args": {"CommandLine": "gdocs mutate batch doc123 --tab 'Draft 1'"},
                        },
                    },
                    memory_dir=mem,
                ),
                {"decision": "allow"},
            )
            self.assertEqual(
                handle_post_tool_use({"conversationId": conv_id, "toolCall": {"name": "write_file", "args": {}}}, memory_dir=mem),
                {},
            )
            self.assertEqual(
                handle_stop(
                    {"conversationId": conv_id, "terminationReason": "NO_TOOL_CALL", "continuationActive": False},
                    memory_dir=mem,
                ),
                {"decision": "stop"},
            )

            # Active global session, but unbound conversationId -> still no-op!
            self._setup_active_session(mem)
            self.assertEqual(handle_pre_invocation({"conversationId": conv_id, "invocationNum": 1}, memory_dir=mem), {})

            # Standalone invocation without conversationId respects stepped_out
            leave_newsroom(memory_dir=mem)
            self.assertEqual(handle_pre_invocation({"invocationNum": 1}, memory_dir=mem), {})

    def test_conversation_scoping_isolates_unrelated_chats_and_parallel_articles(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            chat_a = "conv-chat-a"
            chat_b = "conv-chat-b-unrelated"
            chat_c = "conv-chat-c-parallel"
            for cid in (chat_a, chat_b, chat_c):
                self.addCleanup(self._cleanup_conv_state, cid, mem)

            # Create two article ledgers without pre-binding any conversation
            self._setup_active_session(mem, article_id="launch-exec", voice="executive")
            self._setup_active_session(mem, article_id="tech-guide", voice="technical")

            # 1. Chat A opens the Newsroom via MCP open_newsroom -> binds Chat A ONLY
            mcp_post = handle_post_tool_use(
                {
                    "conversationId": chat_a,
                    "toolCall": {
                        "name": "call_mcp_tool",
                        "args": {
                            "ServerName": "glowworm_newsroom",
                            "ToolName": "open_newsroom",
                            "Arguments": {"article_id": "launch-exec", "voice": "executive"},
                        },
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(mcp_post, {})

            # Chat A receives pinned launch-exec constraints and PreToolUse enforcement
            pin_a = handle_pre_invocation({"conversationId": chat_a, "invocationNum": 1}, memory_dir=mem)
            self.assertIn("injectSteps", pin_a)
            self.assertIn("launch-exec", pin_a["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertIn("executive", pin_a["injectSteps"][0]["systemMessage"]["systemMessage"])

            deny_a = handle_pre_tool_use(
                {
                    "conversationId": chat_a,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "gdocs mutate batch DOC1 --tab 'Source Tab'"},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(deny_a.get("decision"), "deny")

            # 2. Chat B (unrelated coding chat) stays 100% untouched even while Chat A is active
            self.assertEqual(handle_pre_invocation({"conversationId": chat_b, "invocationNum": 1}, memory_dir=mem), {})
            self.assertEqual(
                handle_pre_tool_use(
                    {
                        "conversationId": chat_b,
                        "toolCall": {
                            "name": "run_command",
                            "args": {"CommandLine": "gdocs mutate batch DOC1 --tab 'Source Tab'"},
                        },
                    },
                    memory_dir=mem,
                ),
                {"decision": "allow"},
            )
            # Running unit tests in Chat B must NOT accidentally bind Chat B
            handle_post_tool_use(
                {
                    "conversationId": chat_b,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "python3 -m unittest discover -s tests"},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(handle_pre_invocation({"conversationId": chat_b, "invocationNum": 2}, memory_dir=mem), {})

            # 3. Chat C enters a different article in parallel via CLI -> independent article & voice
            handle_post_tool_use(
                {
                    "conversationId": chat_c,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "./bin/glowworm newsroom enter --article tech-guide --voice technical"},
                    },
                },
                memory_dir=mem,
            )
            pin_c = handle_pre_invocation({"conversationId": chat_c, "invocationNum": 1}, memory_dir=mem)
            self.assertIn("injectSteps", pin_c)
            msg_c = pin_c["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("tech-guide", msg_c)
            self.assertIn("technical", msg_c)

            # 4. Chat A leaves via CLI -> Chat A unbound, Chat C remains active
            handle_post_tool_use(
                {
                    "conversationId": chat_a,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "./bin/glowworm newsroom leave"},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(handle_pre_invocation({"conversationId": chat_a, "invocationNum": 1}, memory_dir=mem), {})
            self.assertIn(
                "injectSteps",
                handle_pre_invocation({"conversationId": chat_c, "invocationNum": 8}, memory_dir=mem),
            )

            # 5. Chat C leaves via natural-language prompt -> unbound immediately
            self.assertEqual(
                handle_pre_invocation(
                    {
                        "conversationId": chat_c,
                        "invocationNum": 1,
                        "lastUserInput": "Please leave the Glowworm Newsroom now.",
                    },
                    memory_dir=mem,
                ),
                {},
            )
            self.assertEqual(handle_pre_invocation({"conversationId": chat_c, "invocationNum": 1}, memory_dir=mem), {})

    def test_fresh_open_newsroom_never_bleeds_previous_global_article_and_binds_auto_init(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            chat_fresh = "conv-fresh-article-g"
            self.addCleanup(self._cleanup_conv_state, chat_fresh, mem)

            # Previous article left active in global .newsroom_session.json (e.g. smart-robots-article-e)
            self._setup_active_session(mem, article_id="smart-robots-article-e", voice="executive")

            # 1. Fresh chat calls open_newsroom({"fresh": true}) -> MUST NOT inject smart-robots-article-e!
            handle_post_tool_use(
                {
                    "conversationId": chat_fresh,
                    "toolCall": {
                        "name": "call_mcp_tool",
                        "args": {
                            "ServerName": "glowworm_newsroom",
                            "ToolName": "open_newsroom",
                            "Arguments": {"fresh": True},
                        },
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(
                handle_pre_invocation({"conversationId": chat_fresh, "invocationNum": 1}, memory_dir=mem),
                {},
            )
            # PreToolUse gdocs safety is already active even before an article_id is assigned
            denied = handle_pre_tool_use(
                {
                    "conversationId": chat_fresh,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "gdocs mutate batch DOC1 --tab 'Draft A'"},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(denied.get("decision"), "deny")

            # 2. intake gdocs --auto-init creates smart-robots-article-g.cuts.json -> auto-binds article-g
            ledger_g, _ = init_ledger(
                "smart-robots-article-g",
                base_voice=BaseVoiceConfig(voice="executive"),
                memory_dir=mem,
            )
            save_ledger(ledger_g, memory_dir=mem)
            handle_post_tool_use(
                {
                    "conversationId": chat_fresh,
                    "toolCall": {
                        "name": "run_command",
                        "args": {
                            "CommandLine": "python3 bin/glowworm intake gdocs --doc-json /tmp/doc.json --auto-init --voice executive --unique"
                        },
                    },
                },
                memory_dir=mem,
            )
            pin_g = handle_pre_invocation({"conversationId": chat_fresh, "invocationNum": 1}, memory_dir=mem)
            self.assertIn("injectSteps", pin_g)
            msg_g = pin_g["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("smart-robots-article-g", msg_g)
            self.assertNotIn("smart-robots-article-e", msg_g)

            # 3. cuts add-batch <article-id> also binds article_id explicitly (ignoring --schema)
            handle_post_tool_use(
                {
                    "conversationId": chat_fresh,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "python3 bin/glowworm cuts add-batch --schema"},
                    },
                },
                memory_dir=mem,
            )
            pin_still_g = handle_pre_invocation({"conversationId": chat_fresh, "invocationNum": 8}, memory_dir=mem)
            self.assertIn("smart-robots-article-g", pin_still_g["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_stop_yields_on_swarm_or_fully_idle_false_and_pre_invocation_tracks_live_station(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            conv_id = "conv-swarm-station"
            self.addCleanup(self._cleanup_conv_state, conv_id, mem)
            self._setup_active_session(mem, article_id="swarm-demo", conversation_id=conv_id)

            # Station 1: Wire Desk right after ledger init
            pin1 = handle_pre_invocation({"conversationId": conv_id, "invocationNum": 1}, memory_dir=mem)
            self.assertIn("01 // WIRE DESK", pin1["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Station 2: Failing draft written -> Drafting Desk
            draft_file = mem / "draft.md"
            draft_file.write_text(FAILING_DRAFT, encoding="utf-8")
            handle_post_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {"name": "write_file", "args": {"Path": str(draft_file)}},
                },
                memory_dir=mem,
            )
            pin2 = handle_pre_invocation({"conversationId": conv_id, "invocationNum": 2}, memory_dir=mem)
            self.assertIn("02 // DRAFTING DESK", pin2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Station 3: Passing draft written -> Copy Desk
            draft_file.write_text(PASSING_EXECUTIVE_DRAFT, encoding="utf-8")
            handle_post_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {"name": "write_file", "args": {"Path": str(draft_file)}},
                },
                memory_dir=mem,
            )
            pin3 = handle_pre_invocation({"conversationId": conv_id, "invocationNum": 3}, memory_dir=mem)
            self.assertIn("03 // COPY DESK", pin3["injectSteps"][0]["systemMessage"]["systemMessage"])

            # fullyIdle=False -> Stop hook MUST yield cleanly
            self.assertEqual(
                handle_stop(
                    {
                        "conversationId": conv_id,
                        "terminationReason": "NO_TOOL_CALL",
                        "continuationActive": False,
                        "fullyIdle": False,
                    },
                    memory_dir=mem,
                ),
                {"decision": "stop"},
            )

            # Launching a Blind Critic swarm worker marks Stage 2 in-flight -> Stop yields even if fullyIdle=True!
            handle_post_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {"name": "swarm", "args": {"action": "add", "name": "tech-critic-r1"}},
                },
                memory_dir=mem,
            )
            self.assertEqual(
                handle_stop(
                    {
                        "conversationId": conv_id,
                        "terminationReason": "NO_TOOL_CALL",
                        "continuationActive": False,
                        "fullyIdle": True,
                    },
                    memory_dir=mem,
                ),
                {"decision": "stop"},
            )

            # After critic grade runs and records a non-passing Round 1 -> Station 4 & Stop resumes enforcing
            sha = compute_draft_sha256(PASSING_EXECUTIVE_DRAFT)
            hist = CriticHistory.new("swarm-demo")
            hist.rounds.append(
                CriticRound(
                    iteration=1,
                    recorded_at="2026-12-06T20:00:00Z",
                    draft_sha256=sha,
                    builder_model="gemini-4-neon",
                    critic_model="claude-opus-5.5",
                    cross_family=True,
                    lint_passed=True,
                    trust_score={"score": 96, "grade": "A", "passed": True},
                    writing_score={"score": 82, "grade": "B-", "passed": False},
                    publish_ready=False,
                    escalate_to_human=False,
                )
            )
            save_critic_history(hist, memory_dir=mem)
            handle_post_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "python3 bin/glowworm critic grade draft.md --cuts swarm-demo"},
                    },
                },
                memory_dir=mem,
            )
            pin4 = handle_pre_invocation({"conversationId": conv_id, "invocationNum": 4}, memory_dir=mem)
            self.assertIn("04 // BLIND CRITIC BOOTH", pin4["injectSteps"][0]["systemMessage"]["systemMessage"])
            stop_after_r1 = handle_stop(
                {"conversationId": conv_id, "terminationReason": "NO_TOOL_CALL", "continuationActive": False},
                memory_dir=mem,
            )
            self.assertEqual(stop_after_r1.get("decision"), "continue")

            # Passing Round 2 -> Station 5 (THE PRESS) & Publish-ready banner
            hist.rounds.append(
                CriticRound(
                    iteration=2,
                    recorded_at="2026-12-06T20:05:00Z",
                    draft_sha256=sha,
                    builder_model="gemini-4-neon",
                    critic_model="claude-opus-5.5",
                    cross_family=True,
                    lint_passed=True,
                    trust_score={"score": 100, "grade": "A+", "passed": True},
                    writing_score={"score": 92, "grade": "A-", "passed": True},
                    publish_ready=True,
                    escalate_to_human=False,
                )
            )
            save_critic_history(hist, memory_dir=mem)
            pin5 = handle_pre_invocation({"conversationId": conv_id, "invocationNum": 5}, memory_dir=mem)
            msg5 = pin5["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("05 // THE PRESS", msg5)
            self.assertIn("Publish-ready", msg5)

    def test_pre_invocation_pins_constraints_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            conv_id = "conv-pre-inv"
            self.addCleanup(self._cleanup_conv_state, conv_id, mem)
            self._setup_active_session(mem, conversation_id=conv_id)

            res1 = handle_pre_invocation({"conversationId": conv_id, "invocationNum": 1}, memory_dir=mem)
            self.assertIn("injectSteps", res1)
            msg = res1["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("subharness-demo", msg)
            self.assertIn("SecretPartnerCorp", msg)
            self.assertIn("governed orchestration", msg)

            # Invocation 2 with unchanged state -> deduplicated ({})
            res2 = handle_pre_invocation({"conversationId": conv_id, "invocationNum": 2}, memory_dir=mem)
            self.assertEqual(res2, {})

            # Invocation 8 -> periodic re-injection
            res8 = handle_pre_invocation({"conversationId": conv_id, "invocationNum": 8}, memory_dir=mem)
            self.assertIn("injectSteps", res8)

    def test_pre_tool_use_blocks_unsafe_gdocs_tab_and_allows_glowworm_tab(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            conv_id = "conv-gdocs"
            self._setup_active_session(mem, conversation_id=conv_id)

            denied = handle_pre_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "gdocs mutate batch DOC123 --tab 'PRD Draft 1'"},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(denied.get("decision"), "deny")
            self.assertIn("(glowworm)", denied.get("reason", ""))

            allowed_glowworm = handle_pre_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "gdocs mutate batch DOC123 --tab 'PRD Draft 1 (glowworm)'"},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(allowed_glowworm, {"decision": "allow"})

            allowed_tab_id = handle_pre_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "gdocs mutate batch DOC123 --tab t.jbnym65e9he8"},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(allowed_tab_id, {"decision": "allow"})

            # Inline shell variable assigned to a valid tab ID or (glowworm) title -> allow
            allowed_inline_var = handle_pre_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": 'TAB_ID="t.jfbok7l3bfjz"; gdocs mutate batch DOC123 --tab "$TAB_ID"'},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(allowed_inline_var, {"decision": "allow"})

            # Inline shell variable assigned to an unsafe source tab -> still deny
            denied_inline_var = handle_pre_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": 'TAB_NAME="Tab 1"; gdocs mutate batch DOC123 --tab "$TAB_NAME"'},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(denied_inline_var.get("decision"), "deny")

            # Unresolved shell variable -> deny with helpful literal-tab hint
            denied_unresolved_var = handle_pre_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": 'gdocs mutate batch DOC123 --tab "$UNKNOWN_TAB"'},
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(denied_unresolved_var.get("decision"), "deny")
            self.assertIn("literal tab ID", denied_unresolved_var.get("reason", ""))

    def test_pre_tool_use_blocks_prohibition_cuts_and_privacy_leaks_on_drafts_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            conv_id = "conv-cuts"
            self._setup_active_session(mem, conversation_id=conv_id)

            # Prohibition cut hit in draft write -> deny
            denied_cut = handle_pre_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "write_file",
                        "args": {
                            "Path": str(mem / "draft.md"),
                            "Content": "# Launch\n\nWe partnered with SecretPartnerCorp today.\n",
                        },
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(denied_cut.get("decision"), "deny")
            self.assertIn("SecretPartnerCorp", denied_cut.get("reason", ""))

            # Internal corp link in draft edit -> deny
            denied_privacy = handle_pre_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "edit_file",
                        "args": {
                            "Path": str(mem / "draft.md"),
                            "Replacement": "See http://go/internal-doc for details.",
                        },
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(denied_privacy.get("decision"), "deny")
            self.assertIn("INTERNAL_CORP_LINK", denied_privacy.get("reason", ""))

            # Repo docs (README.md) are excluded from draft hooks -> allow
            ignored_readme = handle_pre_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {
                        "name": "write_file",
                        "args": {
                            "Path": str(mem / "README.md"),
                            "Content": "Example mentioning SecretPartnerCorp in docs.",
                        },
                    },
                },
                memory_dir=mem,
            )
            self.assertEqual(ignored_readme, {"decision": "allow"})

    def test_post_tool_use_auto_lint_and_stop_gate_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            conv_id = "conv-stop-gate"
            self.addCleanup(self._cleanup_conv_state, conv_id, mem)
            self._setup_active_session(mem, article_id="stop-demo", conversation_id=conv_id)

            draft_file = mem / "article_draft.md"

            # Before any draft is written, Stop hook allows stopping (no false blocks on Q&A)
            self.assertEqual(
                handle_stop(
                    {"conversationId": conv_id, "terminationReason": "NO_TOOL_CALL", "continuationActive": False},
                    memory_dir=mem,
                ),
                {"decision": "stop"},
            )

            # 1. Write a failing draft -> PostToolUse reports FAIL, Stop hook forces continue
            draft_file.write_text(FAILING_DRAFT, encoding="utf-8")
            post_fail = handle_post_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {"name": "write_file", "args": {"Path": str(draft_file)}},
                },
                memory_dir=mem,
            )
            self.assertIn("overwriteResult", post_fail)
            self.assertIn("Auto-Lint: FAIL", post_fail["overwriteResult"])

            stop_fail = handle_stop(
                {"conversationId": conv_id, "terminationReason": "NO_TOOL_CALL", "continuationActive": False},
                memory_dir=mem,
            )
            self.assertEqual(stop_fail.get("decision"), "continue")
            self.assertIn("Stage 1 Trust Score", stop_fail.get("reason", ""))

            # Loop guard: continuationActive=True must allow stop
            self.assertEqual(
                handle_stop(
                    {"conversationId": conv_id, "terminationReason": "NO_TOOL_CALL", "continuationActive": True},
                    memory_dir=mem,
                ),
                {"decision": "stop"},
            )

            # Non-NO_TOOL_CALL termination must allow stop
            self.assertEqual(
                handle_stop(
                    {"conversationId": conv_id, "terminationReason": "USER_CANCELED", "continuationActive": False},
                    memory_dir=mem,
                ),
                {"decision": "stop"},
            )

            # 2. Write a passing draft (Stage 1 PASS, Stage 2 not yet run) -> Stop asks for Blind Critic
            draft_file.write_text(PASSING_EXECUTIVE_DRAFT, encoding="utf-8")
            post_pass = handle_post_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {"name": "write_file", "args": {"Path": str(draft_file)}},
                },
                memory_dir=mem,
            )
            self.assertIn("Auto-Lint: PASS", post_pass["overwriteResult"])

            stop_needs_critic = handle_stop(
                {"conversationId": conv_id, "terminationReason": "NO_TOOL_CALL", "continuationActive": False},
                memory_dir=mem,
            )
            self.assertEqual(stop_needs_critic.get("decision"), "continue")
            self.assertIn("Stage 2 Blind Critic", stop_needs_critic.get("reason", ""))

            # 3. Record passing Blind Critic round for this exact sha256 -> Stop allows finishing
            sha = compute_draft_sha256(PASSING_EXECUTIVE_DRAFT)
            hist = CriticHistory.new("stop-demo")
            hist.rounds.append(
                CriticRound(
                    iteration=1,
                    recorded_at="2026-12-05T18:00:00Z",
                    draft_sha256=sha,
                    builder_model="gemini-3-pro",
                    critic_model="two-chair",
                    cross_family=True,
                    lint_passed=True,
                    trust_score={"score": 94, "grade": "A", "passed": True},
                    writing_score={"score": 92, "grade": "A-", "passed": True},
                    publish_ready=True,
                    escalate_to_human=False,
                )
            )
            save_critic_history(hist, memory_dir=mem)

            stop_clear = handle_stop(
                {"conversationId": conv_id, "terminationReason": "NO_TOOL_CALL", "continuationActive": False},
                memory_dir=mem,
            )
            self.assertEqual(stop_clear, {"decision": "stop"})

            # Unbinding cleanly deactivates the conversation
            self.assertTrue(unbind_conversation(conv_id, memory_dir=mem))
            self.assertFalse(unbind_conversation(conv_id, memory_dir=mem))

    def test_cli_subprocess_handles_valid_and_malformed_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            self._setup_active_session(mem, conversation_id="conv-cli")

            # Malformed stdin still exits 0 with {"decision": "allow"}
            proc_bad = subprocess.run(
                [sys.executable, str(REPO_ROOT / "bin" / "glowworm"), "hook", "pre-tool-use", "--memory-dir", str(mem)],
                input="{not valid json",
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc_bad.returncode, 0)
            self.assertEqual(json.loads(proc_bad.stdout), {"decision": "allow"})

            # Valid PreToolUse denial over stdin/stdout for bound conversation
            payload = {
                "conversationId": "conv-cli",
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "gdocs mutate replace DOC1 --tab 'Source Tab'"},
                },
            }
            proc_deny = subprocess.run(
                [sys.executable, str(REPO_ROOT / "bin" / "glowworm"), "hook", "pre-tool-use", "--memory-dir", str(mem)],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc_deny.returncode, 0)
            out = json.loads(proc_deny.stdout)
            self.assertEqual(out.get("decision"), "deny")

            # Same call from an unrelated conversationId passes through!
            payload_other = dict(payload, conversationId="conv-unrelated")
            proc_other = subprocess.run(
                [sys.executable, str(REPO_ROOT / "bin" / "glowworm"), "hook", "pre-tool-use", "--memory-dir", str(mem)],
                input=json.dumps(payload_other),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc_other.returncode, 0)
            self.assertEqual(json.loads(proc_other.stdout), {"decision": "allow"})


if __name__ == "__main__":
    unittest.main()
