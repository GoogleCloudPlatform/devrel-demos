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
"""Tests for empirically calibrated technical profile and anti-AI-tell checks."""

from pathlib import Path
import unittest

from glowworm.analyzer import analyze_markdown
from glowworm.cli import _format_human_report
from glowworm.cuts import BaseVoiceConfig, CutLedger, TUNABLE_VOICE_FIELDS, add_cut, ingest_source
from glowworm.evolution import (
    RuleHypothesis,
    _BUILTIN_TECHNICAL_ARCHIVE,
    evaluate_hypothesis,
    measure_edit_survival,
)
from glowworm.office_rules import ALLOWED_PROFILE_OVERRIDE_FIELDS
from glowworm.profiles import (
    CLOUD_TECHNICAL_PROFILE,
    EXECUTIVE_PROFILE,
    SETTING_DIMENSIONS,
    resolve_voice_profile,
)
from glowworm.scoring import ISSUE_CATEGORY_MAP


class TestTechnicalProfileCalibration(unittest.TestCase):
    def test_cloud_technical_profile_empirical_values(self) -> None:
        p = CLOUD_TECHNICAL_PROFILE
        self.assertEqual(p.min_bullet_block_ratio, 0.0)
        self.assertEqual(p.max_bullet_block_ratio, 0.45)
        self.assertEqual(p.min_bold_lead_bullet_ratio, 0.0)
        self.assertEqual(p.min_fk_grade, 7.0)
        self.assertEqual(p.max_fk_grade, 16.5)
        self.assertEqual(p.max_para_words, 145)
        self.assertEqual(p.max_avg_para_words, 72.0)
        self.assertEqual(p.soft_max_words, 3500)
        self.assertEqual(p.min_numbers_per_1k, 1.5)
        self.assertEqual(p.min_trust_pillar_hits, 0)
        self.assertFalse(p.require_commitment_closing)
        self.assertTrue(p.allow_exclamation_marks)
        self.assertEqual(p.min_enterprise_pronouns_per_1k, 6.0)
        self.assertEqual(p.min_collective_pronouns_count, 0)
        self.assertEqual(p.min_sentence_length_cv, 0.34)

    def test_executive_profile_new_bounds(self) -> None:
        self.assertEqual(EXECUTIVE_PROFILE.min_bullet_block_ratio, 0.10)
        self.assertEqual(EXECUTIVE_PROFILE.max_bullet_block_ratio, 0.45)
        self.assertEqual(EXECUTIVE_PROFILE.min_bold_lead_bullet_ratio, 0.0)
        self.assertEqual(EXECUTIVE_PROFILE.min_sentence_length_cv, 0.28)

    def test_blend_and_mix_propagate_new_bounds(self) -> None:
        blended = resolve_voice_profile(voice="blend")
        self.assertAlmostEqual(blended.max_bullet_block_ratio, 0.45, delta=0.01)
        self.assertAlmostEqual(blended.min_bullet_block_ratio, 0.05, delta=0.01)
        self.assertAlmostEqual(blended.min_sentence_length_cv, 0.31, delta=0.005)
        self.assertFalse(blended.allow_exclamation_marks)
        self.assertTrue(blended.require_commitment_closing)

        tech_heavy = resolve_voice_profile(executive_weight=0.2, technical_weight=0.8)
        self.assertTrue(tech_heavy.allow_exclamation_marks)
        self.assertFalse(tech_heavy.require_commitment_closing)

        mixed_struct = resolve_voice_profile(mix={"structure": "technical"})
        self.assertEqual(mixed_struct.max_bullet_block_ratio, 0.45)
        self.assertEqual(mixed_struct.min_bullet_block_ratio, 0.0)

        mixed_cadence = resolve_voice_profile(mix={"cadence": "technical"})
        self.assertEqual(mixed_cadence.min_sentence_length_cv, 0.34)
        self.assertEqual(mixed_cadence.min_fk_grade, 7.0)

    def test_office_rules_and_cuts_allow_new_profile_fields(self) -> None:
        self.assertEqual(ALLOWED_PROFILE_OVERRIDE_FIELDS.get("max_bullet_block_ratio"), "float")
        self.assertEqual(ALLOWED_PROFILE_OVERRIDE_FIELDS.get("min_sentence_length_cv"), "float")
        self.assertIs(TUNABLE_VOICE_FIELDS.get("max_bullet_block_ratio"), float)
        self.assertIs(TUNABLE_VOICE_FIELDS.get("min_sentence_length_cv"), float)

    def test_dumb_pipes_and_dumb_terminal_exempt_while_dumb_mistake_flagged(self) -> None:
        arch_draft = """# Smart endpoints and dumb pipes in distributed systems

Microservices rely on smart endpoints and dumb pipes rather than an enterprise service bus. Historically, a dumb pipe carried raw frames while a dumb terminal rendered characters directly from the host.

When you keep routing logic at the edges, your services stay decoupled across 12 deployments and 3 regions!
"""
        res_ok = analyze_markdown(arch_draft, voice="technical")
        codes_ok = {i.code for i in res_ok.issues}
        self.assertNotIn("INFORMAL_SLANG_OR_SNARK", codes_ok)
        self.assertNotIn("EXCLAMATION_MARK", codes_ok)

        slang_draft = """# Fixing our rollout mistake

Shipping an untested schema migration without a rollback path was a dumb mistake that stalled 4 clusters.
"""
        res_bad = analyze_markdown(slang_draft, voice="technical")
        codes_bad = {i.code for i in res_bad.issues}
        self.assertIn("INFORMAL_SLANG_OR_SNARK", codes_bad)


