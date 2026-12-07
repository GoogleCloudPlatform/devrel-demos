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
"""Unit tests for the Glowworm Newsroom virtual workshop, telemetry, and HTML renderer."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

from glowworm.cli import main as cli_main
from glowworm.critic import CriticHistory, CriticRound, save_critic_history
from glowworm.cuts import (
    BaseVoiceConfig,
    add_cut,
    ingest_source,
    init_ledger,
    load_ledger,
    save_ledger,
    transport_source,
)
from glowworm.newsroom import (
    DEFAULT_HQ_ASSET_PATH,
    NewsroomError,
    classify_pacing,
    collect_newsroom_state,
    enter_newsroom,
    leave_newsroom,
    load_hq_asset_base64,
    render_newsroom_html,
)


PASSING_EXECUTIVE_DRAFT = """# Governed Agent Pipelines on Google Cloud

Enterprises already run millions of production workflows across Google Cloud, spanning mission-critical data, security, and developer platforms.

Work now starts with governed orchestration.

Today we are introducing our open verification workshop to connect your models, systems of record, and compliance teams in one repeatable workflow.

We designed this architecture around four core pillars for your teams:

* **Deterministic verification:** Our engine checks 18 structural, privacy, and cadence gates in under 1 second with zero external dependencies.
* **Lifted evidence cuts:** Every metric and quote stays pinned to its verbatim source span with mandatory qualifiers intact.
* **Writer-blind editorial review:** Separate model families evaluate each draft strictly on merit without seeing your drafting history.
* **Metadata-safe publishing:** Teams update Google Docs tabs while preserving unresolved reviewer comments and default styles.

## Moving from ad-hoc edits to repeatable verification

Publishing teams lose days chasing ungrounded metrics and subtle voice drift across stakeholders. Our workshop replaces manual checklists with automated verification:

* **Pin sources before drafting:** Ingest root drafts and research papers so every number traces back to a verified span.
* **Verify cadence and clarity:** Track sentence burstiness, bullet ratio, and reading level before sending drafts to reviewers.
* **Enforce privacy automatically:** Block internal links, accidental email leaks, and API tokens before a draft ever leaves your desk.

## Open multi-model choice without lock-in

Our workflow works across Gemini, Claude, and open models, connecting to your existing repositories and Google Docs in place without migrations:

* **Portable local CLI:** Run 100% locally on Python 3.12 with zero network calls inside the verification engine.
* **Enterprise governance:** Pair Cloud IAM, VPC Service Controls, and immutable audit trails with our plain Data Privacy Guarantee so your customer data stays yours and never trains foundation models without permission.

## Putting this into practice

Your publishing standards should scale without slowing your writers down or weakening enterprise security. Start with a single draft in open preview today and review the documentation to configure your team's verification workflow.
"""


FAILING_DRAFT = """# Draft

