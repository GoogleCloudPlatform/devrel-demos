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
"""Unit and CLI integration tests for Glowworm V2 Sub-Project 3 (Intake & Blind Critic)."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import shlex
import tempfile
import unittest

from glowworm.cli import main as cli_main
from glowworm.critic import (
    CRITIC_GATES,
    TECHNICAL_CHAIR_GATES,
    WRITING_CHAIR_GATES,
    CriticError,
    CriticHistory,
    CriticRound,
    build_critic_packet,
    classify_model_family,
    compute_draft_sha256,
    compute_writing_score,
    critic_history_path,
    grade_critic_verdict,
    grade_dual_chair_verdicts,
    is_cross_family,
    load_critic_history,
    parse_verdict_json,
    save_critic_history,
    summarize_critic_history,
)
from glowworm.cuts import CutLedger, add_cut, evaluate_ledger, ingest_source, init_ledger, load_ledger, save_ledger
from glowworm.export_gdocs import markdown_to_gdocs_batch
from glowworm.intake import (
    GlowwormTabPlan,
    IntakeError,
    compute_glowworm_tab_title,
    extract_gdoc_body,
    intake_gdoc,
    parse_gdoc_comments,
)


def _sample_multitab_doc() -> dict:
    return {
        "documentId": "doc123",
        "title": "Launch Project",
        "revisionId": "rev-1",
        "tabs": [
            {
                "tabProperties": {"tabId": "t.0", "title": "Metadata"},
                "documentTab": {"body": {"content": []}},
                "childTabs": [
                    {
                        "tabProperties": {"tabId": "t.draft", "title": "Root Draft"},
                        "documentTab": {
                            "body": {
                                "content": [
                                    {
                                        "paragraph": {
                                            "paragraphStyle": {"namedStyleType": "HEADING_1"},
                                            "elements": [{"textRun": {"content": "Scaling Agent Governance\n"}}],
                                        }
                                    },
                                    {
                                        "paragraph": {
                                            "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                            "elements": [
                                                {"textRun": {"content": "Latency drops 15% on paid tiers. "}},
                                                {
                                                    "textRun": {
                                                        "content": "UNAPPROVED SUGGESTION ",
                                                        "suggestedInsertionIds": ["sug-1"],
                                                    }
                                                },
                                                {
                                                    "person": {
                                                        "personProperties": {
                                                            "name": "Alice Smith",
                                                            "email": "alice@cymbal.test",
                                                        }
                                                    }
                                                },
                                                {"textRun": {"content": "\n"}},
                                            ],
                                        }
                                    },
                                    {
                                        "paragraph": {
                                            "bullet": {"listId": "l1"},
                                            "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                            "elements": [{"textRun": {"content": "Zero migration required.\n"}}],
                                        }
                                    },
                                    {
                                        "table": {
                                            "tableRows": [
                                                {
                                                    "tableCells": [
                                                        {
                                                            "content": [
                                                                {
                                                                    "paragraph": {
                                                                        "elements": [
                                                                            {"textRun": {"content": "Metric\n"}}
                                                                        ]
                                                                    }
                                                                }
                                                            ]
                                                        },
                                                        {
                                                            "content": [
                                                                {
                                                                    "paragraph": {
                                                                        "elements": [
                                                                            {"textRun": {"content": "15%\n"}}
                                                                        ]
                                                                    }
                                                                }
                                                            ]
                                                        },
                                                    ]
                                                }
                                            ]
                                        }
                                    },
                                ]
                            }
                        },
                    }
                ],
            }
        ],
    }


def _sample_comments() -> list[dict]:
    return [
        {
            "id": "c-pub",
            "author": {"displayName": "Jordan Editor", "emailAddress": "jordan@publisher.example"},
            "content": "Never name Customer X before NDA sign-off.",
            "quotedFileContent": {"value": "Latency drops 15%"},
            "resolved": False,
            "createdTime": "2026-12-01T10:00:00Z",
            "replies": [],
        },
        {
            "id": "c-reopened",
            "author": {"displayName": "Alex Author", "emailAddress": "alex@cymbal.test"},
            "content": "Keep the paid tiers qualifier next to 15%.",
            "quotedFileContent": {"value": "15% on paid tiers"},
            "resolved": False,
            "createdTime": "2026-12-01T11:00:00Z",
            "replies": [
                {
                    "id": "r1",
                    "author": {"displayName": "Pat"},
                    "content": "Done",
                    "action": "resolve",
                    "createdTime": "2026-12-01T11:05:00Z",
                },
                {
                    "id": "r2",
                    "author": {"displayName": "Alex Author"},
                    "content": "Still missing in bullet 2",
                    "action": "reopen",
                    "createdTime": "2026-12-01T11:10:00Z",
                },
            ],
        },
        {
            "id": "c-unknown",
            "author": {"displayName": "Sam Reviewer", "emailAddress": "sam.private@cymbal.test"},
            "content": "Maybe tighten the opening sentence.",
            "resolved": False,
            "createdTime": "2026-12-01T12:00:00Z",
            "replies": [],
        },
        {
            "id": "c-resolved-reply",
            "author": {"displayName": "Chris"},
            "content": "Old typo fixed.",
            "resolved": False,
            "replies": [
                {"id": "r3", "author": {"displayName": "Alex"}, "content": "Fixed", "action": "resolve"}
            ],
        },
        {
            "id": "c-deleted",
            "author": {"displayName": "Ghost"},
            "content": "Ignore me",
            "deleted": True,
            "resolved": False,
        },
    ]


class TestGoogleDocsIntake(unittest.TestCase):
    def test_multitab_extraction_suggestions_chips_and_missing_tab(self) -> None:
        doc = _sample_multitab_doc()
        extracted = extract_gdoc_body(doc, tab_selector="root draft")
        self.assertEqual(extracted.document_id, "doc123")
        self.assertEqual(extracted.tab_id, "t.draft")
        self.assertEqual(extracted.source_uri, "gdoc://doc123/t.draft")
        self.assertIn("# Scaling Agent Governance", extracted.markdown_text)
        self.assertIn("Latency drops 15% on paid tiers.", extracted.markdown_text)
        self.assertNotIn("UNAPPROVED SUGGESTION", extracted.markdown_text)
        self.assertIn("* Zero migration required.", extracted.markdown_text)
        self.assertIn("Metric | 15%", extracted.markdown_text)
        self.assertEqual(extracted.unresolved_suggestions_count, 1)
        self.assertEqual(extracted.smart_chips_count, 1)
        # Raw person chip email must not leak into extracted markdown
        self.assertNotIn("alice@cymbal.test", extracted.markdown_text)

        # Single-tab body shape also works cleanly
        single_doc = {
            "documentId": "doc-single",
            "title": "Single Tab",
            "body": {
                "content": [
                    {
                        "paragraph": {
                            "paragraphStyle": {"namedStyleType": "HEADING_2"},
                            "elements": [{"textRun": {"content": "Overview\n"}}],
                        }
                    },
                    {
                        "paragraph": {
                            "elements": [{"textRun": {"content": "Direct body text.\n"}}],
                        }
                    },
                ]
            },
        }
        single_ext = extract_gdoc_body(single_doc)
        self.assertEqual(single_ext.source_uri, "gdoc://doc-single/default")
        self.assertIn("## Overview", single_ext.markdown_text)
        self.assertIn("Direct body text.", single_ext.markdown_text)

        with self.assertRaises(IntakeError) as ctx:
            extract_gdoc_body(doc, tab_selector="nonexistent")
        self.assertEqual(ctx.exception.code, "TAB_NOT_FOUND")

    def test_comment_authority_filtering_pii_hygiene_and_ledger_transport(self) -> None:
        doc = _sample_multitab_doc()
        comments = _sample_comments()
        ledger = CutLedger.new("intake-demo")

        res1 = intake_gdoc(
            doc,
            comments_data=comments,
            tab_selector="t.draft",
            publishers=["jordan@publisher.example"],
            authors=["Alex Author"],
            ledger=ledger,
            role="root_draft",
        )
        self.assertEqual(res1.source_action, "ingested")
        self.assertTrue(res1.requires_granular_writeback)
        self.assertEqual(len(res1.comment_candidates), 3)

        by_id = {c.comment_id: c for c in res1.comment_candidates}
        self.assertEqual(by_id["c-pub"].authority, "publisher_policy")
        self.assertFalse(by_id["c-pub"].needs_confirmation)
        self.assertEqual(by_id["c-reopened"].authority, "author_directive")
        self.assertFalse(by_id["c-reopened"].needs_confirmation)
        self.assertEqual(by_id["c-unknown"].authority, "reviewer_suggestion")
        self.assertTrue(by_id["c-unknown"].needs_confirmation)
        # Raw commenter emails must never appear in serialized candidate dict
        serialized = json.dumps(res1.to_dict())
        self.assertNotIn("sam.private@cymbal.test", serialized)
        self.assertNotIn("jordan@publisher.example", serialized)

        # include_resolved surfaces the reply-resolved comment too (still skipping deleted)
        all_comments = parse_gdoc_comments({"comments": comments}, include_resolved=True)
        self.assertEqual(len(all_comments), 4)

        # Embedded doc comments deduplicate cleanly with external comments_data
        doc_with_dup = json.loads(json.dumps(doc))
        doc_with_dup["comments"] = [comments[0]]
        dedup_res = intake_gdoc(
            doc_with_dup,
            comments_data=comments,
            tab_selector="t.draft",
            publishers=["jordan@publisher.example"],
        )
        self.assertEqual(len(dedup_res.comment_candidates), 3)

        # Pin an evidence cut, then edit source doc and re-intake -> automatic cut transport!
        add_cut(
            ledger,
            kind="evidence",
            authority="author_directive",
            source_uri="gdoc://doc123/t.draft",
            excerpt="15% on paid tiers",
            payload={"claim": "15% latency drop", "metric": "15%", "qualifier": "on paid tiers"},
        )
        edited_doc = json.loads(json.dumps(doc))
        edited_doc["tabs"][0]["childTabs"][0]["documentTab"]["body"]["content"][1]["paragraph"]["elements"][0][
            "textRun"
        ]["content"] = "Latency drops 22% on paid tiers. "
        res2 = intake_gdoc(edited_doc, comments_data=[], tab_selector="t.draft", ledger=ledger, role="reference")
        self.assertEqual(res2.source_action, "transported")
        self.assertEqual(ledger.sources["gdoc://doc123/t.draft"].role, "root_draft")
        ev = evaluate_ledger(ledger)
        self.assertEqual(len(ev.stale), 1)

    def test_glowworm_tab_plan_creates_or_reuses_suffixed_tab_safely(self) -> None:
        # 1. Nested child tab ("Root Draft" under parent "t.0") -> create sibling "Root Draft (glowworm)" with --parent
        doc = _sample_multitab_doc()
        res_nested = intake_gdoc(doc, tab_selector="Root Draft")
        plan = res_nested.glowworm_tab
        self.assertIsInstance(plan, GlowwormTabPlan)
        self.assertEqual(plan.source_tab_id, "t.draft")
        self.assertEqual(plan.source_tab_title, "Root Draft")
        self.assertEqual(plan.source_parent_tab_id, "t.0")
        self.assertEqual(plan.target_tab_title, "Root Draft (glowworm)")
        self.assertFalse(plan.target_tab_exists)
        self.assertIsNone(plan.target_tab_id)
        self.assertEqual(plan.action, "create_tab")
        self.assertEqual(
            plan.create_args,
            ["gdocs", "mutate", "create-tab", "--title=Root Draft (glowworm)", "--parent=t.0", "--", "doc123"],
        )
        self.assertIn("gdocs mutate create-tab", plan.create_command or "")
        self.assertIn("--parent=t.0", plan.create_command or "")
        self.assertEqual(res_nested.to_dict()["glowworm_tab"]["target_tab_title"], "Root Draft (glowworm)")

        # 2. Top-level tab ("Metadata") -> create top-level "Metadata (glowworm)" (no --parent)
        res_top = intake_gdoc(doc, tab_selector="t.0")
        self.assertEqual(res_top.glowworm_tab.target_tab_title, "Metadata (glowworm)")
        self.assertIsNone(res_top.glowworm_tab.source_parent_tab_id)
        self.assertEqual(
            res_top.glowworm_tab.create_args,
            ["gdocs", "mutate", "create-tab", "--title=Metadata (glowworm)", "--", "doc123"],
        )

        # 3. Existing matching "(glowworm)" tab under SAME parent (case-insensitive) -> reuse_existing_tab
        doc_with_gw = json.loads(json.dumps(doc))
        doc_with_gw["tabs"][0]["childTabs"].append(
            {
                "tabProperties": {"tabId": "t.gw1", "title": "Root Draft (Glowworm)"},
                "documentTab": {"body": {"content": []}},
            }
        )
        res_existing = intake_gdoc(doc_with_gw, tab_selector="Root Draft")
        self.assertTrue(res_existing.glowworm_tab.target_tab_exists)
        self.assertEqual(res_existing.glowworm_tab.target_tab_id, "t.gw1")
        self.assertEqual(res_existing.glowworm_tab.action, "reuse_existing_tab")
        self.assertIsNone(res_existing.glowworm_tab.create_args)
        self.assertIsNone(res_existing.glowworm_tab.create_command)

        # 3b. Cross-parent duplicate tab names MUST NOT reuse another parent's "(glowworm)" tab
        doc_two_sections = {
            "documentId": "doc-sections",
            "title": "Quarterly Launches",
            "tabs": [
                {
                    "tabProperties": {"tabId": "t.q1", "title": "Q1 Launch"},
                    "documentTab": {"body": {"content": []}},
                    "childTabs": [
                        {"tabProperties": {"tabId": "t.q1.d", "title": "Draft"}, "documentTab": {"body": {"content": []}}},
                        {
                            "tabProperties": {"tabId": "t.q1.gw", "title": "Draft (glowworm)"},
                            "documentTab": {"body": {"content": []}},
                        },
                    ],
                },
                {
                    "tabProperties": {"tabId": "t.q2", "title": "Q2 Launch"},
                    "documentTab": {"body": {"content": []}},
                    "childTabs": [
                        {"tabProperties": {"tabId": "t.q2.d", "title": "Draft"}, "documentTab": {"body": {"content": []}}},
                    ],
                },
            ],
        }
        res_q2 = intake_gdoc(doc_two_sections, tab_selector="t.q2.d")
        self.assertFalse(res_q2.glowworm_tab.target_tab_exists)
        self.assertIsNone(res_q2.glowworm_tab.target_tab_id)
        self.assertEqual(res_q2.glowworm_tab.action, "create_tab")
        self.assertEqual(
            res_q2.glowworm_tab.create_args,
            ["gdocs", "mutate", "create-tab", "--title=Draft (glowworm)", "--parent=t.q2", "--", "doc-sections"],
        )

        # 4. Source tab already ending with "(glowworm)" never double-suffixes
        self.assertEqual(compute_glowworm_tab_title("Draft (glowworm)"), "Draft (glowworm)")
        self.assertEqual(compute_glowworm_tab_title("Draft (GLOWWORM)  "), "Draft (GLOWWORM)")
        self.assertEqual(compute_glowworm_tab_title("   ", "Q4 Launch"), "Q4 Launch (glowworm)")
        self.assertEqual(compute_glowworm_tab_title(None, "Q4 Launch"), "Q4 Launch (glowworm)")
        self.assertEqual(compute_glowworm_tab_title(None, None), "Draft (glowworm)")
        res_already_gw = intake_gdoc(doc_with_gw, tab_selector="t.gw1")
        self.assertEqual(res_already_gw.glowworm_tab.target_tab_title, "Root Draft (Glowworm)")
        self.assertTrue(res_already_gw.glowworm_tab.target_tab_exists)
        self.assertEqual(res_already_gw.glowworm_tab.target_tab_id, "t.gw1")

        # 5. Legacy single-body doc JSON (no tabs array) derives "<Doc Title> (glowworm)"
        legacy_doc = {
            "documentId": "doc-legacy",
            "title": "Cloud Networking Brief",
            "body": {"content": [{"paragraph": {"elements": [{"textRun": {"content": "Hello.\n"}}]}}]},
        }
        res_legacy = intake_gdoc(legacy_doc)
        self.assertEqual(res_legacy.glowworm_tab.target_tab_title, "Cloud Networking Brief (glowworm)")
        self.assertFalse(res_legacy.glowworm_tab.target_tab_exists)
        self.assertEqual(res_legacy.glowworm_tab.action, "create_tab")

        # 6. Untrusted shell metacharacters, C1 control chars, and leading '-' option injection safety
        evil_doc = {
            "documentId": "-doc-leading-dash",
            "title": "Normal",
            "tabs": [
                {
                    "tabProperties": {
                        "tabId": "t.bad",
                        "title": "--index\n\x9b$(whoami) `id` 'test'",
                        "parentTabId": "\x07\x00",
                    },
                    "documentTab": {"body": {"content": []}},
                }
            ],
        }
        res_evil = intake_gdoc(evil_doc)
        self.assertNotIn("\n", res_evil.glowworm_tab.target_tab_title)
        self.assertNotIn("\r", res_evil.glowworm_tab.target_tab_title)
        self.assertNotIn("\x9b", res_evil.glowworm_tab.target_tab_title)
        self.assertIsNone(res_evil.glowworm_tab.source_parent_tab_id)
        self.assertTrue(res_evil.glowworm_tab.target_tab_title.endswith("(glowworm)"))
        self.assertEqual(res_evil.glowworm_tab.create_args[-2:], ["--", "-doc-leading-dash"])
        self.assertTrue(res_evil.glowworm_tab.create_args[3].startswith("--title=--index"))
        self.assertFalse(any(arg.startswith("--parent") for arg in res_evil.glowworm_tab.create_args))
        parsed_tokens = shlex.split(res_evil.glowworm_tab.create_command or "")
        self.assertEqual(parsed_tokens, res_evil.glowworm_tab.create_args)

        # 6b. Control-char-only documentId rejected cleanly; explicit flat parentTabId preserved
        with self.assertRaises(IntakeError):
            intake_gdoc({"documentId": "\x00\x07", "body": {"content": []}})
        flat_parent_doc = {
            "documentId": "doc-flat",
            "title": "Flat",
            "tabs": [
                {
                    "tabProperties": {"tabId": "t.child", "title": "Notes", "parentTabId": "t.parent1"},
                    "documentTab": {"body": {"content": []}},
                }
            ],
        }
        res_flat = intake_gdoc(flat_parent_doc)
        self.assertEqual(res_flat.glowworm_tab.source_parent_tab_id, "t.parent1")
        self.assertIn("--parent=t.parent1", res_flat.glowworm_tab.create_args or [])

        # 7. CLI human output mentions target Glowworm tab and SKILL.md documents the workflow
        with tempfile.TemporaryDirectory() as td:
            doc_path = Path(td) / "doc.json"
            doc_path.write_text(json.dumps(doc), encoding="utf-8")
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = cli_main(["intake", "gdocs", "--doc-json", str(doc_path), "--tab", "Root Draft"])
            self.assertEqual(rc, 0)
            self.assertIn("Root Draft (glowworm)", out_buf.getvalue())

        skill_md = (Path(__file__).resolve().parent.parent / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("(glowworm)", skill_md)
        self.assertIn("mutate create-tab", skill_md)
        self.assertIn("get-url", skill_md)


PASSING_EXEC_DRAFT = (
    "# Detect silent agent drift with Gemini 2.5 Pro\n\n"
    "Engineering teams rely on autonomous agents to decode software, audit systems, and triage incidents across production environments.\n\n"
    "A fixed model version no longer guarantees stable behavior tomorrow.\n\n"
    "We built an open daily test powered by Gemini 2.5 Pro on Google Cloud Run so you can spot agent persona drift early.\n\n"
    "## Core capabilities for continuous persona visibility\n\n"
    "Our open protocol gives your teams five clear controls for daily agent checks:\n\n"
    "* **Open-ended tasks:** Agents write short paragraphs across 15 realistic tasks instead of multiple-choice quizzes.\n"
    "* **Single-pass scoring:** Our decision model scores all answers in 1 pass on paid tiers while generating zero text tokens.\n"
    "* **Persona profiles:** Each run tracks 5 traits across 32 persona types so engineers catch silent behavioral shifts.\n"
    "* **Open ecosystem:** Our tools work across Gemini, Claude, and open models in place without costly data migrations.\n"
    "* **Security and governance:** Cloud IAM permissions, identity policies, audit logs, and data privacy protect your enterprise records.\n\n"
    "## Keeping agent operations dependable\n\n"
    "What you build stays yours under Google Cloud privacy commitments, and full stack cost controls keep spend predictable as you scale. Everything is available today so your teams can get started.\n"
)


def _make_verdict(
    scores: dict[str, int],
    *,
    statuses: dict[str, str] | None = None,
    draft_sha256: str | None = None,
    critic_model: str = "claude-opus-4",
    findings: list[dict] | None = None,
) -> dict:
    gates = {}
    for gid in CRITIC_GATES:
        sc = scores[gid]
        st = (statuses or {}).get(gid, "pass" if sc >= 14 else "fail")
        gates[gid] = {
            "score": sc,
            "status": st,
            "rationale": f"Evaluated {gid}.",
            "evidence_quotes": ["A fixed model version no longer guarantees stable behavior tomorrow."],
        }
    payload: dict = {
        "critic_model": critic_model,
        "gates": gates,
        "blocking_findings": findings or [],
        "summary": "Editorial verdict summary.",
    }
    if draft_sha256 is not None:
        payload["draft_sha256"] = draft_sha256
    return payload


class TestCriticPacketAndGrading(unittest.TestCase):
    def test_packet_blocks_unverified_and_builds_blind_packet(self) -> None:
        failing_draft = "# Introduction\n\nI want to delve into this game-changer! See go/secret-doc.\n"
        with self.assertRaises(CriticError) as ctx:
            build_critic_packet(failing_draft)
        self.assertEqual(ctx.exception.code, "LINT_NOT_PASSED")

        # allow_unverified permits diagnostic packet generation
        diag_pkt = build_critic_packet(failing_draft, allow_unverified=True)
        self.assertFalse(diag_pkt.lint_summary["passed"])

        ledger = CutLedger.new("critic-demo")
        ingest_source(ledger, "gdoc://demo/root", PASSING_EXEC_DRAFT, role="root_draft")
        add_cut(
            ledger,
            kind="evidence",
            authority="author_directive",
            source_uri="gdoc://demo/root",
            excerpt="1 pass on paid tiers",
            payload={
                "claim": "1 pass scoring",
                "metric": "1 pass",
                "qualifier": "on paid tiers",
                "required_terms": ["paid tiers"],
            },
        )
        pkt = build_critic_packet(
            PASSING_EXEC_DRAFT,
            article_id="critic-demo",
            ledger=ledger,
            builder_model="gemini-2.5-pro",
            critic_model="claude-opus-4",
        )
        self.assertEqual(pkt.draft_sha256, compute_draft_sha256(PASSING_EXEC_DRAFT))
        self.assertTrue(pkt.lint_summary["passed"])
        self.assertIsNotNone(pkt.cuts_brief)
        self.assertEqual(pkt.verdict_schema["required_gates"], list(CRITIC_GATES))
        self.assertIn("Gate 1", pkt.rubric_text)

    def test_writing_score_math_hard_fail_caps_validation_and_cross_family(self) -> None:
        sha = compute_draft_sha256(PASSING_EXEC_DRAFT)

        # Passing 5 x 18 = 90 (A-) wrapped in ```json fences
        pass_raw = "```json\n" + json.dumps(
            _make_verdict({g: 18 for g in CRITIC_GATES}, draft_sha256=sha)
        ) + "\n```"
        res_pass = grade_critic_verdict(
            PASSING_EXEC_DRAFT,
            pass_raw,
            builder_model="gemini-2.5-pro",
            critic_model="claude-opus-4",
        )
        self.assertEqual(res_pass.writing_score.score, 90)
        self.assertEqual(res_pass.writing_score.grade, "A-")
        self.assertTrue(res_pass.writing_score.passed)
        self.assertTrue(res_pass.publish_ready)
        self.assertTrue(res_pass.cross_family)

        # 86 (B) fails B+ floor without gate cap
        below_b_plus = _make_verdict(
            {
                CRITIC_GATES[0]: 18,
                CRITIC_GATES[1]: 17,
                CRITIC_GATES[2]: 17,
                CRITIC_GATES[3]: 17,
                CRITIC_GATES[4]: 17,
            },
            draft_sha256=sha,
        )
        res_86 = grade_critic_verdict(PASSING_EXEC_DRAFT, json.dumps(below_b_plus))
        self.assertEqual((res_86.writing_score.score, res_86.writing_score.grade, res_86.writing_score.grade_cap), (86, "B", None))
        self.assertFalse(res_86.writing_score.passed)
        self.assertFalse(res_86.publish_ready)

        # Single gate < 14 (even self-marked "pass") caps raw 92 down to 79 (C+)
        one_low = _make_verdict(
            {
                CRITIC_GATES[0]: 20,
                CRITIC_GATES[1]: 20,
                CRITIC_GATES[2]: 20,
                CRITIC_GATES[3]: 19,
                CRITIC_GATES[4]: 13,
            },
            statuses={CRITIC_GATES[4]: "pass"},
            draft_sha256=sha,
        )
        res_cap = grade_critic_verdict(PASSING_EXEC_DRAFT, json.dumps(one_low))
        self.assertEqual(
            (res_cap.writing_score.raw_score, res_cap.writing_score.score, res_cap.writing_score.grade, res_cap.writing_score.grade_cap),
            (92, 79, "C+", 79),
        )
        self.assertEqual(res_cap.writing_score.failed_gates, [CRITIC_GATES[4]])
        self.assertFalse(res_cap.writing_score.passed)

        # Explicit "fail" status on a 15/20 gate also caps at 79 (C+)
        explicit_fail = _make_verdict(
            {g: 18 for g in CRITIC_GATES},
            statuses={CRITIC_GATES[2]: "fail"},
            draft_sha256=sha,
        )
        res_exp = grade_critic_verdict(PASSING_EXEC_DRAFT, json.dumps(explicit_fail))
        self.assertEqual((res_exp.writing_score.score, res_exp.writing_score.grade_cap), (79, 79))
        self.assertEqual(res_exp.writing_score.failed_gates, [CRITIC_GATES[2]])

        # Combined publish_ready is False when draft fails lint even if critic gives 95
        leaky_draft = PASSING_EXEC_DRAFT + "\nSee go/internal-secret for details.\n"
        res_leaky = grade_critic_verdict(
            leaky_draft,
            json.dumps(_make_verdict({g: 19 for g in CRITIC_GATES})),
        )
        self.assertTrue(res_leaky.writing_score.passed)
        self.assertFalse(res_leaky.lint_passed)
        self.assertFalse(res_leaky.publish_ready)

        # Invalid verdicts: bool score, out-of-range score, missing gate, stale sha256
        bad_bool = _make_verdict({g: 18 for g in CRITIC_GATES})
        bad_bool["gates"][CRITIC_GATES[0]]["score"] = True
        with self.assertRaises(CriticError) as ctx:
            grade_critic_verdict(PASSING_EXEC_DRAFT, json.dumps(bad_bool))
        self.assertEqual(ctx.exception.code, "INVALID_VERDICT")

        bad_range = _make_verdict({g: 18 for g in CRITIC_GATES})
        bad_range["gates"][CRITIC_GATES[0]]["score"] = 21
        with self.assertRaises(CriticError) as ctx:
            grade_critic_verdict(PASSING_EXEC_DRAFT, json.dumps(bad_range))
        self.assertEqual(ctx.exception.code, "INVALID_VERDICT")

        missing_gate = _make_verdict({g: 18 for g in CRITIC_GATES})
        del missing_gate["gates"][CRITIC_GATES[4]]
        with self.assertRaises(CriticError) as ctx:
            grade_critic_verdict(PASSING_EXEC_DRAFT, json.dumps(missing_gate))
        self.assertEqual(ctx.exception.code, "INVALID_VERDICT")

        stale_v = _make_verdict({g: 18 for g in CRITIC_GATES}, draft_sha256="0" * 64)
        with self.assertRaises(CriticError) as ctx:
            grade_critic_verdict(PASSING_EXEC_DRAFT, json.dumps(stale_v))
        self.assertEqual(ctx.exception.code, "STALE_VERDICT")

        # Cross-family classification
        self.assertEqual(classify_model_family("gemini-2.5-pro"), "google")
        self.assertEqual(classify_model_family("gemini-2.5-flash"), "google")
        self.assertEqual(classify_model_family("claude-opus-4"), "anthropic")
        self.assertEqual(classify_model_family("claude-sonnet-4"), "anthropic")
        self.assertTrue(is_cross_family("gemini-2.5-pro", "claude-opus-4"))
        self.assertFalse(is_cross_family("gemini-2.5-pro", "gemini-2.5-flash"))
        self.assertIsNone(is_cross_family(None, "claude-opus-4"))


class TestCriticHistory(unittest.TestCase):
    def test_path_validation_symlink_escape_and_corrupt_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            mem.mkdir()
            empty = load_critic_history("fresh-article", memory_dir=mem)
            self.assertIsInstance(empty, CriticHistory)
            self.assertEqual(empty.rounds, [])

            with self.assertRaises(CriticError) as ctx:
                critic_history_path("../escape", memory_dir=mem)
            self.assertEqual(ctx.exception.code, "INVALID_ARTICLE_ID")

            outside = Path(tmp) / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            link = mem / "sneaky.critic.json"
            link.symlink_to(outside)
            with self.assertRaises(CriticError) as ctx2:
                load_critic_history("sneaky", memory_dir=mem)
            self.assertEqual(ctx2.exception.code, "INVALID_ARTICLE_ID")

            bad_file = mem / "corrupt-art.critic.json"
            bad_file.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(CriticError) as ctx3:
                load_critic_history("corrupt-art", memory_dir=mem)
            self.assertEqual(ctx3.exception.code, "CORRUPT_CRITIC_HISTORY")

    def test_multi_round_persistence_auto_iteration_and_escalation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            sha = compute_draft_sha256(PASSING_EXEC_DRAFT)
            failing_verdict = json.dumps(
                _make_verdict(
                    {
                        CRITIC_GATES[0]: 18,
                        CRITIC_GATES[1]: 17,
                        CRITIC_GATES[2]: 17,
                        CRITIC_GATES[3]: 17,
                        CRITIC_GATES[4]: 17,
                    },
                    draft_sha256=sha,
                    findings=[
                        {
                            "gate": CRITIC_GATES[4],
                            "severity": "warning",
                            "issue": "Closing CTA could be more specific.",
                            "fix": "Link exact Cloud Run deployment guide.",
                        }
                    ],
                )
            )

            pkt1 = build_critic_packet(PASSING_EXEC_DRAFT, article_id="loop-demo", memory_dir=mem)
            self.assertEqual(pkt1.iteration, 1)

            r1 = grade_critic_verdict(
                PASSING_EXEC_DRAFT,
                failing_verdict,
                article_id="loop-demo",
                memory_dir=mem,
                builder_model="gemini-2.5-pro",
                critic_model="claude-opus-4",
                max_iterations=3,
            )
            self.assertEqual((r1.iteration, r1.escalate_to_human, r1.publish_ready), (1, False, False))

            pkt2 = build_critic_packet(PASSING_EXEC_DRAFT, article_id="loop-demo", memory_dir=mem)
            self.assertEqual(pkt2.iteration, 2)

            r2 = grade_critic_verdict(
                PASSING_EXEC_DRAFT,
                failing_verdict,
                article_id="loop-demo",
                memory_dir=mem,
                builder_model="gemini-2.5-pro",
                critic_model="claude-opus-4",
                max_iterations=3,
            )
            self.assertEqual((r2.iteration, r2.escalate_to_human), (2, False))

            r3 = grade_critic_verdict(
                PASSING_EXEC_DRAFT,
                failing_verdict,
                article_id="loop-demo",
                memory_dir=mem,
                builder_model="gemini-2.5-pro",
                critic_model="claude-opus-4",
                max_iterations=3,
            )
            self.assertEqual((r3.iteration, r3.escalate_to_human), (3, True))

            hist = load_critic_history("loop-demo", memory_dir=mem)
            self.assertEqual(len(hist.rounds), 3)
            self.assertEqual([r.iteration for r in hist.rounds], [1, 2, 3])
            self.assertTrue(hist.rounds[-1].escalate_to_human)
            self.assertTrue(hist.rounds[0].cross_family)
            self.assertEqual(len(hist.rounds[0].blocking_findings), 1)


class TestCriticAndIntakeCLI(unittest.TestCase):
    def test_intake_and_critic_cli_end_to_end_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            doc_json = Path(tmp) / "doc.json"
            comments_json = Path(tmp) / "comments.json"
            out_md = Path(tmp) / "extracted.md"
            doc_json.write_text(json.dumps(_sample_multitab_doc()), encoding="utf-8")
            comments_json.write_text(json.dumps(_sample_comments()), encoding="utf-8")

            init_ledger("cli-demo", memory_dir=mem)

            # 1. glowworm intake gdocs
            buf_in = io.StringIO()
            with redirect_stdout(buf_in):
                rc_in = cli_main(
                    [
                        "intake",
                        "gdocs",
                        "--doc-json",
                        str(doc_json),
                        "--comments-json",
                        str(comments_json),
                        "--tab",
                        "Root Draft",
                        "--cuts",
                        "cli-demo",
                        "--memory-dir",
                        str(mem),
                        "--publisher",
                        "jordan@publisher.example",
                        "--author",
                        "Alex Author",
                        "--out-md",
                        str(out_md),
                        "--json",
                    ]
                )
            self.assertEqual(rc_in, 0, msg=buf_in.getvalue())
            in_payload = json.loads(buf_in.getvalue())
            self.assertTrue(in_payload["ok"])
            self.assertEqual(in_payload["source_action"], "ingested")
            self.assertTrue(in_payload["requires_granular_writeback"])
            self.assertEqual(len(in_payload["comment_candidates"]), 3)
            self.assertTrue(out_md.exists())
            self.assertIn("Scaling Agent Governance", out_md.read_text(encoding="utf-8"))

            # 2. glowworm critic packet (failing draft blocked exit 1, passing draft succeeds exit 0)
            bad_draft = Path(tmp) / "bad.md"
            bad_draft.write_text("# Introduction\n\nSee go/internal-secret!\n", encoding="utf-8")
            buf_bad = io.StringIO()
            with redirect_stdout(buf_bad), redirect_stderr(io.StringIO()):
                rc_bad = cli_main(["critic", "packet", str(bad_draft), "--json"])
            self.assertEqual(rc_bad, 1)
            self.assertEqual(json.loads(buf_bad.getvalue())["error_code"], "LINT_NOT_PASSED")

            buf_unver = io.StringIO()
            with redirect_stdout(buf_unver):
                rc_unver = cli_main(["critic", "packet", str(bad_draft), "--allow-unverified", "--json"])
            self.assertEqual(rc_unver, 0)

            good_draft = Path(tmp) / "good.md"
            good_draft.write_text(PASSING_EXEC_DRAFT, encoding="utf-8")
            packet_out = Path(tmp) / "packet.json"
            buf_pkt = io.StringIO()
            with redirect_stdout(buf_pkt):
                rc_pkt = cli_main(
                    [
                        "critic",
                        "packet",
                        str(good_draft),
                        "--article-id",
                        "cli-demo",
                        "--memory-dir",
                        str(mem),
                        "--builder-model",
                        "gemini-2.5-pro",
                        "--critic-model",
                        "claude-opus-4",
                        "--out",
                        str(packet_out),
                        "--json",
                    ]
                )
            self.assertEqual(rc_pkt, 0, msg=buf_pkt.getvalue())
            pkt_data = json.loads(packet_out.read_text(encoding="utf-8"))
            sha = pkt_data["draft_sha256"]

            # 3. glowworm critic grade: fail (exit 1), pass (exit 0), stale (exit 2)
            fail_v = Path(tmp) / "fail_verdict.json"
            fail_v.write_text(
                json.dumps(
                    _make_verdict(
                        {
                            CRITIC_GATES[0]: 18,
                            CRITIC_GATES[1]: 18,
                            CRITIC_GATES[2]: 18,
                            CRITIC_GATES[3]: 18,
                            CRITIC_GATES[4]: 12,
                        },
                        draft_sha256=sha,
                    )
                ),
                encoding="utf-8",
            )
            buf_fail_human = io.StringIO()
            with redirect_stdout(buf_fail_human):
                rc_gf = cli_main(
                    [
                        "critic",
                        "grade",
                        str(good_draft),
                        "--verdict",
                        str(fail_v),
                        "--article-id",
                        "cli-demo",
                        "--memory-dir",
                        str(mem),
                        "--builder-model",
                        "gemini-2.5-pro",
                        "--critic-model",
                        "claude-opus-4",
                    ]
                )
            self.assertEqual(rc_gf, 1)
            self.assertIn("Writing Score: 79/100 (C+)", buf_fail_human.getvalue())
            self.assertIn("Trust Score:", buf_fail_human.getvalue())

            pass_v = Path(tmp) / "pass_verdict.json"
            pass_v.write_text(
                json.dumps(_make_verdict({g: 18 for g in CRITIC_GATES}, draft_sha256=sha)),
                encoding="utf-8",
            )
            buf_pass_json = io.StringIO()
            with redirect_stdout(buf_pass_json):
                rc_gp = cli_main(
                    [
                        "critic",
                        "grade",
                        str(good_draft),
                        "--verdict",
                        str(pass_v),
                        "--article-id",
                        "cli-demo",
                        "--memory-dir",
                        str(mem),
                        "--builder-model",
                        "gemini-2.5-pro",
                        "--critic-model",
                        "claude-opus-4",
                        "--json",
                    ]
                )
            self.assertEqual(rc_gp, 0, msg=buf_pass_json.getvalue())
            gp_payload = json.loads(buf_pass_json.getvalue())
            self.assertTrue(gp_payload["publish_ready"])
            self.assertEqual(gp_payload["iteration"], 2)

            stale_v = Path(tmp) / "stale_verdict.json"
            stale_v.write_text(
                json.dumps(_make_verdict({g: 19 for g in CRITIC_GATES}, draft_sha256="f" * 64)),
                encoding="utf-8",
            )
            buf_stale = io.StringIO()
            with redirect_stdout(buf_stale), redirect_stderr(io.StringIO()):
                rc_stale = cli_main(
                    [
                        "critic",
                        "grade",
                        str(good_draft),
                        "--verdict",
                        str(stale_v),
                        "--json",
                    ]
                )
            self.assertEqual(rc_stale, 2)
            self.assertEqual(json.loads(buf_stale.getvalue())["error_code"], "STALE_VERDICT")

            # 4. glowworm critic history
            buf_hist = io.StringIO()
            with redirect_stdout(buf_hist):
                rc_hist = cli_main(["critic", "history", "cli-demo", "--memory-dir", str(mem), "--json"])
            self.assertEqual(rc_hist, 0)
            hist_payload = json.loads(buf_hist.getvalue())
            self.assertEqual(len(hist_payload["rounds"]), 2)
            self.assertTrue(hist_payload["rounds"][1]["publish_ready"])
            self.assertEqual(hist_payload["best_iteration"], 2)
            self.assertEqual(hist_payload["best_writing_score"], 90)
            self.assertFalse(hist_payload["latest_regressed"])

    def test_critic_grade_and_history_detect_score_regression_and_track_best_round(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            mem.mkdir()

            d1 = PASSING_EXEC_DRAFT + "\n<!-- round 1 -->\n"
            d2 = PASSING_EXEC_DRAFT + "\n<!-- round 2 -->\n"
            d3 = PASSING_EXEC_DRAFT + "\n<!-- round 3 -->\n"
            d4 = PASSING_EXEC_DRAFT + "\n<!-- round 4 -->\n"

            # Round 1: 72 (Gate 4 fail) -> no prior round, not regressed
            v1 = _make_verdict(
                {
                    "gate_1_hook_and_thesis": 15,
                    "gate_2_structure_and_scannability": 15,
                    "gate_3_voice_and_concision": 14,
                    "gate_4_proof_and_ecosystem": 13,
                    "gate_5_trust_and_close": 15,
                },
                draft_sha256=compute_draft_sha256(d1),
            )
            r1 = grade_critic_verdict(d1, json.dumps(v1), article_id="reg-test", memory_dir=mem)
            self.assertIsNone(r1.previous_writing_score)
            self.assertIsNone(r1.score_delta_from_previous)
            self.assertFalse(r1.score_regressed)
            self.assertFalse(r1.all_gates_passed)
            self.assertEqual(r1.best_iteration, 1)
            self.assertEqual(r1.best_writing_score, 72)
            self.assertEqual(r1.best_draft_sha256, r1.draft_sha256)

            # Round 2: 83 (all gates pass) -> improved +11, new best
            v2 = _make_verdict(
                {
                    "gate_1_hook_and_thesis": 17,
                    "gate_2_structure_and_scannability": 16,
                    "gate_3_voice_and_concision": 17,
                    "gate_4_proof_and_ecosystem": 15,
                    "gate_5_trust_and_close": 18,
                },
                draft_sha256=compute_draft_sha256(d2),
            )
            r2 = grade_critic_verdict(d2, json.dumps(v2), article_id="reg-test", memory_dir=mem)
            self.assertEqual(r2.previous_writing_score, 72)
            self.assertEqual(r2.score_delta_from_previous, 11)
            self.assertFalse(r2.score_regressed)
            self.assertTrue(r2.all_gates_passed)
            self.assertEqual(r2.best_iteration, 2)
            self.assertEqual(r2.best_writing_score, 83)
            self.assertEqual(r2.best_draft_sha256, r2.draft_sha256)

            # Round 3: 81 -> REGRESSED (-2 vs Round 2, best stays Round 2 at 83)
            v3 = _make_verdict(
                {
                    "gate_1_hook_and_thesis": 17,
                    "gate_2_structure_and_scannability": 16,
                    "gate_3_voice_and_concision": 16,
                    "gate_4_proof_and_ecosystem": 15,
                    "gate_5_trust_and_close": 17,
                },
                draft_sha256=compute_draft_sha256(d3),
            )
            r3 = grade_critic_verdict(d3, json.dumps(v3), article_id="reg-test", memory_dir=mem)
            self.assertEqual(r3.previous_writing_score, 83)
            self.assertEqual(r3.score_delta_from_previous, -2)
            self.assertTrue(r3.score_regressed)
            self.assertEqual(r3.best_iteration, 2)
            self.assertEqual(r3.best_writing_score, 83)
            self.assertEqual(r3.best_draft_sha256, r2.draft_sha256)
            r3_dict = r3.to_dict()
            self.assertTrue(r3_dict["score_regressed"])
            self.assertEqual(r3_dict["best_iteration"], 2)
            self.assertEqual(r3_dict["best_writing_score"], 83)
            self.assertEqual(r3_dict["score_delta_from_previous"], -2)

            # Round 4 (dry-run persist_history=False): 82 (+1 vs Round 3, STILL below best 83 -> regressed!)
            v4 = _make_verdict(
                {
                    "gate_1_hook_and_thesis": 17,
                    "gate_2_structure_and_scannability": 16,
                    "gate_3_voice_and_concision": 16,
                    "gate_4_proof_and_ecosystem": 16,
                    "gate_5_trust_and_close": 17,
                },
                draft_sha256=compute_draft_sha256(d4),
            )
            r4 = grade_critic_verdict(
                d4,
                json.dumps(v4),
                article_id="reg-test",
                memory_dir=mem,
                persist_history=False,
            )
            self.assertEqual(r4.previous_writing_score, 81)
            self.assertEqual(r4.score_delta_from_previous, 1)
            self.assertTrue(r4.score_regressed)
            self.assertEqual(r4.best_iteration, 2)
            self.assertEqual(r4.best_writing_score, 83)

            # CLI human-readable history reports Best Round and REGRESSED marker
            buf_txt = io.StringIO()
            with redirect_stdout(buf_txt):
                rc = cli_main(["critic", "history", "reg-test", "--memory-dir", str(mem)])
            self.assertEqual(rc, 0)
            hist_txt = buf_txt.getvalue()
            self.assertIn("Best Round: Round 2 (83/100 B", hist_txt)
            self.assertIn("REGRESSED", hist_txt)

    def test_summarize_critic_history_tiebreaks_zero_bool_and_human_grade_trends(self) -> None:
        def _round(
            iteration: int,
            writing: object,
            trust: object = 95,
            lint_passed: bool = True,
            sha: str = "a" * 64,
        ) -> CriticRound:
            return CriticRound(
                iteration=iteration,
                recorded_at="2026-12-03T18:00:00Z",
                draft_sha256=sha,
                builder_model="gemini-4",
                critic_model="claude-opus",
                cross_family=True,
                lint_passed=lint_passed,
                trust_score={"score": trust, "grade": "A"},
                writing_score={"score": writing, "grade": "F" if writing == 0 else "B-"},
                publish_ready=False,
                escalate_to_human=False,
            )

        # 1. Tie-breaking: prefer lint_passed=True, then higher trust_score, then latest iteration
        tied_lint = summarize_critic_history([_round(1, 82, 99, False, "1" * 64), _round(2, 82, 90, True, "2" * 64)])
        self.assertEqual(tied_lint["best_iteration"], 2)
        self.assertEqual(tied_lint["best_draft_sha256"], "2" * 64)
        self.assertFalse(tied_lint["latest_regressed"])

        tied_trust = summarize_critic_history([_round(1, 82, 92, True, "1" * 64), _round(2, 82, 98, True, "2" * 64)])
        self.assertEqual(tied_trust["best_iteration"], 2)

        tied_iter = summarize_critic_history([_round(1, 82, 95, True, "1" * 64), _round(2, 82, 95, True, "2" * 64)])
        self.assertEqual(tied_iter["best_iteration"], 2)

        # 2. Score 0 is preserved (never truthiness-dropped) and bool-as-int is rejected
        zero_summary = summarize_critic_history([_round(1, 0, 90, True, "0" * 64)])
        self.assertEqual(zero_summary["best_iteration"], 1)
        self.assertEqual(zero_summary["best_writing_score"], 0)
        self.assertEqual(zero_summary["best_writing_grade"], "F")
        self.assertFalse(zero_summary["latest_regressed"])

        bool_vs_zero = summarize_critic_history(
            [_round(1, True, 90, True, "t" * 64), _round(2, 0, 90, True, "0" * 64)]
        )
        # bool True falls back to -1 in _safe_score_int so real score 0 wins cleanly
        self.assertEqual(bool_vs_zero["best_iteration"], 2)
        self.assertEqual(bool_vs_zero["best_writing_score"], 0)

        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            mem.mkdir()

            # 3. Empty history JSON exposes clean null/false summary fields
            buf_empty = io.StringIO()
            with redirect_stdout(buf_empty):
                rc_empty = cli_main(["critic", "history", "no-rounds", "--memory-dir", str(mem), "--json"])
            self.assertEqual(rc_empty, 0)
            empty_payload = json.loads(buf_empty.getvalue())
            self.assertIsNone(empty_payload["best_iteration"])
            self.assertIsNone(empty_payload["best_writing_score"])
            self.assertIsNone(empty_payload["best_writing_grade"])
            self.assertIsNone(empty_payload["best_draft_sha256"])
            self.assertFalse(empty_payload["latest_regressed"])

            # 4. Human-readable `critic grade` Trend lines (improved + regressed)
            draft_path = Path(tmp) / "draft.md"
            draft_path.write_text(PASSING_EXEC_DRAFT, encoding="utf-8")
            sha = compute_draft_sha256(PASSING_EXEC_DRAFT)

            v_r1 = Path(tmp) / "v1.json"
            v_r1.write_text(
                json.dumps(_make_verdict({g: 15 for g in CRITIC_GATES}, draft_sha256=sha)),
                encoding="utf-8",
            )
            with redirect_stdout(io.StringIO()):
                cli_main(
                    ["critic", "grade", str(draft_path), "--verdict", str(v_r1), "--article-id", "trend-demo", "--memory-dir", str(mem)]
                )

            v_r2 = Path(tmp) / "v2.json"
            v_r2.write_text(
                json.dumps(_make_verdict({g: 17 for g in CRITIC_GATES}, draft_sha256=sha)),
                encoding="utf-8",
            )
            buf_r2 = io.StringIO()
            with redirect_stdout(buf_r2):
                cli_main(
                    ["critic", "grade", str(draft_path), "--verdict", str(v_r2), "--article-id", "trend-demo", "--memory-dir", str(mem)]
                )
            self.assertIn("Trend: +10 vs Round 1 (best: Round 2 at 85/100)", buf_r2.getvalue())

            v_r3 = Path(tmp) / "v3.json"
            v_r3.write_text(
                json.dumps(_make_verdict({g: 16 for g in CRITIC_GATES}, draft_sha256=sha)),
                encoding="utf-8",
            )
            buf_r3 = io.StringIO()
            with redirect_stdout(buf_r3):
                cli_main(
                    ["critic", "grade", str(draft_path), "--verdict", str(v_r3), "--article-id", "trend-demo", "--memory-dir", str(mem)]
                )
            self.assertIn(f"Trend: REGRESSED (-5 vs Round 2; best: Round 2 at 85/100, sha={sha[:12]})", buf_r3.getvalue())

    def test_review_hardening_error_contracts_and_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. OSError during save_critic_history (memory_dir is a regular file) -> exit 2 JSON error
            not_a_dir = Path(tmp) / "file_blocking_dir"
            not_a_dir.write_text("blocker", encoding="utf-8")
            good_draft = Path(tmp) / "good.md"
            good_draft.write_text(PASSING_EXEC_DRAFT, encoding="utf-8")
            pass_v = Path(tmp) / "pass_verdict.json"
            pass_v.write_text(
                json.dumps(_make_verdict({g: 18 for g in CRITIC_GATES})),
                encoding="utf-8",
            )
            buf_err = io.StringIO()
            with redirect_stdout(buf_err), redirect_stderr(io.StringIO()):
                rc = cli_main(
                    [
                        "critic",
                        "grade",
                        str(good_draft),
                        "--verdict",
                        str(pass_v),
                        "--article-id",
                        "demo",
                        "--memory-dir",
                        str(not_a_dir),
                        "--json",
                    ]
                )
            self.assertEqual(rc, 2)
            err_payload = json.loads(buf_err.getvalue())
            self.assertFalse(err_payload["ok"])
            self.assertEqual(err_payload["error_code"], "HISTORY_SAVE_ERROR")

            # 2. Explicit empty article_id="" fails fast with INVALID_ARTICLE_ID
            with self.assertRaises(CriticError) as ctx:
                build_critic_packet(PASSING_EXEC_DRAFT, article_id="")
            self.assertEqual(ctx.exception.code, "INVALID_ARTICLE_ID")

            # 3. Suggested Smart Canvas chip skipped from base prose while still counted
            doc_sug_chip = {
                "documentId": "doc-chip",
                "title": "Chip Test",
                "body": {
                    "content": [
                        {
                            "paragraph": {
                                "elements": [
                                    {"textRun": {"content": "Base text. "}},
                                    {
                                        "person": {
                                            "personProperties": {"name": "Suggested Person"},
                                            "suggestedInsertionIds": ["sug-chip-1"],
                                        }
                                    },
                                    {"textRun": {"content": "\n"}},
                                ]
                            }
                        }
                    ]
                },
            }
            ext = extract_gdoc_body(doc_sug_chip)
            self.assertNotIn("Suggested Person", ext.markdown_text)
            self.assertEqual(ext.smart_chips_count, 1)
            self.assertEqual(ext.unresolved_suggestions_count, 1)

            # 4. Non-list truthy replies in untrusted comments JSON handled safely
            malformed_comments = [
                {
                    "id": "c-weird",
                    "author": {"displayName": "Reviewer"},
                    "content": "Check intro.",
                    "resolved": False,
                    "replies": 123,
                }
            ]
            parsed = parse_gdoc_comments(malformed_comments)
            self.assertEqual(len(parsed), 1)
            self.assertEqual(parsed[0].replies, [])

    def test_two_chair_packets_dual_grading_board_unwrap_and_cli(self) -> None:
        from glowworm.critic import (
            TECHNICAL_CHAIR_GATES,
            WRITING_CHAIR_GATES,
            grade_dual_chair_verdicts,
        )

        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            ledger, _ = init_ledger("dual-chair-demo", memory_dir=mem)
            ingest_source(ledger, "gdoc://demo/root", PASSING_EXEC_DRAFT, role="root_draft")
            save_ledger(ledger, memory_dir=mem)

            sha = compute_draft_sha256(PASSING_EXEC_DRAFT)
            tech_pkt = build_critic_packet(
                PASSING_EXEC_DRAFT,
                ledger=ledger,
                memory_dir=mem,
                chair="technical",
                builder_model="gemini-4-neon-medium",
                critic_model="claude-opus-5.5-high",
            )
            writing_pkt = build_critic_packet(
                PASSING_EXEC_DRAFT,
                ledger=ledger,
                memory_dir=mem,
                chair="writing",
                builder_model="gemini-4-neon-medium",
                critic_model="gemini-4-neon-high",
            )
            self.assertEqual(tech_pkt.chair, "technical")
            self.assertEqual(writing_pkt.chair, "writing")
            self.assertEqual(tech_pkt.verdict_schema["required_gates"], list(TECHNICAL_CHAIR_GATES))
            self.assertEqual(writing_pkt.verdict_schema["required_gates"], list(WRITING_CHAIR_GATES))
            self.assertEqual(tech_pkt.verdict_schema["chair_max_score"], 40)
            self.assertEqual(writing_pkt.verdict_schema["chair_max_score"], 60)
            self.assertIn("FORBIDDEN", tech_pkt.blind_instructions)
            self.assertIn("FORBIDDEN", writing_pkt.blind_instructions)

            tech_verdict = {
                "draft_sha256": sha,
                "critic_model": "claude-opus-5.5-high",
                "gates": {
                    "gate_4_proof_and_ecosystem": {
                        "score": 18,
                        "status": "pass",
                        "rationale": "All metrics grounded accurately.",
                        "evidence_quotes": ["Latency drops 15% on paid tiers."],
                    },
                    "gate_5_trust_and_close": {
                        "score": 18,
                        "status": "pass",
                        "rationale": "Defaults and governance accurate.",
                        "evidence_quotes": ["Audit logs track every run."],
                    },
                },
                "blocking_findings": [
                    {
                        "gate": "gate_4_proof_and_ecosystem",
                        "severity": "warning",
                        "issue": "Clarify tier scope.",
                        "fix": "Name paid tier explicitly.",
                    }
                ],
                "summary": "Technically sound (36/40).",
            }
            writing_verdict = {
                "draft_sha256": sha,
                "critic_model": "gemini-4-neon-high",
                "gates": {
                    "gate_1_hook_and_thesis": {
                        "score": 18,
                        "status": "pass",
                        "rationale": "Crisp opening hook.",
                        "evidence_quotes": ["Work now starts with governed orchestration."],
                    },
                    "gate_2_structure_and_scannability": {
                        "score": 18,
                        "status": "pass",
                        "rationale": "Prose-majority flow with clean pacing.",
                        "evidence_quotes": ["Built on our foundation"],
                    },
                    "gate_3_voice_and_concision": {
                        "score": 18,
                        "status": "pass",
                        "rationale": "Human cadence and clear authority.",
                        "evidence_quotes": ["We built this workflow"],
                    },
                },
                "blocking_findings": [
                    {
                        "gate": "gate_3_voice_and_concision",
                        "severity": "warning",
                        "issue": "Trim one extra adjective.",
                        "fix": "Drop 'seamless'.",
                    }
                ],
                "summary": "Strong human voice (54/60).",
            }

            # Raw Swarm read_board envelope with timestamp headers + @coordinator [done] + code fence containing BOTH chairs!
            raw_board_dump = (
                "Created At: 2026-12-05T11:46:52-08:00\n"
                "Completed At: 2026-12-05T11:46:54-08:00\n"
                + json.dumps(
                    {
                        "messages": [
                            {
                                "seq": 5,
                                "agent": "tech-critic-r1",
                                "text": "@coordinator [done]\n```json\n" + json.dumps(tech_verdict) + "\n```",
                            },
                            {
                                "seq": 6,
                                "agent": "writing-critic-r1",
                                "text": "@coordinator [done] " + json.dumps(writing_verdict),
                            },
                        ],
                        "head": 6,
                    }
                )
            )
            res = grade_dual_chair_verdicts(
                PASSING_EXEC_DRAFT,
                raw_board_dump,
                raw_board_dump,
                ledger=ledger,
                memory_dir=mem,
                builder_model="gemini-4-neon-medium",
                tech_critic_model="claude-opus-5.5-high",
                writing_critic_model="gemini-4-neon-high",
            )
            self.assertTrue(res.publish_ready)
            self.assertEqual(res.chair_mode, "dual")
            self.assertEqual(res.writing_score.score, 90)
            self.assertEqual(res.tech_chair_score, 36)
            self.assertEqual(res.writing_chair_score, 54)
            self.assertEqual(res.tech_critic_model, "claude-opus-5.5-high")
            self.assertEqual(res.writing_critic_model, "gemini-4-neon-high")
            self.assertTrue(res.cross_family)
            self.assertEqual(res.blocking_findings[0].gate, "gate_4_proof_and_ecosystem")

            # Chair boundary enforcement: Chair 1 returning a writing gate fails strictly
            bad_tech = dict(tech_verdict)
            bad_tech["gates"] = {**tech_verdict["gates"], "gate_1_hook_and_thesis": writing_verdict["gates"]["gate_1_hook_and_thesis"]}
            with self.assertRaises(CriticError) as bad_ctx:
                grade_dual_chair_verdicts(
                    PASSING_EXEC_DRAFT,
                    json.dumps(bad_tech),
                    json.dumps(writing_verdict),
                    persist_history=False,
                )
            self.assertEqual(bad_ctx.exception.code, "INVALID_VERDICT")

            # Hard-fail cap (<14 on any chair gate caps combined score at 79/C+)
            low_tech = json.loads(json.dumps(tech_verdict))
            low_tech["gates"]["gate_4_proof_and_ecosystem"]["score"] = 12
            low_tech["gates"]["gate_4_proof_and_ecosystem"]["status"] = "fail"
            res_cap = grade_dual_chair_verdicts(
                PASSING_EXEC_DRAFT,
                json.dumps(low_tech),
                json.dumps(writing_verdict),
                persist_history=False,
            )
            self.assertFalse(res_cap.publish_ready)
            self.assertEqual(res_cap.writing_score.score, 79)
            self.assertEqual(res_cap.writing_score.grade_cap, 79)

            # CLI packet --chair + grade --tech-verdict --writing-verdict
            draft_file = Path(tmp) / "draft.md"
            draft_file.write_text(PASSING_EXEC_DRAFT, encoding="utf-8")
            board_file = Path(tmp) / "board_out.txt"
            board_file.write_text(raw_board_dump, encoding="utf-8")
            tech_pkt_out = Path(tmp) / "tech_pkt.json"

            p_buf = io.StringIO()
            with redirect_stdout(p_buf):
                rc_p = cli_main(
                    [
                        "critic", "packet", str(draft_file),
                        "--cuts", "dual-chair-demo", "--memory-dir", str(mem),
                        "--chair", "technical", "--out", str(tech_pkt_out), "--json",
                    ]
                )
            self.assertEqual(rc_p, 0)
            self.assertEqual(json.loads(p_buf.getvalue())["chair"], "technical")

            g_buf = io.StringIO()
            with redirect_stdout(g_buf):
                rc_g = cli_main(
                    [
                        "critic", "grade", str(draft_file),
                        "--cuts", "dual-chair-demo", "--memory-dir", str(mem),
                        "--tech-verdict", str(board_file),
                        "--writing-verdict", str(board_file),
                        "--builder-model", "gemini-4-neon-medium",
                        "--json",
                    ]
                )
            self.assertEqual(rc_g, 0)
            g_data = json.loads(g_buf.getvalue())
            self.assertEqual(g_data["chair_mode"], "dual")
            self.assertEqual(g_data["writing_score"]["score"], 90)

            # Invalid CLI flag combinations rejected with exit code 2
            bad_buf = io.StringIO()
            with redirect_stdout(bad_buf):
                rc_bad = cli_main(
                    ["critic", "grade", str(draft_file), "--tech-verdict", str(board_file), "--json"]
                )
            self.assertEqual(rc_bad, 2)

    def test_intake_preserves_hyperlinks_coalesces_split_runs_and_supports_tab_title_fallback(self) -> None:
        doc_with_links = {
            "documentId": "doc-links",
            "title": "Smart Robots Article C",
            "body": {
                "content": [
                    {
                        "paragraph": {
                            "paragraphStyle": {"namedStyleType": "HEADING_1"},
                            "elements": [{"textRun": {"content": "Building Smarter Robots\n"}}],
                        }
                    },
                    {
                        "paragraph": {
                            "elements": [
                                {"textRun": {"content": "Based on "}},
                                {
                                    "textRun": {
                                        "content": "SynthDemo-RL ",
                                        "textStyle": {"link": {"url": "https://arxiv.org/abs/2609.21650"}},
                                    }
                                },
                                {"textRun": {"content": "running on "}},
                                {
                                    "textRun": {
                                        "content": "Google ",
                                        "textStyle": {"bold": True, "link": {"url": "https://cloud.google.com"}},
                                    }
                                },
                                {
                                    "textRun": {
                                        "content": "Cloud",
                                        "textStyle": {"link": {"url": "https://cloud.google.com"}},
                                    }
                                },
                                {"textRun": {"content": " and avoiding "}},
                                {
                                    "textRun": {
                                        "content": "unsafe-link",
                                        "textStyle": {"link": {"url": "javascript:alert(1)"}},
                                    }
                                },
                                {"textRun": {"content": ".\n"}},
                            ]
                        }
                    },
                ]
            },
        }
        res = intake_gdoc(doc_with_links, tab_selector="t.0", tab_title="Draft A (Alex)")
        md = res.extract.markdown_text
        self.assertIn("Based on [SynthDemo-RL](https://arxiv.org/abs/2609.21650) running on [Google Cloud](https://cloud.google.com) and avoiding unsafe-link.", md)
        self.assertNotIn("javascript:", md)
        self.assertEqual(res.extract.tab_title, "Draft A (Alex)")
        self.assertEqual(res.glowworm_tab.target_tab_title, "Draft A (Alex) (glowworm)")

        with tempfile.TemporaryDirectory() as tmp:
            doc_path = Path(tmp) / "doc.json"
            doc_path.write_text(json.dumps(doc_with_links), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(
                    [
                        "intake", "gdocs",
                        "--doc-json", str(doc_path),
                        "--tab", "t.0",
                        "--tab-title", "Draft A (Alex)",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["glowworm_tab"]["target_tab_title"], "Draft A (Alex) (glowworm)")
            self.assertIn("[SynthDemo-RL](https://arxiv.org/abs/2609.21650)", payload["extract"]["markdown_text"])

    def test_read_board_unwrap_prefers_matching_draft_sha256_and_handles_prose_wrappers(self) -> None:
        draft_v2 = PASSING_EXEC_DRAFT
        sha_v2 = compute_draft_sha256(draft_v2)
        sha_v1 = "0" * 64

        def _make_chair_payload(gates: tuple[str, ...], sha: str, score: int, model: str) -> dict:
            return {
                "draft_sha256": sha,
                "critic_model": model,
                "gates": {
                    g: {
                        "score": score,
                        "status": "pass",
                        "rationale": f"Verified {g}.",
                        "evidence_quotes": ["Vertex AI Agent Builder"],
                    }
                    for g in gates
                },
                "blocking_findings": [],
                "summary": f"Checked {sha[:6]}",
            }

        tech_v1 = _make_chair_payload(TECHNICAL_CHAIR_GATES, sha_v1, 15, "gemini-3.1-pro")
        writing_v1 = _make_chair_payload(WRITING_CHAIR_GATES, sha_v1, 15, "claude-opus-4.6")
        tech_v2 = _make_chair_payload(TECHNICAL_CHAIR_GATES, sha_v2, 18, "gemini-3.1-pro")
        writing_v2 = _make_chair_payload(WRITING_CHAIR_GATES, sha_v2, 19, "claude-opus-4.6")

        # Multi-round board dump where Round 2 appears BEFORE a stale Round 1 message (e.g., newest-first
        # or late stale repost), plus multi-@mention + prose + fenced JSON + trailing commentary wrappers.
        board_newest_first = (
            "Created At: 2026-12-05T12:00:00Z\n"
            "Completed At: 2026-12-05T12:00:01Z\n"
            + json.dumps(
                {
                    "messages": [
                        {
                            "seq": 1,
                            "text": (
                                "@coordinator @builder [done] Here is the fresh Technical Chair verdict:\n"
                                "```json\n"
                                + json.dumps(tech_v2)
                                + "\n```\nLet me know if you need another pass!"
                            ),
                        },
                        {
                            "seq": 2,
                            "text": (
                                "@coordinator [done] Writing Chair verdict: "
                                + json.dumps(writing_v2)
                                + " All done."
                            ),
                        },
                        {
                            "seq": 3,
                            "text": "@coordinator [done] " + json.dumps(tech_v1),
                        },
                        {
                            "seq": 4,
                            "text": "@coordinator [done] " + json.dumps(writing_v1),
                        },
                    ]
                }
            )
        )
        res = grade_dual_chair_verdicts(
            draft_v2,
            board_newest_first,
            board_newest_first,
            builder_model="gemini-3.1-pro",
            persist_history=False,
        )
        self.assertEqual(res.tech_chair_score, 36)
        self.assertEqual(res.writing_chair_score, 57)
        self.assertEqual(res.writing_score.score, 93)

        # When ONLY stale Round 1 verdicts exist on the board, STALE_VERDICT must still be raised.
        board_only_stale = json.dumps(
            {
                "messages": [
                    {"seq": 1, "text": "@coordinator [done] " + json.dumps(tech_v1)},
                    {"seq": 2, "text": "@coordinator [done] " + json.dumps(writing_v1)},
                ]
            }
        )
        with self.assertRaises(CriticError) as ctx:
            grade_dual_chair_verdicts(draft_v2, board_only_stale, board_only_stale, persist_history=False)
        self.assertEqual(ctx.exception.code, "STALE_VERDICT")

    def test_two_chair_cross_gate_error_message_cli_model_guards_and_history_validation(self) -> None:
        draft = PASSING_EXEC_DRAFT
        sha = compute_draft_sha256(draft)

        tech_cross = {
            "draft_sha256": sha,
            "gates": {
                g: {
                    "score": 18,
                    "status": "pass",
                    "rationale": "Checked.",
                    "evidence_quotes": ["Vertex AI Agent Builder"],
                }
                for g in TECHNICAL_CHAIR_GATES
            },
            "blocking_findings": [
                {
                    "gate": "gate_3_voice_and_concision",
                    "severity": "error",
                    "issue": "Voice belongs to Chair 2.",
                    "fix": "Do not report Chair 2 gates from Chair 1.",
                }
            ],
            "summary": "Cross-chair leakage.",
        }
        writing_ok = {
            "draft_sha256": sha,
            "gates": {
                g: {
                    "score": 18,
                    "status": "pass",
                    "rationale": "Checked.",
                    "evidence_quotes": ["Vertex AI Agent Builder"],
                }
                for g in WRITING_CHAIR_GATES
            },
            "blocking_findings": [],
            "summary": "OK.",
        }
        with self.assertRaises(CriticError) as ctx:
            grade_dual_chair_verdicts(
                draft,
                json.dumps(tech_cross),
                json.dumps(writing_ok),
                persist_history=False,
            )
        self.assertEqual(ctx.exception.code, "INVALID_VERDICT")
        self.assertIn("not an allowed gate for this chair", ctx.exception.message)

        # CriticRound.from_dict strict validation for chair_mode and chair scores
        base_round = {
            "iteration": 1,
            "recorded_at": "2026-12-05T12:00:00Z",
            "draft_sha256": sha,
            "trust_score": {"score": 95},
            "writing_score": {"score": 90},
            "blocking_findings": [],
        }
        for bad_patch in (
            {"chair_mode": "triple"},
            {"chair_mode": 123},
            {"tech_chair_score": "36"},
            {"tech_chair_score": True},
            {"writing_chair_score": False},
        ):
            with self.assertRaises(CriticError) as r_ctx:
                CriticRound.from_dict({**base_round, **bad_patch})
            self.assertEqual(r_ctx.exception.code, "CORRUPT_CRITIC_HISTORY")

        # CLI guards: reject --critic-model in Two-Chair mode and --tech-critic-model in single mode
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            draft_file = tmp_path / "draft.md"
            draft_file.write_text(draft, encoding="utf-8")
            tech_file = tmp_path / "tech.json"
            tech_ok = {**tech_cross, "blocking_findings": []}
            tech_file.write_text(json.dumps(tech_ok), encoding="utf-8")
            writing_file = tmp_path / "writing.json"
            writing_file.write_text(json.dumps(writing_ok), encoding="utf-8")
            combined_file = tmp_path / "combined.json"
            combined_file.write_text(
                json.dumps(
                    {
                        "draft_sha256": sha,
                        "gates": {**tech_ok["gates"], **writing_ok["gates"]},
                        "blocking_findings": [],
                        "summary": "Combined.",
                    }
                ),
                encoding="utf-8",
            )

            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = cli_main(
                    [
                        "critic", "grade", str(draft_file),
                        "--tech-verdict", str(tech_file),
                        "--writing-verdict", str(writing_file),
                        "--critic-model", "gemini-3.1-pro",
                        "--json",
                    ]
                )
            self.assertEqual(rc1, 2)
            self.assertEqual(json.loads(buf1.getvalue())["error_code"], "INVALID_ARGUMENTS")

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main(
                    [
                        "critic", "grade", str(draft_file),
                        "--verdict", str(combined_file),
                        "--tech-critic-model", "gemini-3.1-pro",
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 2)
            self.assertEqual(json.loads(buf2.getvalue())["error_code"], "INVALID_ARGUMENTS")

    def test_intake_to_export_round_trip_with_parentheses_in_url_and_brackets_in_anchor(self) -> None:
        doc = {
            "documentId": "doc-roundtrip",
            "title": "Edge-Case Links",
            "body": {
                "content": [
                    {
                        "paragraph": {
                            "paragraphStyle": {"namedStyleType": "HEADING_2"},
                            "elements": [
                                {"textRun": {"content": "See "}},
                                {
                                    "textRun": {
                                        "content": "Benchmark [v2] Report",
                                        "textStyle": {
                                            "link": {
                                                "url": "https://en.wikipedia.org/wiki/Python_(programming_language)"
                                            }
                                        },
                                    }
                                },
                                {"textRun": {"content": "\n"}},
                            ],
                        }
                    },
                    {
                        "paragraph": {
                            "elements": [
                                {"textRun": {"content": "Read "}},
                                {
                                    "textRun": {
                                        "content": "Benchmark [v2] Report",
                                        "textStyle": {
                                            "link": {
                                                "url": "https://example.com/path/item_(1)_odd)"
                                            }
                                        },
                                    }
                                },
                                {"textRun": {"content": " today.\n"}},
                            ]
                        }
                    },
                ]
            },
        }
        extracted_md = intake_gdoc(doc).extract.markdown_text
        self.assertIn(
            r"[Benchmark \[v2\] Report](https://example.com/path/item_%281%29_odd%29)",
            extracted_md,
        )
        self.assertIn(
            r"[Benchmark \[v2\] Report](https://en.wikipedia.org/wiki/Python_%28programming_language%29)",
            extracted_md,
        )

        ops = markdown_to_gdocs_batch(extracted_md, spacer_paragraphs=False)
        heading_ops = [op for op in ops if op.get("op") == "heading"]
        self.assertEqual(len(heading_ops), 1)
        self.assertEqual(heading_ops[0]["text"], "See Benchmark [v2] Report")

        rich_ops = [op for op in ops if op.get("op") == "rich-text"]
        self.assertEqual(len(rich_ops), 1)
        runs = rich_ops[0]["runs"]
        linked_runs = [r for r in runs if "url" in r]
        self.assertEqual(len(linked_runs), 1)
        self.assertEqual(linked_runs[0]["text"], "Benchmark [v2] Report")
        self.assertEqual(linked_runs[0]["url"], "https://example.com/path/item_%281%29_odd%29")

    def test_critic_grade_orders_blocking_findings_early_and_supports_compact_json(self) -> None:
        draft = PASSING_EXEC_DRAFT
        sha = compute_draft_sha256(draft)
        verdict = {
            "draft_sha256": sha,
            "critic_model": "claude-opus-4.6",
            "gates": {
                "gate_1_hook_and_thesis": {
                    "score": 18,
                    "status": "pass",
                    "rationale": "Strong opening. " + ("Detailed commentary about hook effectiveness and framing. " * 10),
                    "evidence_quotes": ["Enterprise AI adoption is accelerating", "Vertex AI Agent Builder"],
                },
                "gate_2_structure_and_scannability": {
                    "score": 18,
                    "status": "pass",
                    "rationale": "Crisp subheads.",
                    "evidence_quotes": ["Architecture overview", "Production guardrails"],
                },
                "gate_3_voice_and_concision": {
                    "score": 12,
                    "status": "fail",
                    "rationale": "Repetitive opener cadence in section 2.",
                    "evidence_quotes": ["This sentence repeats the opening rhythm"],
                },
                "gate_4_proof_and_ecosystem": {
                    "score": 19,
                    "status": "pass",
                    "rationale": "Grounded proof.",
                    "evidence_quotes": ["42% latency reduction in benchmarks"],
                },
                "gate_5_trust_and_close": {
                    "score": 19,
                    "status": "pass",
                    "rationale": "Clear trust foundation.",
                    "evidence_quotes": ["Zero-trust VPC Service Controls"],
                },
            },
            "blocking_findings": [
                {
                    "gate": "gate_3_voice_and_concision",
                    "severity": "error",
                    "issue": "Section 2 repeats the same cadence three times.",
                    "fix": "Vary paragraph lengths and open with a concrete metric.",
                    "excerpt": "This sentence repeats the opening rhythm",
                }
            ],
            "summary": "Gate 3 failed due to cadence repetition.",
        }

        res = grade_critic_verdict(draft, json.dumps(verdict), persist_history=False)
        full_keys = list(res.to_dict().keys())
        self.assertLess(full_keys.index("blocking_findings"), full_keys.index("gates"))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            draft_file = tmp_path / "draft.md"
            draft_file.write_text(draft, encoding="utf-8")
            verdict_file = tmp_path / "verdict.json"
            verdict_file.write_text(json.dumps(verdict), encoding="utf-8")

            full_buf = io.StringIO()
            with redirect_stdout(full_buf):
                rc_full = cli_main(["critic", "grade", str(draft_file), "--verdict", str(verdict_file), "--json"])
            self.assertEqual(rc_full, 1)

            compact_buf = io.StringIO()
            with redirect_stdout(compact_buf):
                rc_compact = cli_main(
                    ["critic", "grade", str(draft_file), "--verdict", str(verdict_file), "--compact", "--json"]
                )
            self.assertEqual(rc_compact, 1)
            compact_str = compact_buf.getvalue()
            self.assertLess(len(compact_str), len(full_buf.getvalue()))

            compact_data = json.loads(compact_str)
            self.assertEqual(len(compact_data["blocking_findings"]), 1)
            # Passing gates omit evidence_quotes and trim verbose rationale; failing gate preserves evidence_quotes
            self.assertNotIn("evidence_quotes", compact_data["gates"]["gate_1_hook_and_thesis"])
            self.assertLessEqual(len(compact_data["gates"]["gate_1_hook_and_thesis"]["rationale"]), 225)
            self.assertNotIn("category_deductions", compact_data["trust_score"])
            self.assertEqual(
                compact_data["gates"]["gate_3_voice_and_concision"]["evidence_quotes"],
                ["This sentence repeats the opening rhythm"],
            )

    def test_critic_check_chair_staggered_workflow_and_read_only_history(self) -> None:
        draft = PASSING_EXEC_DRAFT
        sha = compute_draft_sha256(draft)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mem = tmp_path / "mem"
            mem.mkdir()
            draft_file = tmp_path / "draft.md"
            draft_file.write_text(draft, encoding="utf-8")

            # 1. Technical Chair with error finding -> exit 1, revise_before_next_chair, does NOT write critic.json
            tech_fail = {
                "draft_sha256": sha,
                "critic_model": "claude-opus",
                "gates": {
                    "gate_4_proof_and_ecosystem": {
                        "score": 15,
                        "status": "pass",
                        "rationale": "Missing benchmark scoping.",
                        "evidence_quotes": ["benchmark"],
                    },
                    "gate_5_trust_and_close": {
                        "score": 14,
                        "status": "pass",
                        "rationale": "Missing safety guardrails.",
                        "evidence_quotes": ["trust"],
                    },
                },
                "blocking_findings": [
                    {
                        "gate": "gate_5_trust_and_close",
                        "severity": "error",
                        "issue": "Missing physical safety guardrails.",
                        "fix": "Add e-stop and joint/torque limits.",
                        "excerpt": "motor commands",
                    }
                ],
                "summary": "Needs safety guardrails before prose review.",
            }
            tech_fail_file = tmp_path / "tech_fail.json"
            tech_fail_file.write_text(json.dumps(tech_fail), encoding="utf-8")

            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = cli_main(
                    [
                        "critic",
                        "check-chair",
                        str(draft_file),
                        "--chair",
                        "technical",
                        "--verdict",
                        str(tech_fail_file),
                        "--compact",
                        "--json",
                    ]
                )
            self.assertEqual(rc1, 1)
            d1 = json.loads(buf1.getvalue())
            self.assertTrue(d1["ok"])
            self.assertEqual(d1["chair"], "technical")
            self.assertEqual(d1["chair_score"], 29)
            self.assertEqual(d1["chair_max"], 40)
            self.assertFalse(d1["chair_passed"])
            self.assertEqual(d1["recommended_action"], "revise_before_next_chair")
            self.assertEqual(len(d1["blocking_findings"]), 1)
            self.assertEqual(list(mem.iterdir()), [])

            # 2. Technical Chair passes cleanly (35/40, zero errors) -> exit 0, proceed_to_writing_chair
            tech_pass = {
                "draft_sha256": sha,
                "critic_model": "claude-opus",
                "gates": {
                    "gate_4_proof_and_ecosystem": {
                        "score": 17,
                        "status": "pass",
                        "rationale": "Well scoped and linked.",
                        "evidence_quotes": ["benchmark"],
                    },
                    "gate_5_trust_and_close": {
                        "score": 18,
                        "status": "pass",
                        "rationale": "Strong safety & cost controls.",
                        "evidence_quotes": ["trust"],
                    },
                },
                "blocking_findings": [],
                "summary": "Technically sound.",
            }
            tech_pass_file = tmp_path / "tech_pass.json"
            tech_pass_file.write_text(json.dumps(tech_pass), encoding="utf-8")

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main(
                    [
                        "critic",
                        "check-chair",
                        str(draft_file),
                        "--chair",
                        "technical",
                        "--verdict",
                        str(tech_pass_file),
                        "--compact",
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 0)
            d2 = json.loads(buf2.getvalue())
            self.assertTrue(d2["chair_passed"])
            self.assertEqual(d2["chair_score"], 35)
            self.assertEqual(d2["recommended_action"], "proceed_to_writing_chair")

            # 3. Stale SHA -> exit 2
            stale = dict(tech_pass, draft_sha256="0" * 64)
            stale_file = tmp_path / "stale.json"
            stale_file.write_text(json.dumps(stale), encoding="utf-8")
            buf3 = io.StringIO()
            with redirect_stdout(buf3), redirect_stderr(io.StringIO()):
                rc3 = cli_main(
                    [
                        "critic",
                        "check-chair",
                        str(draft_file),
                        "--chair",
                        "technical",
                        "--verdict",
                        str(stale_file),
                        "--json",
                    ]
                )
            self.assertEqual(rc3, 2)

    def test_critic_compact_stays_under_shell_limit_and_links_full_report_file(self) -> None:
        draft = PASSING_EXEC_DRAFT
        sha = compute_draft_sha256(draft)
        many_warnings = [
            {
                "gate": "gate_4_proof_and_ecosystem",
                "severity": "warning",
                "issue": f"Warning {i}: " + ("Long nuanced technical fidelity caveat explaining benchmark scope " * 5),
                "fix": f"Suggested polish {i}: " + ("Restate the benchmark scope accurately in one tight clause " * 5),
                "excerpt": f"Excerpt {i}: " + ("verbatim quote snippet from draft body " * 5),
            }
            for i in range(12)
        ]
        verdict = {
            "draft_sha256": sha,
            "critic_model": "claude-opus",
            "gates": {
                "gate_1_hook_and_thesis": {"score": 19, "status": "pass", "rationale": "Strong hook. " * 25, "evidence_quotes": ["hook"]},
                "gate_2_structure_and_scannability": {"score": 18, "status": "pass", "rationale": "Clean prose. " * 25, "evidence_quotes": ["prose"]},
                "gate_3_voice_and_concision": {"score": 18, "status": "pass", "rationale": "Crisp voice. " * 25, "evidence_quotes": ["voice"]},
                "gate_4_proof_and_ecosystem": {"score": 17, "status": "pass", "rationale": "Solid proof. " * 25, "evidence_quotes": ["proof"]},
                "gate_5_trust_and_close": {"score": 17, "status": "pass", "rationale": "Good close. " * 25, "evidence_quotes": ["close"]},
            },
            "blocking_findings": many_warnings,
            "summary": "Passing draft with many minor warnings. " * 12,
        }
        tech_fail_verdict = {
            "draft_sha256": sha,
            "critic_model": "claude-opus",
            "gates": {
                "gate_4_proof_and_ecosystem": {"score": 15, "status": "pass", "rationale": "Needs fix. " * 20, "evidence_quotes": ["proof"]},
                "gate_5_trust_and_close": {"score": 14, "status": "pass", "rationale": "Needs fix. " * 20, "evidence_quotes": ["close"]},
            },
            "blocking_findings": [
                {
                    "gate": "gate_5_trust_and_close",
                    "severity": "error",
                    "issue": "CRITICAL_ERROR_MUST_SURVIVE_VERBATIM: missing e-stop guardrail.",
                    "fix": "Add hardware e-stop requirement.",
                    "excerpt": "motor commands",
                },
                *many_warnings,
            ],
            "summary": "One critical error plus 12 optional warnings.",
        }

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mem = tmp_path / "memory"
            mem.mkdir()
            draft_file = tmp_path / "draft.md"
            draft_file.write_text(draft, encoding="utf-8")
            verdict_file = tmp_path / "verdict.json"
            verdict_file.write_text(json.dumps(verdict), encoding="utf-8")
            tech_file = tmp_path / "tech_fail.json"
            tech_file.write_text(json.dumps(tech_fail_verdict), encoding="utf-8")
            chair_report_out = tmp_path / "chair_full_report.json"

            # 1. Passing grade --compact stays well under 5 KB and exposes full_report_path (memory/<id>.critic.json)
            buf_grade = io.StringIO()
            with redirect_stdout(buf_grade):
                rc_g = cli_main(
                    [
                        "critic",
                        "grade",
                        str(draft_file),
                        "--article-id",
                        "many-warn-post",
                        "--memory-dir",
                        str(mem),
                        "--verdict",
                        str(verdict_file),
                        "--compact",
                        "--json",
                    ]
                )
            self.assertEqual(rc_g, 0)
            compact_stdout = buf_grade.getvalue()
            self.assertLess(len(compact_stdout), 4800)
            gdata = json.loads(compact_stdout)
            self.assertTrue(gdata["publish_ready"])
            self.assertEqual(gdata["blocking_findings"], [])
            self.assertEqual(gdata["warnings_count"], 12)
            self.assertGreater(gdata["warnings_omitted_count"], 0)
            self.assertLessEqual(len(gdata["warnings_summary"]), 5)
            self.assertTrue(gdata["full_report_path"].endswith("many-warn-post.critic.json"))
            self.assertIn("read_file", gdata["read_file_hint"])
            # Full untruncated 12 warnings are preserved in the file on disk
            saved_hist = json.loads(Path(gdata["full_report_path"]).read_text(encoding="utf-8"))
            self.assertEqual(len(saved_hist["rounds"][0]["blocking_findings"]), 12)

            # 2. Failing check-chair --out --compact keeps ALL error findings verbatim, trims warning bloat, writes full report
            buf_chair = io.StringIO()
            with redirect_stdout(buf_chair):
                rc_c = cli_main(
                    [
                        "critic",
                        "check-chair",
                        str(draft_file),
                        "--chair",
                        "technical",
                        "--verdict",
                        str(tech_file),
                        "--out",
                        str(chair_report_out),
                        "--compact",
                        "--json",
                    ]
                )
            self.assertEqual(rc_c, 1)
            chair_stdout = buf_chair.getvalue()
            self.assertLess(len(chair_stdout), 5200)
            cdata = json.loads(chair_stdout)
            self.assertFalse(cdata["chair_passed"])
            self.assertEqual(cdata["error_findings_count"], 1)
            self.assertTrue(
                any("CRITICAL_ERROR_MUST_SURVIVE_VERBATIM" in f["issue"] for f in cdata["blocking_findings"])
            )
            self.assertEqual(cdata["warnings_count"], 12)
            self.assertGreater(cdata["warnings_omitted_count"], 0)
            self.assertEqual(cdata["full_report_path"], str(chair_report_out))
            self.assertIn("read_file", cdata["read_file_hint"])
            self.assertTrue(chair_report_out.exists())
            full_chair = json.loads(chair_report_out.read_text(encoding="utf-8"))
            self.assertEqual(len(full_chair["blocking_findings"]), 13)

            # 3. Symlinked --out and --report-out targets are rejected safely
            outside = tmp_path / "outside.json"
            outside.write_text('{"keep": true}\n', encoding="utf-8")
            sym_out = tmp_path / "sym_out.json"
            sym_out.symlink_to(outside)
            for cmd in (
                ["critic", "check-chair", str(draft_file), "--chair", "technical", "--verdict", str(tech_file), "--out", str(sym_out), "--json"],
                ["critic", "grade", str(draft_file), "--verdict", str(verdict_file), "--no-save-history", "--report-out", str(sym_out), "--json"],
            ):
                buf_sym = io.StringIO()
                with redirect_stdout(buf_sym):
                    rc_sym = cli_main(cmd)
                self.assertEqual(rc_sym, 2)
                self.assertEqual(json.loads(buf_sym.getvalue())["error_code"], "UNSAFE_OUT_PATH")
            self.assertEqual(outside.read_text(encoding="utf-8"), '{"keep": true}\n')

    def test_intake_gdocs_auto_init_one_shot_and_unique_suffix(self) -> None:
        doc_json = {
            "documentId": "1ABCdefGHI12345",
            "title": "Smart Robots Article F!",
            "revisionId": "rev-1",
            "body": {
                "content": [
                    {
                        "paragraph": {
                            "paragraphStyle": {"namedStyleType": "HEADING_1"},
                            "elements": [{"textRun": {"content": "Smart Robots Article F\n"}}],
                        }
                    },
                    {
                        "paragraph": {
                            "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                            "elements": [{"textRun": {"content": "Robotics training starts inside virtual sandboxes.\n"}}],
                        }
                    },
                ]
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mem = tmp_path / "memory"
            mem.mkdir()
            doc_file = tmp_path / "doc.json"
            doc_file.write_text(json.dumps(doc_json), encoding="utf-8")

            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = cli_main(
                    [
                        "intake",
                        "gdocs",
                        "--doc-json",
                        str(doc_file),
                        "--auto-init",
                        "--voice",
                        "executive",
                        "--unique",
                        "--memory-dir",
                        str(mem),
                        "--json",
                    ]
                )
            self.assertEqual(rc1, 0)
            d1 = json.loads(buf1.getvalue())
            self.assertTrue(d1["ok"])
            self.assertEqual(d1["article_id"], "smart-robots-article-f")
            self.assertTrue(Path(d1["ledger_path"]).exists())
            self.assertEqual(d1["source_action"], "ingested")

            # Second auto-init with --unique creates a distinct suffixed ledger without collision
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main(
                    [
                        "intake",
                        "gdocs",
                        "--doc-json",
                        str(doc_file),
                        "--auto-init",
                        "--voice",
                        "technical",
                        "--unique",
                        "--memory-dir",
                        str(mem),
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 0)
            d2 = json.loads(buf2.getvalue())
            self.assertTrue(d2["article_id"].startswith("smart-robots-article-f-"))
            self.assertTrue(Path(d2["ledger_path"]).exists())

            # Invalid doc JSON with --auto-init leaves zero orphaned ledgers behind
            bad_doc = tmp_path / "bad.json"
            bad_doc.write_text('{"not_a_doc": true}', encoding="utf-8")
            before_files = set(mem.iterdir())
            buf_bad = io.StringIO()
            with redirect_stdout(buf_bad):
                rc_bad = cli_main(
                    [
                        "intake",
                        "gdocs",
                        "--doc-json",
                        str(bad_doc),
                        "--auto-init",
                        "--memory-dir",
                        str(mem),
                        "--json",
                    ]
                )
            self.assertEqual(rc_bad, 2)
            self.assertEqual(set(mem.iterdir()), before_files)

    def test_intake_gdocs_tabs_json_detects_existing_glowworm_tab_and_slims_critic_packet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mem = tmp_path / "memory"
            # Single-tab doc JSON (like `gdocs readonly read --tab t.0 --json`)
            single_tab_doc = {
                "documentId": "DOC_TABS_TEST",
                "title": "Smart Robots Blueprint",
                "tabs": [
                    {
                        "tabProperties": {"tabId": "t.0", "title": "Draft A (Author)"},
                        "documentTab": {
                            "body": {
                                "content": [
                                    {"paragraph": {"elements": [{"textRun": {"content": "Spot VMs save up to 91%.\n"}}]}}
                                ]
                            }
                        },
                    }
                ],
            }
            # External list-tabs JSON containing the already-created (glowworm) tab
            tabs_list = [
                {"tabId": "t.0", "title": "Draft A (Author)"},
                {"tabId": "t.gw999", "title": "Draft A (Author) (glowworm)"},
            ]
            doc_path = tmp_path / "doc.json"
            tabs_path = tmp_path / "tabs.json"
            doc_path.write_text(json.dumps(single_tab_doc), encoding="utf-8")
            tabs_path.write_text(json.dumps(tabs_list), encoding="utf-8")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    [
                        "intake",
                        "gdocs",
                        "--doc-json",
                        str(doc_path),
                        "--tabs-json",
                        str(tabs_path),
                        "--tab",
                        "t.0",
                        "--auto-init",
                        "--memory-dir",
                        str(mem),
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["glowworm_tab"]["target_tab_exists"])
            self.assertEqual(payload["glowworm_tab"]["target_tab_id"], "t.gw999")
            self.assertEqual(payload["glowworm_tab"]["action"], "reuse_existing_tab")

            # Verify chair-scoped slimming strips internal hashes and omits evidence list from Writing Chair
            ledger = load_ledger(payload["article_id"], memory_dir=mem)
            add_cut(
                ledger,
                kind="evidence",
                authority="author_directive",
                source_uri="gdoc://DOC_TABS_TEST/t.0",
                excerpt="Spot VMs save up to 91%.",
                payload={"claim": "Spot VMs save up to 91%.", "metric": "91%", "qualifier": "up to"},
            )
            save_ledger(ledger, memory_dir=mem)
            pkt_tech = build_critic_packet(PASSING_EXEC_DRAFT, ledger=ledger, chair="technical", allow_unverified=True)
            pkt_write = build_critic_packet(PASSING_EXEC_DRAFT, ledger=ledger, chair="writing", allow_unverified=True)
            self.assertNotIn("paragraph_hashes", json.dumps(pkt_tech.cuts_brief))
            self.assertIn("evidence", pkt_tech.cuts_brief["binding"])
            self.assertNotIn("evidence", pkt_write.cuts_brief["binding"])
            self.assertEqual(pkt_write.cuts_brief["binding"]["evidence_count"], 1)
            self.assertIn("Gate 4", pkt_tech.rubric_text)
            self.assertNotIn("## Gate 1 (`gate_1_hook_and_thesis`)", pkt_tech.rubric_text)
            self.assertIn("Gate 1", pkt_write.rubric_text)
            self.assertNotIn("## Gate 4 (`gate_4_proof_and_ecosystem`)", pkt_write.rubric_text)


if __name__ == "__main__":
    unittest.main()