class TestAntiAITellChecks(unittest.TestCase):
    def test_contrastive_reversals_and_beneath_the_surface(self) -> None:
        draft_semi = "# Cache design\n\nIt isn't a cache; it's a state machine for distributed locks.\n"
        res_semi = analyze_markdown(draft_semi, voice="technical")
        self.assertIn("MODERN_AI_TIC", {i.code for i in res_semi.issues})

        draft_period = "# Router rewrite\n\nThis isn't a minor tweak. It's a rewrite of the packet path.\n"
        res_period = analyze_markdown(draft_period, voice="technical")
        self.assertIn("MODERN_AI_TIC", {i.code for i in res_period.issues})

        draft_surface = "# Scheduler notes\n\nBeneath the surface, the scheduler balances 4 queues.\n"
        res_surface = analyze_markdown(draft_surface, voice="technical")
        self.assertIn("MODERN_AI_TIC", {i.code for i in res_surface.issues})

        # Negative control: ordinary negation followed by "It's" should not false-positive
        draft_ok = "# Flushing notes\n\nThe lock is not held during disk I/O. It's released before flushing.\n"
        res_ok = analyze_markdown(draft_ok, voice="technical")
        self.assertNotIn("MODERN_AI_TIC", {i.code for i in res_ok.issues})

    def test_stacked_transition_crutches_allow_one_flag_two_or_more(self) -> None:
        one_crutch = (
            "# Latency results\n\n"
            "We moved the index into memory across 3 regions. "
            "Moreover, tail latency dropped from 40 ms to 12 ms.\n"
        )
        res_one = analyze_markdown(one_crutch, voice="technical")
        self.assertNotIn("MODERN_AI_TIC", {i.code for i in res_one.issues})

        two_crutches = (
            "# Latency results\n\n"
            "We moved the index into memory across 3 regions. "
            "Moreover, tail latency dropped from 40 ms to 12 ms. "
            "Furthermore, memory footprint shrank by 20%.\n"
        )
        res_two = analyze_markdown(two_crutches, voice="technical")
        tics = [i for i in res_two.issues if i.code == "MODERN_AI_TIC"]
        self.assertEqual(len(tics), 1)
        self.assertEqual(tics[0].severity, "warning")

    def test_tightened_em_dash_density_and_multi_em_dash_sentence(self) -> None:
        # 4 em-dashes in ~800 words (~5.0/1k > 4.0/1k) -> flagged
        filler = " ".join(["Service latency stayed steady across production nodes in every cluster."] * 10)
        dense_draft = (
            "# Em-dash density test\n\n"
            f"First check — latency held flat. {filler}\n\n"
            f"Second check — memory stayed bounded. {filler}\n\n"
            f"Third check — retries stayed low. {filler}\n\n"
            f"Fourth check — queues drained cleanly. {filler}\n\n"
            f"{filler}\n\n{filler}\n\n{filler}\n\n{filler}\n"
        )
        res_dense = analyze_markdown(dense_draft, voice="technical")
        self.assertIn("MODERN_AI_TIC", {i.code for i in res_dense.issues})

        # 4 em-dashes in ~1,100 words (~3.6/1k <= 4.0/1k), max 1 per sentence -> clean
        sparse_draft = dense_draft + ("\n\n" + filler) * 4
        res_sparse = analyze_markdown(sparse_draft, voice="technical")
        self.assertNotIn("MODERN_AI_TIC", {i.code for i in res_sparse.issues})

        # Single sentence with 2 em-dashes -> flagged immediately
        multi_sent = (
            "# Multi em-dash sentence\n\n"
            "The proxy — built in Rust — handles 400k requests cleanly.\n"
        )
        res_multi = analyze_markdown(multi_sent, voice="technical")
        tics = [i for i in res_multi.issues if i.code == "MODERN_AI_TIC"]
        self.assertTrue(any("multi-em-dash" in i.message.lower() for i in tics), msg=tics)

    def test_air_quote_overuse_precision_and_exemptions(self) -> None:
        self.assertEqual(ISSUE_CATEGORY_MAP.get("AIR_QUOTE_OVERUSE"), "concision_and_craft")

        scare_draft = (
            "# Why our deployment looked easy\n\n"
            'Teams love describing an orchestration layer as "smart" when it hides retries behind a "simple" API. '
            'In practice, that "magic" routing table fails whenever a shard splits and the "just works" fallback stalls.\n\n'
            'We audited 4 clusters and saw the same "too clean" abstraction break under load across 12 services. '
            "When you debug timeouts at 2 AM, you want explicit state machines instead of hidden wrappers. "
            "Every retry policy needs an explicit backoff cap, a bounded queue, and clear timeout propagation across boundaries. "
            "If you omit those limits, transient spikes cascade into global brownouts within 30 seconds.\n"
        )
        res_scare = analyze_markdown(scare_draft, voice="technical")
        air_issues = [i for i in res_scare.issues if i.code == "AIR_QUOTE_OVERUSE"]
        self.assertEqual(len(air_issues), 1, msg=res_scare.issues)
        self.assertEqual(air_issues[0].severity, "warning")

        # Exemptions: single chars, pure numbers, Title Case spec titles, inline code, attributed quotes
        exempt_draft = (
            "# Parsing grapheme clusters cleanly\n\n"
            'In "Unicode Text Segmentation" (UAX #29), a combining accent turns "n" into a single cluster of width "2". '
            'The spec section "Grapheme Cluster Boundaries" defines rule "GB9" alongside "Standard Error" handling. '
            'You can inspect `"smart"` and `"magic"` literals in code blocks without prose scare quotes.\n\n'
            '"It is fast and reliable," said Maria Silva when reviewing our parser benchmarks across 8 builds.\n\n'
            '"Zero regressions," noted David Kim after checking 200 terminal fixtures against the reference table.\n'
        )
        res_exempt = analyze_markdown(exempt_draft, voice="technical")
        self.assertNotIn("AIR_QUOTE_OVERUSE", {i.code for i in res_exempt.issues})

        # Pinned ledger quote exemption
        ledger = CutLedger.new("airquote-test", base_voice=BaseVoiceConfig(voice="technical"))
        src = 'The audit report called the pipeline "fast", "clean", "simple", "lean", and "stable".'
        ingest_source(ledger, "doc://audit", src, role="reference")
        for tok in ("fast", "clean", "simple", "lean", "stable"):
            add_cut(
                ledger,
                kind="quote",
                authority="author_directive",
                payload={"speaker": "Audit Team", "quote": tok},
                source_uri="doc://audit",
                excerpt=tok,
            )
        pinned_draft = (
            "# Pinned terms review\n\n"
            'The pipeline stayed "fast", "clean", "simple", "lean", and "stable" across 5 test runs in staging.\n'
        )
        res_pinned = analyze_markdown(pinned_draft, voice="technical", ledger=ledger)
        self.assertNotIn("AIR_QUOTE_OVERUSE", {i.code for i in res_pinned.issues})

    def test_triplet_overuse_saturated_consecutive_and_isolated(self) -> None:
        self.assertEqual(ISSUE_CATEGORY_MAP.get("TRIPLET_OVERUSE"), "concision_and_craft")

        # 2 isolated triplets -> allowed
        ok_draft = (
            "# Storage engine notes\n\n"
            "Our storage layer handles reads, writes, and compaction on local NVMe disks across 3 regions. "
            "Short sentence here. Longer explanation about how the write-ahead log flushes frames to disk cleanly.\n\n"
            "During failover, replicas verify checksums before promoting a new leader. "
            "This keeps recovery predictable even when one rack loses power unexpectedly.\n\n"
            "Operators monitor latency, throughput, and disk saturation from one dashboard.\n"
        )
        res_ok = analyze_markdown(ok_draft, voice="technical")
        self.assertNotIn("TRIPLET_OVERUSE", {i.code for i in res_ok.issues})

        # Saturated triplets (>= 4 and > 4.5/1k) -> flagged
        saturated_draft = (
            "# Too many triads\n\n"
            "Our engine tracks latency, throughput, and memory across shards. "
            "It validates headers, payloads, and signatures on every packet. "
            "Teams configure retries, timeouts, and backoffs in YAML. "
            "The proxy logs errors, warnings, and traces to disk. "
            "Clients receive status, metadata, and diagnostics in JSON.\n"
        )
        res_sat = analyze_markdown(saturated_draft, voice="technical")
        tri_issues = [i for i in res_sat.issues if i.code == "TRIPLET_OVERUSE"]
        self.assertEqual(len(tri_issues), 1, msg=res_sat.issues)
        self.assertEqual(tri_issues[0].severity, "warning")

        # 3 consecutive paragraphs with 1 triplet each even when overall density < 4.5/1k
        long_filler = "\n\n".join(
            [
                "Every node checkpoints state every 30 seconds to keep crash recovery bounded. "
                "We verified this under packet loss."
            ]
            * 40
        )
        consec_draft = (
            "# Consecutive triplet streak\n\n"
            "Paragraph one checks latency, jitter, and throughput across nodes.\n\n"
            "Paragraph two validates schemas, indexes, and constraints on startup.\n\n"
            "Paragraph three tracks budgets, alerts, and escalations during rollouts.\n\n"
            + long_filler
            + "\n"
        )
        res_consec = analyze_markdown(consec_draft, voice="technical")
        self.assertIn("TRIPLET_OVERUSE", {i.code for i in res_consec.issues})

    def test_monotonous_rhythm_and_burstiness_cv(self) -> None:
        self.assertEqual(ISSUE_CATEGORY_MAP.get("MONOTONOUS_RHYTHM"), "concision_and_craft")

        # 12 identical-length 18-word sentences -> CV == 0.0 -> MONOTONOUS_RHYTHM
        uniform_sent = (
            "Our platform engineering team measures container startup latency across "
            "production clusters during every automated deployment window each morning."
        )
        metronome_draft = (
            "# Uniform cadence test\n\n"
            + "\n\n".join([" ".join([uniform_sent] * 3)] * 4)
            + "\n"
        )
        res_flat = analyze_markdown(metronome_draft, voice="technical")
        self.assertLess(res_flat.metrics.sentence_length_cv, 0.1)
        flat_issues = [i for i in res_flat.issues if i.code == "MONOTONOUS_RHYTHM"]
        self.assertEqual(len(flat_issues), 1, msg=res_flat.issues)
        self.assertEqual(flat_issues[0].severity, "warning")

        # Bursty prose mixing short punchy sentences with longer technical ones -> CV >= 0.45 -> clean
        bursty_draft = (
            "# Bursty engineering cadence\n\n"
            "Cold starts hurt. When a regional autoscaler wakes up 40 containers at once to absorb a sudden spike in traffic, "
            "every extra millisecond spent importing unused libraries delays real customer requests. We learned this the hard way.\n\n"
            "First, we profiled imports. Python loaded 28 standard and third-party modules before parsing a single command-line flag, "
            "adding 95 ms to startup even before opening our configuration file. That surprised us.\n\n"
            "So we cut them. By replacing eager top-level imports with focused stdlib parsers and precompiled regex tables, "
            "median cold start fell from 210 ms to 88 ms across 3 regions without changing any external behavior. Simple beats clever.\n\n"
            "Next came memory. Lower RSS meant tighter bin-packing on small nodes, cutting monthly compute spend by 32% while keeping "
            "p99 latency flat under 4x synthetic load tests. You can reproduce the numbers locally.\n"
        )
        res_burst = analyze_markdown(bursty_draft, voice="technical")
        self.assertGreaterEqual(res_burst.metrics.sentence_length_cv, 0.45)
        self.assertNotIn("MONOTONOUS_RHYTHM", {i.code for i in res_burst.issues})

        # Verify CLI human report surfaces Burstiness CV
        report_text = _format_human_report(Path("bursty.md"), res_burst)
        self.assertIn("Burstiness CV:", report_text)

    def test_bullet_overuse_escaped_slide_deck(self) -> None:
        self.assertEqual(ISSUE_CATEGORY_MAP.get("BULLET_OVERUSE"), "structure_and_scannability")

        bullets = "\n".join(
            [
                f"* **Check {i}:** Verify replication lag stays under {i + 5} ms across regional replicas before shifting traffic to secondary nodes."
                for i in range(1, 13)
            ]
        )
        slide_deck_draft = (
            "# Escaped slide deck\n\n"
            "We rolled out twelve operational checks across our storage clusters to keep failover reliable during regional maintenance.\n\n"
            + bullets
            + "\n\n"
            "Everything is ready for your teams to deploy across production environments today.\n"
        )
        res_tech = analyze_markdown(slide_deck_draft, voice="technical")
        self.assertGreater(res_tech.metrics.bullet_block_ratio, 0.55)
        self.assertIn("BULLET_OVERUSE", {i.code for i in res_tech.issues})

        res_exec = analyze_markdown(slide_deck_draft, voice="executive")
        self.assertGreater(res_exec.metrics.bullet_block_ratio, 0.70)
        self.assertIn("BULLET_OVERUSE", {i.code for i in res_exec.issues})

    def test_evolution_survival_supports_new_profile_bounds(self) -> None:
        ledger = CutLedger.new("surv-bounds", base_voice=BaseVoiceConfig(voice="technical"))
        add_cut(
            ledger,
            kind="delta",
            authority="publisher_policy",
            payload={"field": "max_bullet_block_ratio", "value": 0.40},
        )
        add_cut(
            ledger,
            kind="delta",
            authority="publisher_policy",
            payload={"field": "min_sentence_length_cv", "value": 0.40},
        )
        bursty_prose = (
            "# Clean prose\n\n"
            "Locks fail fast. When a distributed worker loses its lease mid-request, the coordinator rejects stale writes "
            "immediately so downstream caches never serve torn state across regions. That matters.\n\n"
            "Retries help. Yet blind retries without jitter turn brief network blips into full thundering-herd outages across 6 clusters. "
            "Bound them.\n"
        )
        report = measure_edit_survival(bursty_prose, bursty_prose, ledger=ledger, voice="technical")
        self.assertEqual(len(report.reverted_cuts), 0, msg=report.reverted_cuts)
        self.assertEqual(len(report.survived_cuts), 2)
        details = {c.target: c.detail for c in report.survived_cuts}
        self.assertIn("bullet_block_ratio=", details["max_bullet_block_ratio=0.4"])
        self.assertIn("sentence_length_cv=", details["min_sentence_length_cv=0.4"])

        # Reverted case: uniform bullets violate both max_bullet_block_ratio=0.4 and min_sentence_length_cv=0.4
        flat_bullets = "# Flat\n\n" + "\n".join(
            ["* Uniform ten word bullet point measuring service latency across nodes."] * 6
        ) + "\n"
        rev_report = measure_edit_survival(bursty_prose, flat_bullets, ledger=ledger, voice="technical")
        self.assertEqual(len(rev_report.reverted_cuts), 2, msg=rev_report.reverted_cuts)

    def test_builtin_technical_archive_matches_category_b_benchmarks(self) -> None:
        res = analyze_markdown(_BUILTIN_TECHNICAL_ARCHIVE, voice="technical", use_default_office_rules=False)
        self.assertTrue(res.passed, msg=f"Unexpected archive failure: {res.issues}")
        self.assertEqual(res.issues, [], msg=f"Expected 0 issues on built-in technical archive, got: {res.issues}")
        self.assertEqual(res.trust_score.score, 100)
        self.assertGreaterEqual(res.metrics.sentence_length_cv, 0.44)
        self.assertLessEqual(res.metrics.bullet_block_ratio, 0.55)
        self.assertIn("| Image Variant |", _BUILTIN_TECHNICAL_ARCHIVE)
        self.assertIn("```bash", _BUILTIN_TECHNICAL_ARCHIVE)

    def test_review_regressions_probe_band_mix_attribution_and_inline_code(self) -> None:
        # 1. Narrow-band max_bullet_block_ratio tightening (0.45 -> 0.40) and min_sentence_length_cv (0.34 -> 0.40)
        #    must fire target transfer cleanly on technical voice.
        hyp_bul = RuleHypothesis(
            id="office-override-max-bullet-040",
            kind="profile_override",
            voice_scope="technical",
            value={"field": "max_bullet_block_ratio", "value": 0.40},
            severity="warning",
            rationale="Tighten technical bullet cap.",
        )
        ev_bul = evaluate_hypothesis(hyp_bul)
        self.assertTrue(ev_bul.target_transfer.passed, msg=ev_bul.target_transfer.detail)

        hyp_cv = RuleHypothesis(
            id="office-override-min-cv-040",
            kind="profile_override",
            voice_scope="technical",
            value={"field": "min_sentence_length_cv", "value": 0.40},
            severity="warning",
            rationale="Tighten technical burstiness CV.",
        )
        ev_cv = evaluate_hypothesis(hyp_cv)
        self.assertTrue(ev_cv.target_transfer.passed, msg=ev_cv.target_transfer.detail)

        # 2. Setting all SETTING_DIMENSIONS to technical via mix propagates allow_exclamation_marks=True
        all_tech_mix = resolve_voice_profile(mix={d: "technical" for d in SETTING_DIMENSIONS})
        self.assertTrue(all_tech_mix.allow_exclamation_marks)

        # 3. Common systems verbs (reads/writes/adds) must not suppress scare-quote spam in the same paragraph
        systems_scare = (
            "# Cache telemetry\n\n"
            'Our storage node reads blocks, writes snapshots, and adds a "smart" router with a "simple" cache '
            'that promises "magic" recovery and a "just works" fallback across 4 clusters. '
            "When nodes fail at 2 AM, operators inspect real queues instead of hiding state transitions.\n"
        )
        res_sys = analyze_markdown(systems_scare, voice="technical")
        self.assertIn("AIR_QUOTE_OVERUSE", {i.code for i in res_sys.issues})

        # 4. Uncontracted contrastive reversals trigger MODERN_AI_TIC, while inline code em-dashes do not
        uncontracted = "# State machine\n\nIt is not a cache; it is a state machine for locks.\n"
        res_unc = analyze_markdown(uncontracted, voice="technical")
        self.assertIn("MODERN_AI_TIC", {i.code for i in res_unc.issues})

        inline_code_dash = "# CLI flags\n\nRun `tool --flag — a — b` to inspect 4 shards cleanly.\n"
        res_code = analyze_markdown(inline_code_dash, voice="technical")
        self.assertNotIn("MODERN_AI_TIC", {i.code for i in res_code.issues})

    def test_voice_calibrated_max_sentence_words_and_evolution_support(self) -> None:
        self.assertEqual(EXECUTIVE_PROFILE.max_sentence_words, 34)
        self.assertEqual(CLOUD_TECHNICAL_PROFILE.max_sentence_words, 44)
        self.assertEqual(resolve_voice_profile(voice="blend").max_sentence_words, 39)
        self.assertEqual(resolve_voice_profile(mix={"cadence": "technical"}).max_sentence_words, 44)
        self.assertEqual(ALLOWED_PROFILE_OVERRIDE_FIELDS.get("max_sentence_words"), "int")
        self.assertIs(TUNABLE_VOICE_FIELDS.get("max_sentence_words"), int)

        # 40-word technical explanation: flagged in executive (>34), allowed in technical (<=44)
        sent_40 = (
            "During a typical debugging session on production clusters, an isolated sandbox uses full "
            "CPU capacity for two seconds to execute a test suite and then waits silently while the "
            "model streams tokens back or an engineer approves the next action."
        )
        draft_40 = f"# Sandbox lifecycle\n\n{sent_40}\n"
        res_exec_40 = analyze_markdown(draft_40, voice="executive")
        res_tech_40 = analyze_markdown(draft_40, voice="technical")
        self.assertIn("LONG_SENTENCE", {i.code for i in res_exec_40.issues})
        self.assertNotIn("LONG_SENTENCE", {i.code for i in res_tech_40.issues})

        # 48-word run-on: still flagged in technical (>44)
        sent_48 = (
            sent_40[:-1]
            + " without releasing reserved virtual machine cores or memory allocations across multiple regions."
        )
        res_tech_48 = analyze_markdown(f"# Sandbox lifecycle\n\n{sent_48}\n", voice="technical")
        self.assertIn("LONG_SENTENCE", {i.code for i in res_tech_48.issues})

        # Evolution FGSE target transfer + survival support for max_sentence_words tightening (44 -> 36)
        hyp = RuleHypothesis(
            id="office-override-max-sent-36",
            kind="profile_override",
            voice_scope="technical",
            value={"field": "max_sentence_words", "value": 36},
            severity="warning",
            rationale="Tighten technical single-sentence ceiling.",
        )
        ev = evaluate_hypothesis(hyp)
        self.assertTrue(ev.target_transfer.passed, msg=ev.target_transfer.detail)

        ledger = CutLedger.new("surv-max-sent", base_voice=BaseVoiceConfig(voice="technical"))
        add_cut(
            ledger,
            kind="delta",
            authority="publisher_policy",
            payload={"field": "max_sentence_words", "value": 36},
        )
        surv_ok = measure_edit_survival(draft_40, "# Clean\n\nShort sentences stay readable across 4 regions.\n", ledger=ledger, voice="technical")
        self.assertEqual(len(surv_ok.survived_cuts), 1)
        surv_rev = measure_edit_survival("# Clean\n\nShort.\n", draft_40, ledger=ledger, voice="technical")
        self.assertEqual(len(surv_rev.reverted_cuts), 1)

    def test_lone_marker_multiline_bullets_parsed_cleanly(self) -> None:
        from glowworm.analyzer import _parse_markdown_blocks

        md = (
            "# Agent sandbox isolation\n\n"
            "Choose between two options:\n\n"
            "-\n"
            "_User-space kernel sandboxes (gVisor):_ Intercepts syscalls before touching the host OS.\n\n"
            "*\n"
            "**Lightweight microVMs (Firecracker):** Boots a tiny dedicated kernel in 125 ms.\n\n"
            "1.\n"
            "Stream audit logs outside the container.\n\n"
            "---\n\n"
            "- - -\n\n"
            "-\n\n"
            "Keep credentials outside the sandbox.\n"
        )
        blocks, _ = _parse_markdown_blocks(md)
        bullets = [b for b in blocks if b[1] == "bullet"]
        self.assertEqual(len(bullets), 3, msg=blocks)
        self.assertFalse(bullets[0][3].startswith("-"))
        self.assertTrue(bullets[0][3].startswith("User-space kernel sandboxes"))
        self.assertTrue(bullets[1][2].startswith("**Lightweight microVMs"))
        self.assertEqual(bullets[2][3], "Stream audit logs outside the container.")
        # Horizontal rule and lone blank dash must not produce spurious blocks
        paras = [b for b in blocks if b[1] == "paragraph"]
        self.assertEqual([p[3] for p in paras], ["Choose between two options:", "Keep credentials outside the sandbox."])


if __name__ == "__main__":
    unittest.main()