This revolutionary game-changer is super epic and totally disruptive!
Contact secret.leak@example.org or visit http://go/internal-secret-doc for details.
TOP_SECRET_BODY_PROSE_DO_NOT_LEAK_INTO_WIDGET
"""


class TestNewsroomAsset(unittest.TestCase):
    def test_hq_pixel_art_asset_exists_and_is_valid_320x180_indexed_png(self) -> None:
        self.assertTrue(
            DEFAULT_HQ_ASSET_PATH.exists(),
            f"Missing HQ pixel-art asset at {DEFAULT_HQ_ASSET_PATH}",
        )
        raw = DEFAULT_HQ_ASSET_PATH.read_bytes()
        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
        # IHDR chunk sits immediately after 8-byte signature (4 len + 4 'IHDR' + 13 data)
        chunk_len, chunk_type = struct.unpack_from(">I4s", raw, 8)
        self.assertEqual(chunk_type, b"IHDR")
        self.assertEqual(chunk_len, 13)
        width, height, bit_depth, color_type = struct.unpack_from(">IIBB", raw, 16)
        self.assertEqual((width, height), (320, 180))
        self.assertEqual(bit_depth, 8)
        self.assertEqual(color_type, 3)  # Lossless palette-indexed PNG

    def test_load_hq_asset_rejects_non_png_or_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "not_a_png.png"
            fake.write_bytes(b"NOT A PNG FILE")
            with self.assertRaises(NewsroomError) as ctx:
                load_hq_asset_base64(fake)
            self.assertEqual(ctx.exception.code, "INVALID_ASSET")

            missing = Path(td) / "missing.png"
            with self.assertRaises(NewsroomError) as ctx_missing:
                load_hq_asset_base64(missing)
            self.assertEqual(ctx_missing.exception.code, "ASSET_NOT_FOUND")


class TestNewsroomTelemetryAndStations(unittest.TestCase):
    def _make_ledger_with_cuts(self, mem_dir: Path, article_id: str = "cloud-launch") -> None:
        ledger, _ = init_ledger(
            article_id,
            base_voice=BaseVoiceConfig(voice="executive"),
            memory_dir=mem_dir,
        )
        ingest_source(
            ledger,
            "doc://brief",
            PASSING_EXECUTIVE_DRAFT,
            role="root_draft",
        )
        add_cut(
            ledger,
            kind="evidence",
            authority="author_directive",
            source_uri="doc://brief",
            excerpt="18 structural, privacy, and cadence gates in under 1 second",
            payload={
                "claim": "Our engine checks 18 structural, privacy, and cadence gates in under 1 second",
                "metric": "18 structural",
                "qualifier": "in under 1 second",
                "required_terms": ["18", "1 second"],
            },
        )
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
        save_ledger(ledger, memory_dir=mem_dir)

    def test_status_empty_memory_dir_is_ready_at_hq_station(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = collect_newsroom_state(memory_dir=Path(td))
            self.assertFalse(state.active)
            self.assertFalse(state.stepped_out)
            self.assertEqual(state.station, 0)
            self.assertEqual(state.trust_display, "Ready")
            self.assertEqual(state.writing_display, "Standby")
            self.assertEqual(state.voice_display, "Executive")
            self.assertEqual(state.facts_display, "0 saved")
            self.assertEqual(state.critic_display, "Not Started")
            self.assertEqual(state.cuts_count, 0)
            self.assertGreaterEqual(state.office_rules_count, 0)
            self.assertEqual(state.voice, "executive")

    def test_enter_with_ledger_only_lands_on_wire_desk_station_1(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            self._make_ledger_with_cuts(mem, "wire-test")
            state, html_path = enter_newsroom(article_id="wire-test", memory_dir=mem)
            self.assertTrue(state.active)
            self.assertFalse(state.stepped_out)
            self.assertEqual(state.station, 1)
            self.assertEqual(state.cuts_count, 2)
            self.assertEqual(state.article_id, "wire-test")
            self.assertTrue(html_path.exists())

    def test_enter_with_failing_draft_lands_on_drafting_desk_station_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td) / "mem"
            mem.mkdir()
            draft = Path(td) / "draft.md"
            draft.write_text(FAILING_DRAFT, encoding="utf-8")
            state, _ = enter_newsroom(draft_path=draft, voice="executive", memory_dir=mem)
            self.assertEqual(state.station, 2)
            self.assertFalse(state.trust_passed)
            self.assertIsNotNone(state.trust_score)
            self.assertLess(state.trust_score, 87)
            self.assertGreater(state.issue_count, 0)

    def test_enter_with_passing_draft_lands_on_copy_desk_station_3(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td) / "mem"
            mem.mkdir()
            draft = Path(td) / "pass.md"
            draft.write_text(PASSING_EXECUTIVE_DRAFT, encoding="utf-8")
            state, _ = enter_newsroom(draft_path=draft, voice="executive", memory_dir=mem)
            self.assertEqual(state.station, 3)
            self.assertTrue(state.trust_passed)
            self.assertIsNotNone(state.trust_score)
            self.assertGreaterEqual(state.trust_score, 87)
            self.assertIn("/", state.trust_display)
            self.assertEqual(state.critic_display, "Next Up")
            self.assertIsNotNone(state.burstiness_cv)

    def test_critic_history_maps_to_station_4_or_station_5(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            self._make_ledger_with_cuts(mem, "critic-flow")

            # Round 1: not yet publish_ready -> Station 4 (Blind Critic Booth)
            hist = CriticHistory.new("critic-flow")
            hist.rounds.append(
                CriticRound(
                    iteration=1,
                    recorded_at="2026-12-02T10:00:00Z",
                    draft_sha256="a" * 64,
                    builder_model="gemini-3-pro",
                    critic_model="claude-opus-4-6",
                    cross_family=True,
                    lint_passed=True,
                    trust_score={"score": 94, "grade": "A", "passed": True},
                    writing_score={"score": 81, "grade": "B-", "passed": False},
                    publish_ready=False,
                    escalate_to_human=False,
                    blocking_findings=[{"gate": "opening_hook", "reason": "Tighten lead"}],
                    summary="Needs tighter opening hook.",
                )
            )
            save_critic_history(hist, memory_dir=mem)

            s4, _ = enter_newsroom(article_id="critic-flow", memory_dir=mem)
            self.assertEqual(s4.station, 4)
            self.assertEqual(s4.writing_display, "81 / B-")
            self.assertEqual(s4.critic_display, "Round 1")

            # Escalated round -> "Needs You" and plain-English dispatch (no robot jargon!)
            hist.rounds.append(
                CriticRound(
                    iteration=2,
                    recorded_at="2026-12-02T10:08:00Z",
                    draft_sha256="c" * 64,
                    builder_model="gemini-3-pro",
                    critic_model="claude-opus-4-6",
                    cross_family=True,
                    lint_passed=True,
                    trust_score={"score": 97, "grade": "A+", "passed": True},
                    writing_score={"score": 80, "grade": "B-", "passed": False},
                    publish_ready=False,
                    escalate_to_human=True,
                    blocking_findings=[{"gate": "opening_hook", "reason": "Still needs proof"}],
                    summary="Paused for author call.",
                )
            )
            save_critic_history(hist, memory_dir=mem)
            s4_esc, _ = enter_newsroom(article_id="critic-flow", memory_dir=mem)
            self.assertEqual(s4_esc.station, 4)
            self.assertEqual(s4_esc.critic_display, "Needs You")
            self.assertIn("Paused for your call", s4_esc.dispatch_note)
            self.assertNotIn("circuit breaker", s4_esc.dispatch_note.lower())
            self.assertNotIn("the human author", s4_esc.dispatch_note.lower())

            # Round 3: publish_ready=True -> Station 5 (The Press)
            hist.rounds.append(
                CriticRound(
                    iteration=3,
                    recorded_at="2026-12-02T10:15:00Z",
                    draft_sha256="b" * 64,
                    builder_model="gemini-3-pro",
                    critic_model="claude-opus-4-6",
                    cross_family=True,
                    lint_passed=True,
                    trust_score={"score": 96, "grade": "A", "passed": True},
                    writing_score={"score": 93, "grade": "A", "passed": True},
                    publish_ready=True,
                    escalate_to_human=False,
                    blocking_findings=[],
                    summary="Ready to ship.",
                )
            )
            save_critic_history(hist, memory_dir=mem)

            s5, _ = enter_newsroom(article_id="critic-flow", memory_dir=mem)
            self.assertEqual(s5.station, 5)
            self.assertEqual(s5.writing_display, "93 / A")
            self.assertEqual(s5.critic_display, "Approved")
            self.assertTrue(s5.publish_ready)

            # Live failing --draft MUST override stale publish_ready and return to Station 2 (Drafting Desk)
            bad_draft = Path(td) / "edited_failing.md"
            bad_draft.write_text(FAILING_DRAFT, encoding="utf-8")
            s2_override, _ = enter_newsroom(
                article_id="critic-flow",
                draft_path=bad_draft,
                memory_dir=mem,
            )
            self.assertEqual(s2_override.station, 2)
            self.assertFalse(s2_override.publish_ready)
            self.assertIsNone(s2_override.writing_passed)
            self.assertEqual(s2_override.writing_display, "Stale")
            self.assertEqual(s2_override.critic_display, "Fix Trust")

            # Live edited passing --draft with different SHA returns to Station 3 (Copy Desk) for fresh grading
            new_good = Path(td) / "edited_passing.md"
            new_good.write_text(PASSING_EXECUTIVE_DRAFT, encoding="utf-8")
            s3_override, _ = enter_newsroom(
                article_id="critic-flow",
                draft_path=new_good,
                memory_dir=mem,
            )
            self.assertEqual(s3_override.station, 3)
            self.assertFalse(s3_override.publish_ready)
            self.assertIsNone(s3_override.writing_passed)
            self.assertEqual(s3_override.writing_display, "Stale")
            self.assertEqual(s3_override.critic_display, "Re-check")

    def test_pacing_classification_and_dashboard_scorecard_styling(self) -> None:
        # 1. Plain-English pacing helper across executive (0.28), technical (0.34), blend (0.31)
        self.assertEqual(classify_pacing(None, voice="executive", stepped_out=False), (None, "AIM 0.28+"))
        self.assertEqual(classify_pacing(None, voice="technical", stepped_out=False), (None, "AIM 0.34+"))
        self.assertEqual(classify_pacing(None, voice="blend", stepped_out=False), (None, "AIM 0.31+"))
        self.assertEqual(classify_pacing(None, voice="technical", stepped_out=True), (None, "SAVED"))
        self.assertEqual(classify_pacing(0.21, voice="executive", stepped_out=False), ("flat", "FLAT 0.21"))
        self.assertEqual(classify_pacing(0.30, voice="executive", stepped_out=False), ("good", "GOOD 0.30"))
        self.assertEqual(classify_pacing(0.39, voice="executive", stepped_out=False), ("good", "GOOD 0.39"))
        self.assertEqual(classify_pacing(0.40, voice="executive", stepped_out=False), ("great", "GREAT 0.40"))
        self.assertEqual(classify_pacing(0.52, voice="executive", stepped_out=False), ("great", "GREAT 0.52"))
        self.assertEqual(classify_pacing(0.31, voice="technical", stepped_out=False), ("flat", "FLAT 0.31"))
        self.assertEqual(classify_pacing(0.34, voice="technical", stepped_out=False), ("good", "GOOD 0.34"))
        self.assertEqual(classify_pacing(0.45, voice="technical", stepped_out=False), ("good", "GOOD 0.45"))
        self.assertEqual(classify_pacing(0.46, voice="technical", stepped_out=False), ("great", "GREAT 0.46"))
        self.assertEqual(classify_pacing(0.30, voice="blend", stepped_out=False), ("flat", "FLAT 0.30"))
        self.assertEqual(classify_pacing(0.31, voice="blend", stepped_out=False), ("good", "GOOD 0.31"))
        self.assertEqual(classify_pacing(0.43, voice="blend", stepped_out=False), ("great", "GREAT 0.43"))

        # 2. Rendered HTML uses 5 plain-English tiles (Trust (B+), Writing (B+), Voice, Facts, Review)
        #    + opaque RGBA corner plaques + WCAG AA light/dark theme tokens
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            state = collect_newsroom_state(memory_dir=mem, voice="technical")
            self.assertEqual(state.voice_display, "Technical")
            self.assertEqual(state.facts_display, "0 saved")
            html = render_newsroom_html(state)
            self.assertIn("Trust (B+)", html)
            self.assertIn("Writing (B+)", html)
            self.assertIn(">Voice<", html)
            self.assertIn(">Facts<", html)
            self.assertIn(">Review<", html)
            # Zero internal jargon or cryptic decimals on the tile faces
            self.assertNotIn(">Burst CV<", html)
            self.assertNotIn(">Pacing<", html)
            self.assertNotIn(">Cuts<", html)
            self.assertNotIn(">Critic<", html)
            self.assertNotIn("PINNED", html)
            self.assertNotIn("CROSS-FAM", html)
            self.assertNotIn("OFF DUTY", html)
            self.assertNotIn("AIM 0.28+", html)
            self.assertNotIn("burstiness CV", html)
            # Corner plaques must use valid opaque RGBA (never unsupported Tailwind /92)
            self.assertNotIn("/92", html)
            self.assertIn("rgba(252, 246, 227, 0.94)", html)
            self.assertIn("rgba(30, 92, 74, 0.95)", html)
            # Dynamic scorecard wiring & WCAG AA tokens
            self.assertIn('id="trustTile"', html)
            self.assertIn('id="writingTile"', html)
            self.assertIn('id="voiceTile"', html)
            self.assertIn('id="mVoice"', html)
            self.assertIn('id="mFacts"', html)
            self.assertIn('id="mReview"', html)
            self.assertIn("applyGateTone(", html)
            self.assertIn("--gw-fail:", html)
            self.assertIn("--gw-warn:", html)
            self.assertIn("text-[var(--gw-fail)]", html)

    def test_plain_english_conflicts_blend_voice_and_station_copy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            # Blend voice display
            blend_state = collect_newsroom_state(memory_dir=mem, voice="blend")
            self.assertEqual(blend_state.voice_display, "50/50 Blend")

            # Singular conflict (2 active facts + 1 stale fact via edited reference)
            self._make_ledger_with_cuts(mem, "conflict-test")
            ledger = load_ledger("conflict-test", memory_dir=mem)
            ingest_source(ledger, "doc://addendum", "Fresh addendum metric: 99.9% uptime SLA.", role="reference")
            add_cut(
                ledger,
                kind="evidence",
                authority="author_directive",
                source_uri="doc://addendum",
                excerpt="99.9% uptime SLA",
                payload={"claim": "99.9% uptime SLA", "required_terms": ["99.9%"]},
            )
            # Edit doc://addendum so only that 1 cut becomes stale while doc://brief's 2 cuts stay active
            transport_source(ledger, "doc://addendum", "Updated addendum metric: 99.95% uptime SLA.")
            save_ledger(ledger, memory_dir=mem)

            s_one = collect_newsroom_state(article_id="conflict-test", memory_dir=mem)
            self.assertEqual(s_one.facts_display, "1 conflict")
            self.assertEqual(s_one.cuts_count, 2)
            self.assertIn("2 saved facts from your sources, plus 1 conflict to resolve before drafting.", s_one.dispatch_note)
            self.assertNotIn("1 conflict from your sources", s_one.dispatch_note)

            # Plural conflicts (edit both anchored excerpts in doc://brief too -> all 3 cuts stale, 0 active)
            edited_brief = PASSING_EXECUTIVE_DRAFT.replace("in under 1 second", "in under 2 seconds").replace(
                "enterprise security", "cloud governance"
            )
            transport_source(ledger, "doc://brief", edited_brief)
            save_ledger(ledger, memory_dir=mem)
            s_three = collect_newsroom_state(article_id="conflict-test", memory_dir=mem)
            self.assertEqual(s_three.facts_display, "3 conflicts")
            self.assertEqual(s_three.cuts_count, 0)
            self.assertIn("3 fact conflicts to resolve before drafting.", s_three.dispatch_note)

            # Rendered HTML station copy uses plain English (no internal jargon)
            html = render_newsroom_html(s_three)
            for jargon in ("cuts ledger", "Sealed CriticPacket", "pin sources", "Your ledger is saved"):
                self.assertNotIn(jargon, html)
            # Re-entering interactively from a leave snapshot normalizes Paused/Saved labels
            self.assertIn("initialState.critic_display === 'Paused'", html)


class TestNewsroomSessionAndSecurity(unittest.TestCase):
    def test_enter_leave_reenter_preserves_ledger_and_remembers_article(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            ledger, ledger_path = init_ledger("my-post", memory_dir=mem)
            before_bytes = ledger_path.read_bytes()

            entered, out_html = enter_newsroom(article_id="my-post", memory_dir=mem)
            self.assertTrue(entered.active)
            self.assertFalse(entered.stepped_out)
            self.assertTrue((mem / ".newsroom_session.json").exists())

            # Leave without passing article_id explicitly -> remembers 'my-post'
            left, left_html = leave_newsroom(memory_dir=mem)
            self.assertFalse(left.active)
            self.assertTrue(left.stepped_out)
            self.assertEqual(left.station, 0)
            self.assertEqual(left.critic_display, "Paused")
            self.assertEqual(left.article_id, "my-post")
            self.assertIsNotNone(left.left_at)
            # Ledger untouched!
            self.assertEqual(ledger_path.read_bytes(), before_bytes)
            html_text = left_html.read_text(encoding="utf-8")
            self.assertIn("STEPPED OUT", html_text)
            self.assertIn("NOTES SAVED", html_text)

            # Re-enter cleanly
            reentered, _ = enter_newsroom(article_id="my-post", memory_dir=mem)
            self.assertTrue(reentered.active)
            self.assertFalse(reentered.stepped_out)
            self.assertEqual(out_html.parent, left_html.parent)

    def test_fresh_entry_starts_clean_at_hq_and_preserves_prior_ledgers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            _, ledger_path = init_ledger("prior-post", base_voice=BaseVoiceConfig(voice="technical"), memory_dir=mem)
            before_bytes = ledger_path.read_bytes()
            hist = CriticHistory.new("prior-post")
            hist.rounds.append(
                CriticRound(
                    iteration=1,
                    recorded_at="2026-12-03T10:00:00Z",
                    draft_sha256="d" * 64,
                    builder_model="gemini-4",
                    critic_model="claude-opus",
                    cross_family=True,
                    lint_passed=True,
                    trust_score={"score": 96, "grade": "A", "passed": True},
                    writing_score={"score": 82, "grade": "B-", "passed": False},
                    publish_ready=False,
                    escalate_to_human=False,
                    blocking_findings=[],
                    summary="Prior round.",
                )
            )
            critic_path = save_critic_history(hist, memory_dir=mem)
            before_critic_bytes = critic_path.read_bytes()

            # Prior session is active on 'prior-post' (Station 4, technical voice)
            prev, _ = enter_newsroom(article_id="prior-post", memory_dir=mem)
            self.assertEqual(prev.article_id, "prior-post")
            self.assertEqual(prev.station, 4)
            self.assertEqual(prev.voice, "technical")

            # Fresh entry opens clean at Station 0 (HQ) without touching prior ledgers or critic history
            fresh_state, _ = enter_newsroom(fresh=True, memory_dir=mem)
            self.assertTrue(fresh_state.active)
            self.assertFalse(fresh_state.stepped_out)
            self.assertEqual(fresh_state.station, 0)
            self.assertIsNone(fresh_state.article_id)
            self.assertEqual(fresh_state.voice, "executive")
            self.assertEqual(fresh_state.cuts_count, 0)
            self.assertEqual(fresh_state.critic_round, 0)
            self.assertIn("Drop a document", fresh_state.dispatch_note)
            self.assertIn("voice", fresh_state.dispatch_note.lower())
            self.assertIn("Glowworm tab", fresh_state.dispatch_note)
            self.assertEqual(ledger_path.read_bytes(), before_bytes)
            self.assertEqual(critic_path.read_bytes(), before_critic_bytes)

            # Subsequent status check reflects the reset session cleanly
            after_reset = collect_newsroom_state(memory_dir=mem)
            self.assertIsNone(after_reset.article_id)
            self.assertEqual(after_reset.station, 0)

            # Explicit voice still works alongside fresh=True
            fresh_tech, _ = enter_newsroom(fresh=True, voice="technical", memory_dir=mem)
            self.assertIsNone(fresh_tech.article_id)
            self.assertEqual(fresh_tech.voice, "technical")
            self.assertEqual(fresh_tech.station, 0)

            # fresh=True with standalone --draft ignores prior session and evaluates cleanly
            draft = Path(td) / "standalone.md"
            draft.write_text(PASSING_EXECUTIVE_DRAFT, encoding="utf-8")
            fresh_draft, _ = enter_newsroom(fresh=True, draft_path=draft, memory_dir=mem)
            self.assertIsNone(fresh_draft.article_id)
            self.assertEqual(fresh_draft.station, 3)
            self.assertTrue(fresh_draft.trust_passed)
            self.assertEqual(fresh_draft.critic_round, 0)

            # Combining fresh=True with article_id raises CONFLICTING_ARGS
            with self.assertRaises(NewsroomError) as ctx:
                enter_newsroom(fresh=True, article_id="prior-post", memory_dir=mem)
            self.assertEqual(ctx.exception.code, "CONFLICTING_ARGS")

    def test_xss_script_breakout_and_unsafe_dom_sinks_prevented(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            evil = '</script><script>alert("xss")</script><img src=x onerror=alert(1)> & "\''
            state = collect_newsroom_state(memory_dir=mem)
            state.dispatch_note = evil
            html = render_newsroom_html(state)

            # 1. Exact HQ asset embedded as lossless PNG data URI
            expected_b64 = base64.b64encode(DEFAULT_HQ_ASSET_PATH.read_bytes()).decode("ascii")
            self.assertIn(f"data:image/png;base64,{expected_b64}", html)

            # 2. Zero raw </script> breakout inside the JSON payload block
            match = re.search(
                r'<script id="newsroom-state" type="application/json">(.*?)</script>',
                html,
                re.DOTALL,
            )
            self.assertIsNotNone(match, "Missing JSON state script block")
            raw_json = match.group(1)
            self.assertNotIn("</script>", raw_json.lower())
            self.assertNotIn("<script>", raw_json.lower())
            parsed = json.loads(raw_json)
            self.assertEqual(parsed["dispatch_note"], evil)

            # 3. Zero unsafe DOM sinks or browser storage/popups anywhere in template HTML/JS
            html_without_json_data = html[: match.start()] + html[match.end() :]
            for forbidden in (
                "innerHTML",
                "outerHTML",
                "document.write",
                "insertAdjacentHTML",
                "eval(",
                "alert(",
                "confirm(",
                "prompt(",
                "localStorage",
                "sessionStorage",
            ):
                self.assertNotIn(
                    forbidden,
                    html_without_json_data,
                    f"Forbidden unsafe construct '{forbidden}' found in HTML/JS template",
                )

            # 4. Accessibility, reduced-motion resume, modifier-key guard, and dynamic CV beat toggle
            self.assertIn("prefers-reduced-motion", html)
            self.assertIn('role="tablist"', html)
            self.assertIn('aria-live="polite"', html)
            self.assertIn("aspect-[16/9]", html)
            self.assertIn("Number.isFinite(initialState.burstiness_cv)", html)
            self.assertIn("e.metaKey || e.ctrlKey || e.altKey", html)
            self.assertIn("stationCommand(", html)

    def test_html_never_leaks_host_paths_or_raw_draft_prose(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td) / "mem"
            mem.mkdir()
            draft = Path(td) / "secret_draft.md"
            draft.write_text(FAILING_DRAFT, encoding="utf-8")
            _, html_path = enter_newsroom(draft_path=draft, memory_dir=mem)
            html = html_path.read_text(encoding="utf-8")

            self.assertNotIn("TOP_SECRET_BODY_PROSE_DO_NOT_LEAK_INTO_WIDGET", html)
            self.assertNotIn("secret.leak@example.org", html)
            self.assertNotIn(str(Path(td).resolve()), html)
            self.assertNotIn("/Users/", html)

    def test_path_traversal_article_id_and_symlink_session_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td) / "mem"
            mem.mkdir()
            for bad_id in ("../escape", "foo/bar", "..", "a\\b", "bad id with spaces"):
                with self.assertRaises(NewsroomError) as ctx:
                    enter_newsroom(article_id=bad_id, memory_dir=mem)
                self.assertEqual(ctx.exception.code, "INVALID_ARTICLE_ID")

            # Symlink escape check for .newsroom_session.json (both normal and fresh=True)
            outside = Path(td) / "outside_target.json"
            outside.write_text("KEEP_INTACT", encoding="utf-8")
            (mem / ".newsroom_session.json").symlink_to(outside)
            with self.assertRaises(NewsroomError) as ctx_sym:
                enter_newsroom(memory_dir=mem)
            self.assertEqual(ctx_sym.exception.code, "UNSAFE_SESSION_PATH")
            with self.assertRaises(NewsroomError) as ctx_sym_fresh:
                enter_newsroom(fresh=True, memory_dir=mem)
            self.assertEqual(ctx_sym_fresh.exception.code, "UNSAFE_SESSION_PATH")
            self.assertEqual(outside.read_text(encoding="utf-8"), "KEEP_INTACT")
            (mem / ".newsroom_session.json").unlink()

            # Symlink escape check for --out HTML and default newsroom_view.html
            outside_html = Path(td) / "outside_page.html"
            outside_html.write_text("KEEP_HTML", encoding="utf-8")
            bad_out = Path(td) / "link_out.html"
            bad_out.symlink_to(outside_html)
            with self.assertRaises(NewsroomError) as ctx_out:
                enter_newsroom(memory_dir=mem, out_path=bad_out)
            self.assertEqual(ctx_out.exception.code, "UNSAFE_OUT_PATH")
            self.assertEqual(outside_html.read_text(encoding="utf-8"), "KEEP_HTML")

            (mem / "newsroom_view.html").symlink_to(outside_html)
            with self.assertRaises(NewsroomError) as ctx_def_out:
                leave_newsroom(memory_dir=mem)
            self.assertEqual(ctx_def_out.exception.code, "UNSAFE_OUT_PATH")
            self.assertEqual(outside_html.read_text(encoding="utf-8"), "KEEP_HTML")
            (mem / "newsroom_view.html").unlink()

            # Symlinked ledger escaping memory_dir must convert CutValidationError -> NewsroomError
            outside_ledger = Path(td) / "outside.cuts.json"
            outside_ledger.write_text("{}", encoding="utf-8")
            (mem / "symlink-art.cuts.json").symlink_to(outside_ledger)
            with self.assertRaises(NewsroomError) as ctx_led:
                enter_newsroom(article_id="symlink-art", memory_dir=mem)
            self.assertEqual(ctx_led.exception.code, "INVALID_ARTICLE_ID")


class TestNewsroomCLI(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            code = cli_main(argv)
        return code, out_buf.getvalue(), err_buf.getvalue()

    def test_cli_enter_status_leave_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td) / "mem"
            mem.mkdir()
            out_html = Path(td) / "newsroom.html"
            draft = Path(td) / "article.md"
            draft.write_text(PASSING_EXECUTIVE_DRAFT, encoding="utf-8")

            # 1. Enter with --draft, --out, --json
            code, stdout, _ = self._run_cli(
                [
                    "newsroom",
                    "enter",
                    "--draft",
                    str(draft),
                    "--voice",
                    "executive",
                    "--memory-dir",
                    str(mem),
                    "--out",
                    str(out_html),
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            payload = json.loads(stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["action"], "enter")
            self.assertTrue(payload["state"]["active"])
            self.assertEqual(payload["state"]["station"], 3)
            self.assertTrue(out_html.exists())

            # 2. Status (human readable)
            code_st, stdout_st, _ = self._run_cli(["newsroom", "status", "--memory-dir", str(mem)])
            self.assertEqual(code_st, 0)
            self.assertIn("Glowworm Newsroom", stdout_st)
            self.assertIn("IN NEWSROOM", stdout_st)
            self.assertIn("Voice:", stdout_st)
            self.assertIn("Facts:", stdout_st)
            self.assertIn("Trust (B+):", stdout_st)
            self.assertIn("Writing (B+):", stdout_st)
            self.assertIn("Review:", stdout_st)
            self.assertIn("Pacing:", stdout_st)

            # 3. Leave with --out, --json
            code_lv, stdout_lv, _ = self._run_cli(
                [
                    "newsroom",
                    "leave",
                    "--memory-dir",
                    str(mem),
                    "--out",
                    str(out_html),
                    "--json",
                ]
            )
            self.assertEqual(code_lv, 0)
            leave_payload = json.loads(stdout_lv)
            self.assertTrue(leave_payload["ok"])
            self.assertEqual(leave_payload["action"], "leave")
            self.assertFalse(leave_payload["state"]["active"])
            self.assertTrue(leave_payload["state"]["stepped_out"])
            self.assertEqual(leave_payload["state"]["station"], 0)

    def test_cli_rejects_bad_article_id_and_missing_draft(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            code, stdout, _ = self._run_cli(
                ["newsroom", "enter", "--article", "../evil", "--memory-dir", td, "--json"]
            )
            self.assertEqual(code, 2)
            payload = json.loads(stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error_code"], "INVALID_ARTICLE_ID")

            code2, stdout2, _ = self._run_cli(
                ["newsroom", "enter", "--draft", str(Path(td) / "nope.md"), "--memory-dir", td, "--json"]
            )
            self.assertEqual(code2, 2)
            payload2 = json.loads(stdout2)
            self.assertFalse(payload2["ok"])
            self.assertEqual(payload2["error_code"], "FILE_NOT_FOUND")

    def test_cli_enter_fresh_resets_session_and_rejects_article_combo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td) / "mem"
            mem.mkdir()
            init_ledger("prev-art", memory_dir=mem)
            out_html = Path(td) / "newsroom.html"

            code1, out1, _ = self._run_cli(
                ["newsroom", "enter", "--article", "prev-art", "--memory-dir", str(mem), "--out", str(out_html), "--json"]
            )
            self.assertEqual(code1, 0)
            self.assertEqual(json.loads(out1)["state"]["article_id"], "prev-art")

            code2, out2, _ = self._run_cli(
                ["newsroom", "enter", "--fresh", "--memory-dir", str(mem), "--out", str(out_html), "--json"]
            )
            self.assertEqual(code2, 0)
            p2 = json.loads(out2)
            self.assertTrue(p2["ok"])
            self.assertIsNone(p2["state"]["article_id"])
            self.assertEqual(p2["state"]["station"], 0)

            code3, out3, _ = self._run_cli(
                ["newsroom", "enter", "--fresh", "--article", "prev-art", "--memory-dir", str(mem), "--json"]
            )
            self.assertEqual(code3, 2)
            p3 = json.loads(out3)
            self.assertFalse(p3["ok"])
            self.assertEqual(p3["error_code"], "CONFLICTING_ARGS")

    def test_fresh_newsroom_html_includes_compact_3_field_intake_form_without_unsafe_dom(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td) / "mem"
            mem.mkdir()
            out_html = Path(td) / "fresh_newsroom.html"
            state, written = enter_newsroom(fresh=True, memory_dir=mem, out_path=out_html)
            html = written.read_text(encoding="utf-8")
            self.assertEqual(state.station, 0)
            self.assertIsNone(state.article_id)
            for token in (
                "1. Document to update",
                "2. Writing voice",
                "Executive",
                "Technical",
                "50/50 Blend",
                "3. New Glowworm tab?",
                "Yes",
                "No",
                "Copy for Chat",
                "intakeDocInput",
            ):
                self.assertIn(token, html)
            for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "<form"):
                self.assertNotIn(forbidden, html)
            self.assertNotIn("Copy your choices and paste in chat", html)

            scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
            self.assertEqual(len(scripts), 1)
            js = scripts[0]
            self.assertNotIn("'Start Glowworm Newsroom with:\n", js)
            node_bin = shutil.which("node")
            if node_bin:
                with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as handle:
                    handle.write(js)
                    js_path = Path(handle.name)
                try:
                    proc = subprocess.run([node_bin, "--check", str(js_path)], capture_output=True, text=True, check=False)
                    self.assertEqual(proc.returncode, 0, msg=f"Inline static newsroom JS syntax error:\n{proc.stderr}")
                finally:
                    js_path.unlink(missing_ok=True)


class TestWorkshopTerminology(unittest.TestCase):
    def test_core_docs_use_newsroom_workshop_and_retire_harness(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        for rel in ("SKILL.md", "glowworm/__init__.py", "references/reputable-sources.md"):
            content = (repo_root / rel).read_text(encoding="utf-8")
            self.assertNotIn("harness", content.lower(), f"Found retired word 'harness' in {rel}")
        readme_lower = (
            (repo_root / "README.md")
            .read_text(encoding="utf-8")
            .lower()
            .replace("agents/newsroom-harness", "")
        )
        self.assertIsNone(
            re.search(r"\bharness\b", readme_lower),
            "Found standalone retired word 'harness' in README.md",
        )
        skill_text = (repo_root / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Glowworm Newsroom", skill_text)
        self.assertIn("newsroom enter", skill_text)
        self.assertIn("--fresh", skill_text)
        self.assertIn("newsroom leave", skill_text)
        self.assertIn("drop a document", skill_text.lower())
        self.assertIn("which voice", skill_text.lower())
        self.assertIn("yes or no", skill_text.lower())
        self.assertIn("skips the `B+` Writing check", skill_text)
        self.assertIn("refresh the Newsroom dashboard", skill_text)
        self.assertIn("<skill-dir>/bin/glowworm", skill_text)
        self.assertIn("NEVER", skill_text)
        self.assertIn("score_regressed", skill_text)
        self.assertIn("sync the current round", skill_text.lower())
        self.assertIn("primary research", skill_text.lower())
        self.assertIn("references/reputable-sources.md", skill_text)
        self.assertIn("research_notes", skill_text)
        self.assertIn("BOLD_COLON_LEAD_OVERUSE", skill_text)
        self.assertIn("**Intro.** Deep dive", skill_text)
        self.assertIn("Intro. Deep dive", skill_text)
        self.assertIn("1,400", skill_text)
        self.assertIn("45%", skill_text)
        self.assertIn("glowworm export gdocs-batch", skill_text)
        self.assertIn("voice_anchor", skill_text)
        self.assertIn("Human Red-Pen", skill_text)
        self.assertIn("min_trust_pillar_hits = 2", skill_text)
        self.assertNotIn("glowworm cuts ingest --role", skill_text)
        self.assertNotIn("immediately create that fresh tab", skill_text)
        self.assertNotIn("LEDGER SAVED", skill_text)
        self.assertNotIn("RE-GRADE", skill_text)
        self.assertNotIn("What we commit to you", skill_text)
        self.assertNotIn("Our promise as you scale", skill_text)
        self.assertIn("Putting this into practice", skill_text)
        self.assertIn("Minimalist Narrative Callback", skill_text)
        self.assertIn("@coordinator [done]", skill_text)
        self.assertIn("DurationSeconds=120", skill_text)
        self.assertIn('TimerCondition="any"', skill_text)
        self.assertIn("swarm(action=\"status\")", skill_text)
        self.assertIn("read_board", skill_text)
        self.assertIn("max 2", skill_text.lower())
        self.assertIn("--chair technical", skill_text)
        self.assertIn("--chair writing", skill_text)
        self.assertIn("check-chair", skill_text)
        self.assertIn("staggered", skill_text.lower())
        self.assertIn("Technical Critic (<Model name>), Writing Critic (<Model name>)", skill_text)
        self.assertIn("Technical Critic (your pick), Writing Critic (your pick)", skill_text)
        self.assertLessEqual(
            len(skill_text.encode("utf-8")),
            43500,
            f"SKILL.md is {len(skill_text.encode('utf-8'))} bytes (> 43.5 KB single-read budget)",
        )
        self.assertIn("--tech-verdict", skill_text)
        self.assertIn("--writing-verdict", skill_text)
        self.assertIn("--unique", skill_text)
        self.assertIn("--tab-title", skill_text)
        self.assertIn("cuts inspect", skill_text)
        self.assertIn("open_newsroom", skill_text)
        self.assertIn("draft_path", skill_text)
        self.assertIn("gdoc_url", skill_text)
        self.assertIn("Key Upgrades", skill_text)
        self.assertIn("1–2 sentences", skill_text)
        self.assertIn("ArtifactMetadata", skill_text)
        self.assertIn("cuts add-batch --schema", skill_text)
        self.assertIn('"payload"', skill_text)
        self.assertIn("--compact", skill_text)
        self.assertIn("manage_task", skill_text)
        self.assertIn("_gdocs_sync.log", skill_text)

        exec_arc = (repo_root / "references" / "executive-arc.md").read_text(encoding="utf-8")
        self.assertNotIn("What you build stays yours", exec_arc)
        self.assertNotIn("What we commit to you", exec_arc)
        self.assertNotIn("Our promise as you scale", exec_arc)
        self.assertIn("cloud.google.com/terms/service-terms", exec_arc)
        self.assertIn("Action / Launch Ramp", exec_arc)
        self.assertIn("Minimalist Narrative Callback", exec_arc)

        rubric_text = (repo_root / "references" / "critic-rubric.md").read_text(encoding="utf-8")
        self.assertIn("16–17", rubric_text)
        self.assertIn("voice_profile", rubric_text)
        self.assertIn("Beat 7", rubric_text)
        self.assertNotIn('adjacent to (never verbatim) *"Our commitments to you"*', rubric_text)

        readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
        self.assertIn("Load the Glowworm Newsroom", readme_text)
        self.assertIn("Leave the Glowworm Newsroom", readme_text)
        self.assertIn("Drop in your draft", readme_text)
        self.assertIn("Pick your voice", readme_text)
        self.assertIn("## Under the hood", readme_text)
        for pillar in ("**Facts:**", "**Memory:**", "**Plugins:**", "**Subharness:**"):
            self.assertIn(pillar, readme_text)

    def test_plugin_bundle_zero_symlinks_and_skill_parity(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent

        # Validate plugin.json
        plugin_path = repo_root / "plugin.json"
        self.assertTrue(plugin_path.exists(), "Missing plugin.json at repo root")
        plugin_meta = json.loads(plugin_path.read_text(encoding="utf-8"))
        self.assertEqual(plugin_meta["name"], "glowworm")
        self.assertTrue(plugin_meta.get("displayName"))
        self.assertTrue(plugin_meta.get("description"))
        logo_rel = plugin_meta.get("logo", "")
        self.assertTrue(logo_rel and not logo_rel.startswith("/") and (repo_root / logo_rel).is_file())
        prompts = plugin_meta.get("suggestedPrompts", [])
        self.assertEqual(len(prompts), 3)
        self.assertTrue(all(isinstance(p, str) and p.strip() for p in prompts))

        # Validate mcp_config.json
        mcp_path = repo_root / "mcp_config.json"
        self.assertTrue(mcp_path.exists(), "Missing mcp_config.json at repo root")
        mcp_cfg = json.loads(mcp_path.read_text(encoding="utf-8"))
        srv = mcp_cfg["mcpServers"]["newsroom"]
        self.assertEqual(srv["command"], "python3")
        self.assertIn("${PLUGIN_ROOT}/bin/glowworm-mcp", srv["args"])
        self.assertIn("${PLUGIN_DATA}", srv["args"])

        # Zero symlinks inside tracked repo tree (safe for Windows clones & GitHub ZIP downloads)
        for root_dir, dirnames, filenames in os.walk(repo_root):
            dirnames[:] = [d for d in dirnames if d not in (".git", ".worktrees", "__pycache__")]
            for name in list(dirnames) + list(filenames):
                full = Path(root_dir) / name
                self.assertFalse(full.is_symlink(), f"Unexpected symlink in repo: {full}")

        # Root SKILL.md and plugin skills/glowworm/SKILL.md must stay in strict parity
        root_skill = (repo_root / "SKILL.md").read_text(encoding="utf-8")
        plugin_skill_path = repo_root / "skills" / "glowworm" / "SKILL.md"
        self.assertTrue(plugin_skill_path.is_file(), "Missing skills/glowworm/SKILL.md")
        plugin_skill = plugin_skill_path.read_text(encoding="utf-8")
        normalized_plugin_skill = (
            plugin_skill.replace("](../../references/", "](./references/")
            .replace("](../../rules/", "](./rules/")
        )
        self.assertEqual(root_skill, normalized_plugin_skill)

    def test_brand_neutral_positioning_a_newsroom_for_your_ai_agents(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        for rel in ("plugin.json", "README.md", "SKILL.md", "skills/glowworm/SKILL.md"):
            txt = (repo_root / rel).read_text(encoding="utf-8")
            self.assertIn(
                "a newsroom for your ai agents",
                txt.lower(),
                f"Expected tagline 'A newsroom for your AI agents' in {rel}",
            )

        brand_free_files = (
            "plugin.json",
            "README.md",
            "SKILL.md",
            "skills/glowworm/SKILL.md",
            "glowworm/__init__.py",
            "glowworm/cli.py",
            "glowworm/analyzer.py",
            "glowworm/profiles.py",
            "glowworm/rules.py",
            "glowworm/evolution.py",
            "glowworm/newsroom.py",
            "glowworm/newsroom_app.py",
            "glowworm/mcp_server.py",
            "references/executive-arc.md",
            "references/technical-arc.md",
            "references/critic-rubric.md",
            "references/reputable-sources.md",
        )
        for rel in brand_free_files:
            content = (repo_root / rel).read_text(encoding="utf-8")
            self.assertNotIn(
                "google cloud",
                content.lower(),
                f"Found Google Cloud product branding in {rel}",
            )


if __name__ == "__main__":
    unittest.main()
