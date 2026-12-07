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
"""Unit and integration tests for Glowworm V2 Trust Verification & B+ Scoring."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from glowworm.analyzer import analyze_markdown
from glowworm.cli import main as cli_main
from glowworm.cuts import (
    BaseVoiceConfig,
    CutLedger,
    add_cut,
    evaluate_ledger,
    ingest_source,
    init_ledger,
    resolve_effective_profile,
    save_ledger,
    transport_source,
)
from glowworm.scoring import (
    LintIssue,
    TrustScore,
    compute_trust_score,
    score_to_grade,
)
from glowworm.trust import (
    check_bias_language,
    check_modern_ai_tics,
    check_privacy_leaks,
    check_repeated_statistics,
    check_unattributed_source_copy,
    run_ledger_checks,
    run_trust_checks,
)


class TestStandaloneTrustScans(unittest.TestCase):
    def test_privacy_leaks_including_code_blocks_and_placeholder_exemptions(self) -> None:
        leaky = (
            "# Draft\n\n"
            "See go/internal-launch and who/example-user or b/12345678.\n"
            "Contact alice@cymbal.test or SSN 123-45-6789.\n"
            "```bash\n"
            "export KEY=" + "AIza" + "SyDaGmWKa4JsXZ-HjGw7ISLn_3namBGqeZx\n"
            "export GH=" + "ghp_" + "1234567890abcdef1234567890abcdef1234\n"
            "```\n"
        )
        issues = check_privacy_leaks(leaky)
        codes = [i.code for i in issues]
        self.assertTrue(all(c == "PRIVACY_LEAK" and i.severity == "error" for c, i in zip(codes, issues)))
        self.assertGreaterEqual(len(issues), 6)

        safe = (
            "# Safe Docs\n\n"
            "Read https://cloud.google.com/go/docs, https://go.dev/doc, and https://who.int/news; email user@example.com.\n"
            "```bash\n"
            "export API_KEY=YOUR_API_KEY_PLACEHOLDER_1234567890\n"
            "export OPENAI_KEY=sk-YOUR_API_KEY_123456789012345\n"
            "```\n"
        )
        self.assertEqual(check_privacy_leaks(safe), [])

    def test_bias_modern_tics_and_repeated_statistics(self) -> None:
        blocks = [
            (1, "heading", "Section One", "Section One"),
            (3, "paragraph", "Run a whitelist sanity check. It's not just faster — it's smarter. Latency dropped 40%.", "Run a whitelist sanity check. It's not just faster — it's smarter. Latency dropped 40%."),
            (5, "heading", "Section Two", "Section Two"),
            (7, "paragraph", "The result? Enter Glowworm. Teams cut latency by 40% while keeping 60 minutes vs 60% distinct.", "The result? Enter Glowworm. Teams cut latency by 40% while keeping 60 minutes vs 60% distinct."),
        ]
        bias = check_bias_language(blocks)
        self.assertEqual({i.code for i in bias}, {"BIAS_OR_EXCLUSIONARY_LANGUAGE"})
        self.assertEqual(len(bias), 2)
        self.assertEqual(check_bias_language([(1, "paragraph", "Use a blind verifier.", "Use a blind verifier.")]), [])

        tics = check_modern_ai_tics(blocks, total_words=40)
        self.assertTrue(all(i.code == "MODERN_AI_TIC" and i.severity == "warning" for i in tics))
        self.assertGreaterEqual(len(tics), 3)

        dash_blocks = [(1, "paragraph", "A — B — C — D — E.", "A — B — C — D — E.")]
        dash_tics = check_modern_ai_tics(dash_blocks, total_words=200)
        self.assertEqual(len(dash_tics), 1)

        reps = check_repeated_statistics(blocks)
        self.assertEqual(len(reps), 1)
        self.assertEqual(reps[0].code, "REPEATED_STATISTIC")
        self.assertIn("40%", reps[0].excerpt or "")

    def test_unattributed_source_copy_flags_10_word_unquoted_allows_quoted(self) -> None:
        ref = {"paper.md": "Autonomous agents operating across regulated enterprise workflows require deterministic policy enforcement at every step."}
        unquoted_copy = [(3, "paragraph", "Today, autonomous agents operating across regulated enterprise workflows require deterministic policy enforcement at every step in cloud.", "Today, autonomous agents operating across regulated enterprise workflows require deterministic policy enforcement at every step in cloud.")]
        quoted_copy = [(3, "paragraph", 'As the study notes, "autonomous agents operating across regulated enterprise workflows require deterministic policy enforcement at every step."', 'As the study notes, "autonomous agents operating across regulated enterprise workflows require deterministic policy enforcement at every step."')]
        hits = check_unattributed_source_copy(unquoted_copy, ref)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].code, "UNATTRIBUTED_SOURCE_COPY")
        self.assertEqual(check_unattributed_source_copy(quoted_copy, ref), [])

    def test_review_regression_metric_extraction_and_internal_corp_urls(self) -> None:
        # Internal corp/internal/intranet/staging corporate URLs must trigger PRIVACY_LEAK
        corp_urls = (
            "Check https://corp.example.com/docs/launch and https://internal.example.com/issues/12345\n"
            "plus https://intranet.example.com/org and https://staging.example.com/cloud/spec\n"
        )
        leaks = check_privacy_leaks(corp_urls)
        self.assertEqual(len(leaks), 4)
        self.assertTrue(all(i.code == "PRIVACY_LEAK" for i in leaks))

        # "$5 million" must not double-extract as "5 million"; "10 US banks" must not match microseconds
        blocks = [
            (1, "heading", "Section One", "Section One"),
            (2, "paragraph", "Customers saved $5 million across 10 US banks.", "Customers saved $5 million across 10 US banks."),
            (4, "heading", "Section Two", "Section Two"),
            (5, "paragraph", "Pipelines processed 5 million tokens across 10 US agencies with 10 us latency.", "Pipelines processed 5 million tokens across 10 US agencies with 10 us latency."),
        ]
        self.assertEqual(check_repeated_statistics(blocks), [])

        # Multi-comma numbers ("1,000,000 tokens") and "0.0%" matching "0%" must stay grounded
        ledger = CutLedger.new("reg-1")
        ingest_source(
            ledger,
            "gdoc://reg/root",
            'Our cluster processes 1,000,000 tokens with 0% downtime across 10 US banks. "We cut review time from 60 minutes to 5 minutes across teams," said Maria Silva.',
            role="root_draft",
        )
        add_cut(
            ledger,
            kind="prohibition",
            authority="publisher_policy",
            payload={"claim_or_entity": "SecretCorp", "reason": "NDA", "forbidden_terms": ["SecretCorp"]},
        )
        add_cut(
            ledger,
            kind="quote",
            authority="author_directive",
            source_uri="gdoc://reg/root",
            payload={"quote": "We cut review time from 60 minutes to 5 minutes across teams", "speaker": "Maria Silva"},
        )
        ev = evaluate_ledger(ledger)
        eff = resolve_effective_profile(ledger, report=ev)

        ok_blocks = [
            (1, "heading", "Clean Title", "Clean Title"),
            (2, "paragraph", "The cluster handles 1,000,000 tokens at 0.0% downtime for 10 US banks.", "The cluster handles 1,000,000 tokens at 0.0% downtime for 10 US banks."),
            (3, "paragraph", 'Maria Silva highlighted "prefix caching" for engineering teams.', 'Maria Silva highlighted "prefix caching" for engineering teams.'),
        ]
        self.assertEqual(run_ledger_checks(ok_blocks, ledger, ev, eff), [])

        # Prohibited term in heading and reversed ellipsis quote must fail
        bad_blocks = [
            (1, "heading", "SecretCorp Launches Today", "SecretCorp Launches Today"),
            (2, "paragraph", '"across teams ... We cut review time," said Maria Silva.', '"across teams ... We cut review time," said Maria Silva.'),
        ]
        bad_codes = [i.code for i in run_ledger_checks(bad_blocks, ledger, ev, eff)]
        self.assertIn("PROHIBITED_CLAIM", bad_codes)
        self.assertIn("QUOTE_ALTERED", bad_codes)


class TestLedgerTrustChecks(unittest.TestCase):
    def test_blockers_prohibitions_lifted_terms_and_root_draft_vs_reference_copy(self) -> None:
        ledger = CutLedger.new("trust-1")
        root_text = "Our platform connects existing enterprise systems of record in place without costly data migrations."
        ref_text = "Independent evaluators observed deterministic verification layers preventing silent specification drift across long multi-turn editing sessions."
        ingest_source(ledger, "gdoc://1/root", root_text, role="root_draft")
        ingest_source(ledger, "file://paper.md", ref_text, role="reference")
        add_cut(ledger, kind="prohibition", authority="publisher_policy", payload={"claim_or_entity": "Customer X", "reason": "NDA pending", "forbidden_terms": ["Customer X"]})
        add_cut(ledger, kind="delta", authority="author_directive", payload={"field": "banned_terms", "value": ["silver bullet"]})
        add_cut(ledger, kind="delta", authority="author_directive", payload={"field": "required_terms", "value": ["Google Cloud"]})
        add_cut(ledger, kind="rule", authority="author_directive", payload={"instruction": "Keep preview wording", "must_include": ["preview"], "must_avoid": ["turnkey"]})
        add_cut(ledger, kind="rule", authority="author_directive", topic_key="cta", payload={"instruction": "Link console"})
        add_cut(ledger, kind="rule", authority="author_directive", topic_key="cta", payload={"instruction": "Link github"})

        draft_blocks = [
            (1, "paragraph", root_text, root_text),
            (3, "paragraph", 'We heard "Customer X loves this silver bullet turnkey tool."', 'We heard "Customer X loves this silver bullet turnkey tool."'),
            (5, "paragraph", "Today independent evaluators observed deterministic verification layers preventing silent specification drift across long multi-turn editing sessions.", "Today independent evaluators observed deterministic verification layers preventing silent specification drift across long multi-turn editing sessions."),
        ]
        ev = evaluate_ledger(ledger)
        eff = resolve_effective_profile(ledger, report=ev)
        issues = run_trust_checks(raw_text="\n".join(b[2] for b in draft_blocks), blocks=draft_blocks, total_words=40, ledger=ledger, evaluation=ev, effective_profile=eff)
        codes = {i.code for i in issues}
        self.assertIn("CONTESTED_CUT_BLOCKER", codes)
        self.assertIn("PROHIBITED_CLAIM", codes)
        self.assertIn("LEDGER_REQUIRED_TERM_MISSING", codes)
        self.assertIn("LEDGER_RULE_VIOLATION", codes)
        self.assertIn("UNATTRIBUTED_SOURCE_COPY", codes)
        copy_issues = [i for i in issues if i.code == "UNATTRIBUTED_SOURCE_COPY"]
        self.assertEqual(len(copy_issues), 1)
        self.assertEqual(copy_issues[0].line, 5)

    def test_research_notes_grounds_metrics_without_self_plagiarism_false_positives(self) -> None:
        ledger = CutLedger.new("trust-research-notes")
        notes_uri = "https://cloud.google.com/spot-vms"
        notes_text = (
            "Google Cloud Spot VMs provide up to 91% savings compared to standard on-demand VMs "
            "for fault-tolerant batch training workloads."
        )
        ref_text = (
            "Independent evaluators observed deterministic verification layers preventing silent "
            "specification drift across long multi-turn editing sessions."
        )
        ingest_source(ledger, notes_uri, notes_text, role="research_notes")
        ingest_source(ledger, "https://arxiv.org/abs/0000.00000", ref_text, role="reference")
        add_cut(
            ledger,
            kind="evidence",
            authority="author_directive",
            source_uri=notes_uri,
            excerpt="91% savings compared to standard on-demand VMs",
            payload={
                "claim": "Spot VMs offer up to 91% savings compared to standard on-demand VMs",
                "metric": "91%",
                "qualifier": "compared to standard on-demand VMs",
                "required_terms": ["on-demand"],
            },
        )
        ev = evaluate_ledger(ledger)
        eff = resolve_effective_profile(ledger, report=ev)

        clean_blocks = [
            (1, "heading", "Controlling compute spend", "Controlling compute spend"),
            (2, "paragraph", notes_text, notes_text),
        ]
        clean_issues = run_trust_checks(
            raw_text="\n".join(b[2] for b in clean_blocks),
            blocks=clean_blocks,
            total_words=24,
            ledger=ledger,
            evaluation=ev,
            effective_profile=eff,
        )
        self.assertEqual(clean_issues, [], msg=f"Unexpected issues for research_notes: {clean_issues}")

        bad_blocks = [
            (1, "heading", "Controlling compute spend", "Controlling compute spend"),
            (2, "paragraph", "Spot VMs provide up to 91% savings and cut bills by 99.4%.", "Spot VMs provide up to 91% savings and cut bills by 99.4%."),
            (4, "paragraph", f"Today {ref_text.lower()}", f"Today {ref_text.lower()}"),
        ]
        bad_issues = run_trust_checks(
            raw_text="\n".join(b[2] for b in bad_blocks),
            blocks=bad_blocks,
            total_words=45,
            ledger=ledger,
            evaluation=ev,
            effective_profile=eff,
        )
        bad_codes = {i.code for i in bad_issues}
        self.assertIn("QUALIFIER_ERASED", bad_codes)
        self.assertIn("UNGROUNDED_METRIC", bad_codes)
        self.assertIn("UNATTRIBUTED_SOURCE_COPY", bad_codes)
        copy_issues = [i for i in bad_issues if i.code == "UNATTRIBUTED_SOURCE_COPY"]
        self.assertEqual(len(copy_issues), 1)
        self.assertEqual(copy_issues[0].line, 4)

    def test_bold_colon_lead_overuse_flags_above_three_and_allows_alternatives(self) -> None:
        from glowworm.scoring import ISSUE_CATEGORY_MAP

        self.assertEqual(ISSUE_CATEGORY_MAP.get("BOLD_COLON_LEAD_OVERUSE"), "concision_and_craft")

        # 4 bold-colon leads (both inside-bold and outside-bold colon forms) -> warning
        overused_blocks = [
            (2, "bullet", "**Fast onboarding:** Teams connect repos in five minutes.", "Fast onboarding: Teams connect repos in five minutes."),
            (3, "bullet", "**Unified audit logs**: Operators trace every dataset read.", "Unified audit logs: Operators trace every dataset read."),
            (4, "paragraph", "**Open interoperability:** Pipelines run across multiple model families.", "Open interoperability: Pipelines run across multiple model families."),
            (5, "bullet", "**Predictable billing:** Spot capacity caps compute spend cleanly.", "Predictable billing: Spot capacity caps compute spend cleanly."),
        ]
        issues = run_trust_checks(
            raw_text="\n".join(b[2] for b in overused_blocks),
            blocks=overused_blocks,
            total_words=45,
        )
        bold_colon_issues = [i for i in issues if i.code == "BOLD_COLON_LEAD_OVERUSE"]
        self.assertEqual(len(bold_colon_issues), 1)
        self.assertEqual(bold_colon_issues[0].severity, "warning")
        self.assertEqual(bold_colon_issues[0].line, 2)

        # Up to 3 bold-colon leads + preferred alternatives (**Intro.** deep dive & Intro. deep dive) -> 0 warnings
        varied_blocks = [
            (2, "bullet", "**Fast onboarding:** Teams connect repos in five minutes.", "Fast onboarding: Teams connect repos in five minutes."),
            (3, "bullet", "**Unified audit logs:** Operators trace every dataset read.", "Unified audit logs: Operators trace every dataset read."),
            (4, "bullet", "**Open interoperability:** Pipelines run across multiple model families.", "Open interoperability: Pipelines run across multiple model families."),
            (6, "bullet", "**Predictable billing.** Spot capacity caps compute spend cleanly across burst jobs.", "Predictable billing. Spot capacity caps compute spend cleanly across burst jobs."),
            (7, "bullet", "Edge deployment. Distilled checkpoints export directly to compact device runtimes.", "Edge deployment. Distilled checkpoints export directly to compact device runtimes."),
            (9, "paragraph", "**Clear fallback rules.** Teams keep a deterministic checkpoint whenever scores dip.", "Clear fallback rules. Teams keep a deterministic checkpoint whenever scores dip."),
            (10, "paragraph", "Regional sovereignty. Sensitive datasets stay inside customer-selected cloud boundaries.", "Regional sovereignty. Sensitive datasets stay inside customer-selected cloud boundaries."),
        ]
        clean_issues = run_trust_checks(
            raw_text="\n".join(b[2] for b in varied_blocks),
            blocks=varied_blocks,
            total_words=75,
        )
        self.assertNotIn("BOLD_COLON_LEAD_OVERUSE", {i.code for i in clean_issues})

    def test_voice_anchor_drift_warns_when_erased_and_allows_light_edits(self) -> None:
        from glowworm.scoring import ISSUE_CATEGORY_MAP

        self.assertEqual(ISSUE_CATEGORY_MAP.get("VOICE_ANCHOR_DRIFT"), "voice_and_authority")

        ledger = CutLedger.new("trust-voice-anchor")
        root = "Counterintuitively, you don't. You lock it inside a fake one.\n\nRandom motor twitching topples the Jenga tower before the policy ever sees a win."
        ingest_source(ledger, "gdoc://1/root", root, role="root_draft")
        add_cut(
            ledger,
            kind="voice_anchor",
            authority="author_directive",
            source_uri="gdoc://1/root",
            payload={
                "text": "Counterintuitively, you don't. You lock it inside a fake one.",
                "why": "Author deadpan opening line.",
                "preserve_terms": ["lock it inside", "fake one"],
            },
        )
        add_cut(
            ledger,
            kind="voice_anchor",
            authority="author_directive",
            source_uri="gdoc://1/root",
            payload={
                "text": "Random motor twitching topples the Jenga tower before the policy ever sees a win.",
                "why": "Concrete physical failure image.",
            },
        )
        ev = evaluate_ledger(ledger)
        eff = resolve_effective_profile(ledger, report=ev)

        # Lightly edited draft preserving author voice -> zero VOICE_ANCHOR_DRIFT
        kept_blocks = [
            (1, "paragraph", "Counterintuitively, we lock it inside a fake one first.", "Counterintuitively, we lock it inside a fake one first."),
            (3, "paragraph", "Random motor exploration topples the Jenga tower before the policy sees a win.", "Random motor exploration topples the Jenga tower before the policy sees a win."),
        ]
        kept_issues = run_trust_checks(
            raw_text="\n".join(b[2] for b in kept_blocks),
            blocks=kept_blocks,
            total_words=24,
            ledger=ledger,
            evaluation=ev,
            effective_profile=eff,
        )
        self.assertNotIn("VOICE_ANCHOR_DRIFT", {i.code for i in kept_issues})

        # Corporate-sanitized draft that erased both voice anchors -> two VOICE_ANCHOR_DRIFT warnings (not errors)
        sanitized_blocks = [
            (1, "paragraph", "Organizations leverage virtualized robotics environments for scalable pre-training.", "Organizations leverage virtualized robotics environments for scalable pre-training."),
            (3, "paragraph", "Sparse reward functions create initialization inefficiencies during baseline training.", "Sparse reward functions create initialization inefficiencies during baseline training."),
        ]
        drift_issues = [
            i
            for i in run_trust_checks(
                raw_text="\n".join(b[2] for b in sanitized_blocks),
                blocks=sanitized_blocks,
                total_words=20,
                ledger=ledger,
                evaluation=ev,
                effective_profile=eff,
            )
            if i.code == "VOICE_ANCHOR_DRIFT"
        ]
        self.assertEqual(len(drift_issues), 2)
        self.assertTrue(all(i.severity == "warning" for i in drift_issues))

        # Repeated word in anchor_text must not double-count toward 50% threshold
        dup_ledger = CutLedger.new("trust-voice-dup")
        add_cut(
            dup_ledger,
            kind="voice_anchor",
            authority="author_directive",
            payload={"text": "Fake fake fake twin prevents hardware crashes."},
        )
        dup_ev = evaluate_ledger(dup_ledger)
        dup_eff = resolve_effective_profile(dup_ledger, report=dup_ev)
        # Only "fake" survives out of 5 unique tokens {fake, twin, prevents, hardware, crashes} -> 1/5 < 50% -> warns!
        dup_blocks = [(1, "paragraph", "A fake simulation works fine.", "A fake simulation works fine.")]
        dup_issues = run_trust_checks(
            raw_text=dup_blocks[0][2],
            blocks=dup_blocks,
            total_words=5,
            ledger=dup_ledger,
            evaluation=dup_ev,
            effective_profile=dup_eff,
        )
        self.assertIn("VOICE_ANCHOR_DRIFT", {i.code for i in dup_issues})

    def test_qualifier_erased_local_window_quote_fidelity_and_ungrounded_metric(self) -> None:
        ledger = CutLedger.new("trust-2")
        src = (
            "Prefix caching reduces median latency by 15% on paid tiers.\n\n"
            "\"We cut review time from 60 minutes to 5 minutes across teams,\" said Maria Silva.\n\n"
            "\"Security controls stay intact at scale,\" said Maria Silva."
        )
        ingest_source(ledger, "gdoc://2/notes", src, role="root_draft")
        add_cut(ledger, kind="evidence", authority="author_directive", source_uri="gdoc://2/notes", excerpt="15% on paid tiers", payload={"claim": "15% latency drop", "metric": "15%", "qualifier": "on paid tiers", "required_terms": ["paid tiers"]})
        add_cut(ledger, kind="quote", authority="author_directive", source_uri="gdoc://2/notes", payload={"quote": "We cut review time from 60 minutes to 5 minutes across teams", "speaker": "Maria Silva"})
        add_cut(ledger, kind="quote", authority="author_directive", source_uri="gdoc://2/notes", payload={"quote": "Security controls stay intact at scale", "speaker": "Maria Silva"})
        ev = evaluate_ledger(ledger)
        eff = resolve_effective_profile(ledger, report=ev)

        good_blocks = [
            (1, "heading", "Performance in 2026", "Performance in 2026"),
            (2, "paragraph", "On paid tiers, teams unlock immediate gains:", "On paid tiers, teams unlock immediate gains:"),
            (3, "bullet", "**Faster responses:** Median latency drops 15%.", "Faster responses: Median latency drops 15%."),
            (5, "paragraph", '"Security controls stay intact at scale," said Maria Silva.', '"Security controls stay intact at scale," said Maria Silva.'),
            (6, "paragraph", '"We cut review time ... across teams," noted Maria Silva.', '"We cut review time ... across teams," noted Maria Silva.'),
        ]
        good_issues = run_ledger_checks(good_blocks, ledger, ev, eff)
        self.assertEqual(good_issues, [])

        bad_blocks = [
            (1, "heading", "Overview", "Overview"),
            (2, "paragraph", "Available on paid tiers today.", "Available on paid tiers today."),
            (4, "heading", "Benchmarks", "Benchmarks"),
            (5, "paragraph", "Median latency drops 15% and throughput jumps 35% across 12,000 nodes.", "Median latency drops 15% and throughput jumps 35% across 12,000 nodes."),
            (6, "paragraph", '"We cut review time from 60 minutes to 1 minute," said Maria Silva.', '"We cut review time from 60 minutes to 1 minute," said Maria Silva.'),
        ]
        bad_issues = run_ledger_checks(bad_blocks, ledger, ev, eff)
        bad_codes = [i.code for i in bad_issues]
        self.assertIn("QUALIFIER_ERASED", bad_codes)
        self.assertIn("QUOTE_ALTERED", bad_codes)
        self.assertEqual(bad_codes.count("UNGROUNDED_METRIC"), 2)

        transport_source(ledger, "gdoc://2/notes", src.replace("15%", "22%"))
        ev_stale = evaluate_ledger(ledger)
        eff_stale = resolve_effective_profile(ledger, report=ev_stale)
        stale_codes = {i.code for i in run_ledger_checks(good_blocks, ledger, ev_stale, eff_stale)}
        self.assertIn("STALE_CUT_BLOCKER", stale_codes)


class TestTrustScoring(unittest.TestCase):
    def test_grade_boundaries_hard_fail_caps_and_warning_floor(self) -> None:
        self.assertEqual(score_to_grade(100), "A+")
        self.assertEqual(score_to_grade(97), "A+")
        self.assertEqual(score_to_grade(96), "A")
        self.assertEqual(score_to_grade(93), "A")
        self.assertEqual(score_to_grade(92), "A-")
        self.assertEqual(score_to_grade(90), "A-")
        self.assertEqual(score_to_grade(89), "B+")
        self.assertEqual(score_to_grade(87), "B+")
        self.assertEqual(score_to_grade(86), "B")
        self.assertEqual(score_to_grade(83), "B")
        self.assertEqual(score_to_grade(82), "B-")
        self.assertEqual(score_to_grade(80), "B-")
        self.assertEqual(score_to_grade(79), "C+")
        self.assertEqual(score_to_grade(77), "C+")
        self.assertEqual(score_to_grade(76), "C")
        self.assertEqual(score_to_grade(73), "C")
        self.assertEqual(score_to_grade(72), "C-")
        self.assertEqual(score_to_grade(70), "C-")
        self.assertEqual(score_to_grade(69), "D")
        self.assertEqual(score_to_grade(60), "D")
        self.assertEqual(score_to_grade(59), "F")
        self.assertEqual(score_to_grade(0), "F")

        # 0 issues -> 100 A+ PASS
        clean = compute_trust_score([])
        self.assertIsInstance(clean, TrustScore)
        self.assertEqual((clean.score, clean.grade, clean.passed), (100, "A+", True))
        self.assertEqual(clean.passing_grade, "B+")
        self.assertEqual(clean.passing_score, 87)
        self.assertIsNone(clean.grade_cap)
        self.assertEqual(clean.hard_fail_codes, [])
        self.assertEqual(clean.to_dict()["grade"], "A+")

        # 4 craft warnings (-12 -> 88 B+) PASS; 5 craft warnings (-15 -> 85 B) FAIL
        four_w = compute_trust_score([LintIssue("MODERN_AI_TIC", "warning", "x") for _ in range(4)])
        five_w = compute_trust_score([LintIssue("MODERN_AI_TIC", "warning", "x") for _ in range(5)])
        self.assertEqual((four_w.score, four_w.grade, four_w.passed), (88, "B+", True))
        self.assertEqual((five_w.score, five_w.grade, five_w.passed), (85, "B", False))

        # Tier 1 hard-fail caps at 59 (F); Tier 2 caps at 79 (C+)
        t1 = compute_trust_score([LintIssue("PRIVACY_LEAK", "error", "go/secret")])
        self.assertEqual((t1.score, t1.raw_score, t1.grade, t1.grade_cap, t1.passed), (59, 75, "F", 59, False))
        self.assertEqual(t1.hard_fail_codes, ["PRIVACY_LEAK"])

        t2 = compute_trust_score([LintIssue("BIAS_OR_EXCLUSIONARY_LANGUAGE", "error", "whitelist")])
        self.assertEqual((t2.score, t2.raw_score, t2.grade, t2.grade_cap, t2.passed), (79, 92, "C+", 79, False))
        self.assertEqual(t2.hard_fail_codes, ["BIAS_OR_EXCLUSIONARY_LANGUAGE"])

        # Tier 1 dominates Tier 2 when both are present, caps raw_score > 59 down to 59
        tier1_and_tier2 = compute_trust_score([
            LintIssue("BIAS_OR_EXCLUSIONARY_LANGUAGE", "error", "whitelist"),
            LintIssue("PRIVACY_LEAK", "error", "go/a"),
        ])
        self.assertEqual(
            (tier1_and_tier2.score, tier1_and_tier2.raw_score, tier1_and_tier2.grade, tier1_and_tier2.grade_cap, tier1_and_tier2.passed),
            (59, 67, "F", 59, False),
        )
        self.assertEqual(tier1_and_tier2.hard_fail_codes, ["BIAS_OR_EXCLUSIONARY_LANGUAGE", "PRIVACY_LEAK"])

        # Raw score below grade_cap is never raised up to grade_cap, and duplicates are deduplicated
        both = compute_trust_score([
            LintIssue("BIAS_OR_EXCLUSIONARY_LANGUAGE", "error", "whitelist"),
            LintIssue("PRIVACY_LEAK", "error", "go/a"),
            LintIssue("PRIVACY_LEAK", "error", "go/b"),
        ])
        self.assertEqual((both.score, both.raw_score, both.grade, both.grade_cap, both.passed), (42, 42, "F", 59, False))
        self.assertEqual(both.hard_fail_codes, ["BIAS_OR_EXCLUSIONARY_LANGUAGE", "PRIVACY_LEAK"])

        # Per-category deduction cap (concision_and_craft capped at 20 -> 80 B-)
        many_w = compute_trust_score([LintIssue("LONG_SENTENCE", "warning", "x") for _ in range(20)])
        self.assertEqual(many_w.category_deductions["concision_and_craft"], 20)
        self.assertEqual(many_w.score, 80)

        # Fallback category for unknown codes maps into concision_and_craft
        unknown = compute_trust_score([LintIssue("UNKNOWN_FUTURE_CODE", "warning", "x")])
        self.assertEqual(unknown.category_deductions["concision_and_craft"], 3)
        self.assertEqual(unknown.score, 97)


class TestAnalyzerAndLintCLI(unittest.TestCase):
    def test_lint_cli_with_cuts_reference_file_trust_score_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            draft = Path(tmp) / "draft.md"
            ref_file = Path(tmp) / "external_ref.md"
            ref_file.write_text(
                "Autonomous agents operating across regulated enterprise workflows require deterministic policy enforcement at every step.",
                encoding="utf-8",
            )
            # Build a passing concise executive draft grounded in a ledger (>= 180 words)
            good_draft = (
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
            draft.write_text(good_draft, encoding="utf-8")
            ledger, _ = init_ledger("drift-demo", memory_dir=mem)
            ingest_source(ledger, "gdoc://demo/root", good_draft, role="root_draft")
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
            save_ledger(ledger, memory_dir=mem)

            out_json = io.StringIO()
            with redirect_stdout(out_json):
                rc = cli_main(
                    [
                        "lint",
                        str(draft),
                        "--cuts",
                        "drift-demo",
                        "--memory-dir",
                        str(mem),
                        "--reference-file",
                        str(ref_file),
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0, msg=out_json.getvalue())
            payload = json.loads(out_json.getvalue())
            self.assertTrue(payload["passed"])
            self.assertGreaterEqual(payload["trust_score"]["score"], 87)
            self.assertTrue(payload["trust_score"]["passed"])

            # Inject a privacy leak -> hard-fail cap 59 (F), exit 1, Trust Score line printed
            leaky_draft = Path(tmp) / "leaky.md"
            leaky_draft.write_text(good_draft + "\nSee go/internal-secret-doc for details.\n", encoding="utf-8")
            out_human = io.StringIO()
            with redirect_stdout(out_human):
                rc_fail = cli_main(["lint", str(leaky_draft), "--cuts", "drift-demo", "--memory-dir", str(mem)])
            self.assertEqual(rc_fail, 1)
            self.assertIn("Trust Score: 59/100 (F)", out_human.getvalue())
            self.assertIn("PRIVACY_LEAK", out_human.getvalue())

            # Zero-error draft with 5+ craft/modern-tic warnings fails B+ (< 87) and exits 1
            tic_heavy = good_draft + (
                "\nIt's not just monitoring — it's assurance. "
                "The result? In an era of rapid change, let's be honest: "
                "at the end of the day, teams want clarity.\n"
            )
            tic_res = analyze_markdown(tic_heavy, voice="executive")
            self.assertFalse(any(i.severity == "error" for i in tic_res.issues))
            self.assertLess(tic_res.trust_score.score, 87)
            self.assertFalse(tic_res.passed)

            # Standalone --reference-file flags unattributed 10-word copy without --cuts
            copied_draft = Path(tmp) / "copied.md"
            copied_draft.write_text(
                good_draft
                + "\nAutonomous agents operating across regulated enterprise workflows require deterministic policy enforcement at every step in production.\n",
                encoding="utf-8",
            )
            copy_json = io.StringIO()
            with redirect_stdout(copy_json):
                rc_copy = cli_main(["lint", str(copied_draft), "--reference-file", str(ref_file), "--json"])
            self.assertEqual(rc_copy, 1)
            copy_payload = json.loads(copy_json.getvalue())
            self.assertEqual(copy_payload["trust_score"]["score"], 59)
            self.assertIn("UNATTRIBUTED_SOURCE_COPY", copy_payload["trust_score"]["hard_fail_codes"])

            # Ledger lifted VoiceProfile delta (allow_markdown_tables=True) overrides default profile
            table_ledger = CutLedger.new("table-demo")
            add_cut(
                table_ledger,
                kind="delta",
                authority="author_directive",
                payload={"field": "allow_markdown_tables", "value": True},
            )
            table_draft = "# Quick Table\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n"
            without_ledger = analyze_markdown(table_draft, voice="executive")
            with_ledger = analyze_markdown(table_draft, voice="executive", ledger=table_ledger)
            self.assertIn("MARKDOWN_TABLE_NOT_ALLOWED", {i.code for i in without_ledger.issues})
            self.assertNotIn("MARKDOWN_TABLE_NOT_ALLOWED", {i.code for i in with_ledger.issues})

            # Missing ledger & missing --reference-file -> exit 2 with structured JSON errors
            err_buf1, err_buf2 = io.StringIO(), io.StringIO()
            with redirect_stdout(err_buf1), redirect_stderr(io.StringIO()):
                self.assertEqual(
                    cli_main(["lint", str(draft), "--cuts", "missing-ledger", "--memory-dir", str(mem), "--json"]),
                    2,
                )
            self.assertEqual(json.loads(err_buf1.getvalue())["error_code"], "LEDGER_NOT_FOUND")
            with redirect_stdout(err_buf2), redirect_stderr(io.StringIO()):
                self.assertEqual(
                    cli_main(["lint", str(draft), "--reference-file", str(Path(tmp) / "nope.md"), "--json"]),
                    2,
                )
            self.assertFalse(json.loads(err_buf2.getvalue())["ok"])

    def test_qualifier_erased_allows_morphological_inflections(self) -> None:
        ledger = CutLedger.new("qual-stem", base_voice=BaseVoiceConfig(voice="executive"))
        ingest_source(
            ledger,
            "https://cloud.google.com/spot-vms",
            "Spot VMs offer up to 91% discounts but Compute Engine can preempt them with a 30-second notice.",
            role="research_notes",
        )
        add_cut(
            ledger,
            kind="evidence",
            authority="author_directive",
            source_uri="https://cloud.google.com/spot-vms",
            excerpt="Spot VMs offer up to 91% discounts but Compute Engine can preempt them with a 30-second notice.",
            payload={
                "claim": "Spot VMs discount up to 91% with preemption risk.",
                "metric": "91%",
                "qualifier": "preemption risk",
                "required_terms": ["preempt"],
            },
        )
        # 'preemption' and 'preempted' should satisfy required_terms=['preempt']
        draft_ok = "# Spot Scaling\n\nOur teams cut GPU spend by up to 91% using Spot VMs with checkpointing for preemption.\n"
        res_ok = analyze_markdown(draft_ok, voice="executive", ledger=ledger)
        self.assertNotIn("QUALIFIER_ERASED", {i.code for i in res_ok.issues})

        # Missing any form of preempt still triggers QUALIFIER_ERASED
        draft_bad = "# Spot Scaling\n\nOur teams cut GPU spend by up to 91% using Spot VMs overnight.\n"
        res_bad = analyze_markdown(draft_bad, voice="executive", ledger=ledger)
        self.assertIn("QUALIFIER_ERASED", {i.code for i in res_bad.issues})

    def test_qualifier_erased_allows_repeat_mentions_of_qualified_entity_token(self) -> None:
        ledger = CutLedger.new("qual-e2b", base_voice=BaseVoiceConfig(voice="executive"))
        ingest_source(
            ledger,
            "https://github.com/e2b-dev/e2b",
            "E2B is an open-source runtime released under the Apache 2.0 license.",
            role="research_notes",
        )
        add_cut(
            ledger,
            kind="evidence",
            authority="author_directive",
            source_uri="https://github.com/e2b-dev/e2b",
            excerpt="E2B is an open-source runtime released under the Apache 2.0 license.",
            payload={
                "claim": "E2B is an open-source runtime under Apache 2.0.",
                "metric": "E2B",
                "qualifier": "Apache 2.0",
                "required_terms": ["Apache 2.0"],
            },
        )
        # First mention qualifies E2B with Apache 2.0; second mention later in a new section should NOT hard-fail
        draft_ok = (
            "# Open Sandboxes\n\n"
            "Our teams run E2B under the Apache 2.0 license for isolated sandboxes.\n\n"
            "## Next steps\n\n"
            "Deploy E2B in staging to evaluate agent isolation.\n"
        )
        res_ok = analyze_markdown(draft_ok, voice="executive", ledger=ledger)
        self.assertNotIn("QUALIFIER_ERASED", {i.code for i in res_ok.issues})

        # Unqualified first mention still triggers QUALIFIER_ERASED
        draft_bad = "# Open Sandboxes\n\nDeploy E2B in staging to evaluate agent isolation.\n"
        res_bad = analyze_markdown(draft_bad, voice="executive", ledger=ledger)
        self.assertIn("QUALIFIER_ERASED", {i.code for i in res_bad.issues})


if __name__ == "__main__":
    unittest.main()
