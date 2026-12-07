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
"""Unit and CLI tests for Glowworm V2 Lifted Evidence Cuts Memory Box."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

from glowworm.cli import main as cli_main
from glowworm.cuts import (
    BaseVoiceConfig,
    CoreCap,
    CutLedger,
    CutValidationError,
    add_cut,
    add_cuts_batch,
    add_guard,
    build_brief,
    evaluate_ledger,
    format_inspect_report,
    ingest_source,
    init_ledger,
    load_ledger,
    query_cuts,
    resolve_effective_profile,
    resolve_ledger_path,
    save_ledger,
    select_core,
    transport_source,
)


class TestLedgerPersistence(unittest.TestCase):
    def test_init_load_save_roundtrip_and_duplicate_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "memory"
            ledger, path = init_ledger("gemini-drift-post", memory_dir=mem)
            self.assertEqual(path, mem / "gemini-drift-post.cuts.json")
            self.assertEqual(ledger.schema_version, "1.0")
            self.assertEqual(ledger.core_cap.max_items, 12)
            self.assertEqual(ledger.core_cap.max_chars, 2400)
            loaded = load_ledger("gemini-drift-post", memory_dir=mem)
            self.assertEqual(loaded.article_id, "gemini-drift-post")
            with self.assertRaises(CutValidationError) as ctx:
                init_ledger("gemini-drift-post", memory_dir=mem)
            self.assertEqual(ctx.exception.code, "LEDGER_EXISTS")
            ledger2, _ = init_ledger("gemini-drift-post", memory_dir=mem, force=True)
            self.assertEqual(ledger2.leaves, [])

    def test_invalid_article_id_and_symlink_escape_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "memory"
            mem.mkdir()
            for bad in ("../escape", "a/b", "UpperCase", "", ".hidden"):
                with self.assertRaises(CutValidationError) as ctx:
                    resolve_ledger_path(bad, memory_dir=mem)
                self.assertEqual(ctx.exception.code, "INVALID_ARTICLE_ID")
            outside = Path(tmp) / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            (mem / "sneaky.cuts.json").symlink_to(outside)
            with self.assertRaises(CutValidationError) as ctx:
                resolve_ledger_path("sneaky", memory_dir=mem)
            self.assertEqual(ctx.exception.code, "INVALID_ARTICLE_ID")

    def test_unsupported_schema_and_corrupt_json_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "memory"
            mem.mkdir()
            (mem / "badver.cuts.json").write_text('{"schema_version": "2.0"}', encoding="utf-8")
            with self.assertRaises(CutValidationError) as ctx:
                load_ledger("badver", memory_dir=mem)
            self.assertEqual(ctx.exception.code, "UNSUPPORTED_SCHEMA_VERSION")
            (mem / "broken.cuts.json").write_text("{not json", encoding="utf-8")
            with self.assertRaises(CutValidationError) as ctx:
                load_ledger("broken", memory_dir=mem)
            self.assertEqual(ctx.exception.code, "CORRUPT_LEDGER")

    def test_corrupt_leaf_or_guard_kind_or_authority_rejected_on_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "memory"
            ledger, path = init_ledger("tampered", memory_dir=mem)
            data = ledger.to_dict()
            data["leaves"] = [{
                "id": "cut_0001",
                "kind": "bogus_kind",
                "authority": "author_directive",
                "payload": {"instruction": "x"},
                "created_at": "2026-12-01T00:00:00Z",
            }]
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(CutValidationError) as ctx:
                load_ledger("tampered", memory_dir=mem)
            self.assertEqual(ctx.exception.code, "CORRUPT_LEDGER")

            data["leaves"][0]["kind"] = "rule"
            data["leaves"][0]["authority"] = "bogus_authority"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(CutValidationError) as ctx2:
                load_ledger("tampered", memory_dir=mem)
            self.assertEqual(ctx2.exception.code, "CORRUPT_LEDGER")

            data["leaves"][0]["authority"] = "author_directive"
            data["guards"] = [{
                "id": "grd_0001",
                "kind": "bogus_guard",
                "target_id": "cut_0001",
                "defeater_id": None,
                "authority": "author_directive",
                "reason": "x",
                "created_at": "2026-12-01T00:00:00Z",
            }]
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(CutValidationError) as ctx3:
                load_ledger("tampered", memory_dir=mem)
            self.assertEqual(ctx3.exception.code, "CORRUPT_LEDGER")


class TestIngestionAndBatch(unittest.TestCase):
    SAMPLE_SOURCE = (
        "Intro paragraph — with an em-dash and “smart quotes”.\n\n"
        "Prefix caching cuts median latency by 15% when\n"
        "caching is enabled on paid tiers.\n\n"
        "\"We cut review time from 60 minutes to 5 minutes,\" said Maria Silva."
    )

    def test_ingest_and_verbatim_anchoring_including_wrapped_unicode(self) -> None:
        ledger = CutLedger.new("post-1")
        snap = ingest_source(ledger, "gdoc://1/t.0", self.SAMPLE_SOURCE)
        self.assertEqual(snap.revision, 1)
        self.assertEqual(len(snap.paragraphs), 3)
        with self.assertRaises(CutValidationError) as ctx:
            ingest_source(ledger, "gdoc://1/t.0", self.SAMPLE_SOURCE)
        self.assertEqual(ctx.exception.code, "SOURCE_ALREADY_EXISTS")

        leaf, _ = add_cut(
            ledger,
            kind="evidence",
            authority="author_directive",
            source_uri="gdoc://1/t.0",
            excerpt="15% when caching is enabled on paid tiers.",
            payload={
                "claim": "Prefix caching cuts median latency by 15%.",
                "metric": "15%",
                "qualifier": "when caching is enabled on paid tiers",
                "required_terms": ["prefix caching", "paid tiers"],
            },
        )
        norm_text = "\n\n".join(p.text for p in snap.paragraphs)
        s, e = leaf.source.char_span
        self.assertEqual(norm_text[s:e], "15% when\ncaching is enabled on paid tiers.")
        self.assertEqual(leaf.source.paragraph_hashes, [snap.paragraphs[1].sha256])

        q_leaf, _ = add_cut(
            ledger,
            kind="quote",
            authority="author_directive",
            source_uri="gdoc://1/t.0",
            payload={"quote": "We cut review time from 60 minutes to 5 minutes", "speaker": "Maria Silva"},
        )
        self.assertEqual(q_leaf.source.paragraph_hashes, [snap.paragraphs[2].sha256])
        with self.assertRaises(CutValidationError) as bad:
            add_cut(
                ledger,
                kind="evidence",
                authority="author_directive",
                source_uri="gdoc://1/t.0",
                excerpt="cuts median latency by 25%",
                payload={"claim": "Latency cut 25%", "metric": "25%", "qualifier": "paid tiers"},
            )
        self.assertEqual(bad.exception.code, "EXCERPT_NOT_FOUND")

        dup_ledger = CutLedger.new("post-dup")
        ingest_source(dup_ledger, "file://dup.md", "Alpha 10ms.\n\nBeta 10ms.")
        occ2, _ = add_cut(
            dup_ledger,
            kind="evidence",
            authority="author_directive",
            source_uri="file://dup.md",
            excerpt="10ms",
            occurrence=2,
            payload={"claim": "Beta latency 10ms", "metric": "10ms", "qualifier": "Beta path"},
        )
        self.assertEqual(occ2.source.paragraph_hashes, [dup_ledger.sources["file://dup.md"].paragraphs[1].sha256])

    def test_payload_validation_strict_bool_and_guard_cycle(self) -> None:
        ledger = CutLedger.new("post-2")
        for bad_payload, code in (
            ({"field": "max_para_words", "value": True}, "INVALID_PAYLOAD"),
            ({"field": "name", "value": "custom"}, "INVALID_DELTA_FIELD"),
        ):
            with self.assertRaises(CutValidationError) as ctx:
                add_cut(ledger, kind="delta", authority="author_directive", payload=bad_payload)
            self.assertEqual(ctx.exception.code, code)
        with self.assertRaises(CutValidationError) as ctx:
            add_cut(
                ledger,
                kind="evidence",
                authority="author_directive",
                payload={"claim": "15% faster", "metric": "15%", "qualifier": ""},
            )
        self.assertEqual(ctx.exception.code, "INVALID_PAYLOAD")

        c1, _ = add_cut(
            ledger,
            kind="delta",
            authority="author_directive",
            payload={"field": "allow_markdown_tables", "value": True},
        )
        self.assertEqual(c1.topic_key, "delta:allow_markdown_tables")
        c2, g1 = add_cut(
            ledger,
            kind="delta",
            authority="author_directive",
            payload={"field": "allow_markdown_tables", "value": False},
            supersedes=c1.id,
        )
        self.assertIsNotNone(g1)
        with self.assertRaises(CutValidationError) as cyc:
            add_guard(
                ledger,
                kind="supersedes",
                target_id=c2.id,
                defeater_id=c1.id,
                authority="author_directive",
                reason="loop",
            )
        self.assertEqual(cyc.exception.code, "GUARD_CYCLE")

    def test_add_cuts_batch_all_or_nothing_and_non_list_rejection(self) -> None:
        ledger = CutLedger.new("post-3")
        ingest_source(ledger, "gdoc://1/t.0", self.SAMPLE_SOURCE)
        with self.assertRaises(CutValidationError) as bad_type:
            add_cuts_batch(ledger, {"kind": "rule"})
        self.assertEqual(bad_type.exception.code, "BATCH_VALIDATION_FAILED")

        batch = [
            {
                "kind": "prohibition",
                "authority": "publisher_policy",
                "payload": {
                    "claim_or_entity": "GA",
                    "reason": "Preview only",
                    "forbidden_terms": ["generally available"],
                },
            },
            {
                "kind": "evidence",
                "authority": "author_directive",
                "source_uri": "gdoc://1/t.0",
                "excerpt": "NOT IN SOURCE",
                "payload": {"claim": "Fake", "metric": "99%", "qualifier": "fake"},
            },
        ]
        with self.assertRaises(CutValidationError) as ctx:
            add_cuts_batch(ledger, batch)
        self.assertEqual(ctx.exception.code, "BATCH_VALIDATION_FAILED")
        self.assertEqual(len(ctx.exception.details), 1)
        self.assertEqual(ctx.exception.details[0]["index"], 1)
        self.assertEqual(ledger.leaves, [])

    def test_add_cut_failure_does_not_mutate_ledger_and_unhashable_batch_fields_handled(self) -> None:
        ledger = CutLedger.new("post-4")
        c1, _ = add_cut(ledger, kind="rule", authority="author_directive", payload={"instruction": "Original"})
        # Whitespace-only supersedes_reason falls back cleanly instead of mutating and throwing
        c2, g1 = add_cut(
            ledger,
            kind="rule",
            authority="author_directive",
            payload={"instruction": "Replacement"},
            supersedes=c1.id,
            supersedes_reason="   ",
        )
        self.assertIsNotNone(g1)
        self.assertEqual(g1.reason, "Superseded by newer cut")

        # Non-string supersedes fails before mutating ledger.leaves
        before_count = len(ledger.leaves)
        with self.assertRaises(CutValidationError):
            add_cut(
                ledger,
                kind="rule",
                authority="author_directive",
                payload={"instruction": "Should not commit"},
                supersedes=["cut_0001"],  # type: ignore[arg-type]
            )
        self.assertEqual(len(ledger.leaves), before_count)

        # Unhashable fields inside add_cuts_batch yield BATCH_VALIDATION_FAILED (never TypeError)
        with self.assertRaises(CutValidationError) as ctx:
            add_cuts_batch(ledger, [{
                "kind": "rule",
                "authority": "author_directive",
                "source_uri": ["not-a-string"],
                "supersedes": {"bad": True},
                "payload": {"instruction": "Bad types"},
            }])
        self.assertEqual(ctx.exception.code, "BATCH_VALIDATION_FAILED")
        self.assertEqual(len(ledger.leaves), before_count)


class TestEvaluationAndLifting(unittest.TestCase):
    def test_authority_override_conflict_dedup_and_resolution(self) -> None:
        ledger = CutLedger.new("eval-1")
        a1, _ = add_cut(ledger, kind="rule", authority="author_directive", topic_key="tone", payload={"instruction": "Keep tone formal"})
        a2, _ = add_cut(ledger, kind="rule", authority="author_directive", topic_key="tone", payload={"instruction": "Keep tone conversational"})
        rep = evaluate_ledger(ledger)
        self.assertEqual({e.leaf.id for e in rep.contested}, {a1.id, a2.id})
        self.assertEqual(rep.by_id[a1.id].p_eff, 1)
        self.assertEqual(rep.by_id[a1.id].n_eff, 1)

        p1, _ = add_cut(ledger, kind="rule", authority="publisher_policy", topic_key="tone", payload={"instruction": "Enforce Google Cloud executive tone"})
        rep2 = evaluate_ledger(ledger)
        self.assertEqual([e.leaf.id for e in rep2.binding], [p1.id])
        self.assertEqual(rep2.contested, [])
        self.assertEqual(rep2.by_id[a1.id].status, "OVERRIDDEN_BY_AUTHORITY")

        p1_dup, _ = add_cut(ledger, kind="rule", authority="publisher_policy", topic_key="tone", payload={"instruction": "Enforce Google Cloud executive tone"})
        rep3 = evaluate_ledger(ledger)
        self.assertEqual([e.leaf.id for e in rep3.binding], [p1.id])
        self.assertEqual(rep3.by_id[p1_dup.id].status, "DUPLICATE_INACTIVE")

        r_ledger = CutLedger.new("eval-res")
        x1, _ = add_cut(r_ledger, kind="rule", authority="author_directive", topic_key="cta", payload={"instruction": "Link to Console"})
        x2, _ = add_cut(r_ledger, kind="rule", authority="author_directive", topic_key="cta", payload={"instruction": "Link to GitHub"})
        add_guard(r_ledger, kind="resolves_conflict", target_id=x1.id, defeater_id=x2.id, authority="author_directive", reason="Use GitHub CTA")
        rep_res = evaluate_ledger(r_ledger)
        self.assertEqual([e.leaf.id for e in rep_res.binding], [x2.id])
        self.assertEqual(rep_res.by_id[x1.id].status, "RESOLVED_INACTIVE")

    def test_retracted_defeater_restores_target_and_advisory_challenges(self) -> None:
        ledger = CutLedger.new("eval-2")
        c1, _ = add_cut(ledger, kind="delta", authority="author_directive", payload={"field": "allow_markdown_tables", "value": True})
        c2, _ = add_cut(ledger, kind="delta", authority="author_directive", payload={"field": "allow_markdown_tables", "value": False}, supersedes=c1.id)
        self.assertEqual([e.leaf.id for e in evaluate_ledger(ledger).binding], [c2.id])

        add_guard(ledger, kind="opposes", target_id=c2.id, defeater_id=None, authority="author_directive", reason="Undo switch")
        rep = evaluate_ledger(ledger)
        self.assertEqual([e.leaf.id for e in rep.binding], [c1.id])
        self.assertEqual(rep.by_id[c2.id].status, "RETRACTED")

        rev, _ = add_cut(ledger, kind="rule", authority="reviewer_suggestion", payload={"instruction": "Maybe add a meme"})
        add_guard(ledger, kind="supersedes", target_id=c1.id, defeater_id=rev.id, authority="reviewer_suggestion", reason="Prefer no tables")
        rep2 = evaluate_ledger(ledger)
        self.assertEqual([e.leaf.id for e in rep2.binding], [c1.id])
        self.assertEqual([e.leaf.id for e in rep2.advisory], [rev.id])
        self.assertEqual(len(rep2.advisory_challenges), 1)

    def test_lifting_profile_reconstruction_and_contested_delta_exclusion(self) -> None:
        ledger = CutLedger.new("eval-3", base_voice=BaseVoiceConfig(voice="executive"))
        d1, _ = add_cut(ledger, kind="delta", authority="author_directive", payload={"field": "soft_max_words", "value": 1200})
        d2, _ = add_cut(ledger, kind="delta", authority="author_directive", payload={"field": "banned_terms", "value": ["synergy"]})
        d3, _ = add_cut(ledger, kind="delta", authority="author_directive", payload={"field": "banned_terms", "value": ["best-in-class"]})
        add_cut(ledger, kind="delta", authority="author_directive", payload={"field": "max_para_words", "value": 90})
        add_cut(ledger, kind="delta", authority="author_directive", payload={"field": "max_para_words", "value": 100})
        eff = resolve_effective_profile(ledger)
        self.assertEqual(eff.profile.soft_max_words, 1200)
        self.assertEqual(eff.profile.max_para_words, 115)
        self.assertEqual(eff.extra_banned_terms, ["best-in-class", "synergy"])
        self.assertEqual(set(eff.applied_delta_ids), {d1.id, d2.id, d3.id})
        self.assertEqual(len(eff.contested_deltas), 2)

    def test_advisory_opposes_not_blocker_step3_clears_opposes_and_chain_stays_superseded(self) -> None:
        # 1. Two reviewer_suggestion leaves opposing each other must stay ADVISORY, never CONTESTED blockers
        adv_ledger = CutLedger.new("eval-adv")
        r1, _ = add_cut(adv_ledger, kind="rule", authority="reviewer_suggestion", payload={"instruction": "Add metaphor"})
        r2, _ = add_cut(adv_ledger, kind="rule", authority="reviewer_suggestion", payload={"instruction": "Skip metaphor"})
        add_guard(adv_ledger, kind="opposes", target_id=r1.id, defeater_id=r2.id, authority="reviewer_suggestion", reason="Different opinions")
        adv_rep = evaluate_ledger(adv_ledger)
        self.assertEqual(adv_rep.contested, [])
        self.assertEqual({e.leaf.id for e in adv_rep.advisory}, {r1.id, r2.id})
        self.assertFalse(build_brief(adv_ledger)["has_blockers"])

        # 2. Step 3 authority override of a1 must clear explicit opposes contention on a2
        ov_ledger = CutLedger.new("eval-ov")
        a1, _ = add_cut(ov_ledger, kind="rule", authority="author_directive", topic_key="tone", payload={"instruction": "Casual tone"})
        a2, _ = add_cut(ov_ledger, kind="rule", authority="author_directive", payload={"instruction": "Keep intro brief"})
        add_guard(ov_ledger, kind="opposes", target_id=a1.id, defeater_id=a2.id, authority="author_directive", reason="Tension")
        self.assertEqual({e.leaf.id for e in evaluate_ledger(ov_ledger).contested}, {a1.id, a2.id})
        p1, _ = add_cut(ov_ledger, kind="rule", authority="publisher_policy", topic_key="tone", payload={"instruction": "Executive tone"})
        ov_rep = evaluate_ledger(ov_ledger)
        self.assertEqual(ov_rep.contested, [])
        self.assertEqual(ov_rep.by_id[a1.id].status, "OVERRIDDEN_BY_AUTHORITY")
        self.assertEqual({e.leaf.id for e in ov_rep.binding}, {p1.id, a2.id})

        # 3. 3-step supersession chain (c3 -> c2 -> c1) keeps both c1 and c2 SUPERSEDED
        ch_ledger = CutLedger.new("eval-chain")
        c1, _ = add_cut(ch_ledger, kind="delta", authority="author_directive", payload={"field": "soft_max_words", "value": 900})
        c2, _ = add_cut(ch_ledger, kind="delta", authority="author_directive", payload={"field": "soft_max_words", "value": 1000}, supersedes=c1.id)
        c3, _ = add_cut(ch_ledger, kind="delta", authority="author_directive", payload={"field": "soft_max_words", "value": 1100}, supersedes=c2.id)
        ch_rep = evaluate_ledger(ch_ledger)
        self.assertEqual([e.leaf.id for e in ch_rep.binding], [c3.id])
        self.assertEqual(ch_rep.by_id[c1.id].status, "SUPERSEDED")
        self.assertEqual(ch_rep.by_id[c2.id].status, "SUPERSEDED")


class TestTransportAndRetrieval(unittest.TestCase):
    def test_transport_shifts_spans_keeps_stale_across_revs_and_recovers_on_revert(self) -> None:
        p1 = "Paragraph one stays identical."
        p2 = "Latency drops by 15% with prefix caching."
        p3 = "Paragraph three says 100 partners joined."
        ledger = CutLedger.new("trans-1")
        ingest_source(ledger, "gdoc://1/t.0", f"{p1}\n\n{p2}\n\n{p3}")
        c1, _ = add_cut(ledger, kind="evidence", authority="author_directive", source_uri="gdoc://1/t.0", excerpt="stays identical", payload={"claim": "P1 unchanged"})
        c2, _ = add_cut(ledger, kind="evidence", authority="author_directive", source_uri="gdoc://1/t.0", excerpt="15% with prefix caching", payload={"claim": "Latency 15%", "metric": "15%", "qualifier": "with prefix caching"})
        c3, _ = add_cut(ledger, kind="evidence", authority="author_directive", source_uri="gdoc://1/t.0", excerpt="100 partners joined", payload={"claim": "100 partners", "metric": "100", "qualifier": "launch cohort"})

        p2_v2 = "Latency drops by 22% with prefix caching and quantization enabled."
        t2 = transport_source(ledger, "gdoc://1/t.0", f"{p1}\n\n{p2_v2}\n\n{p3}")
        self.assertEqual(t2.revision, 2)
        self.assertEqual(set(t2.transported_ids), {c1.id, c3.id})
        self.assertEqual(t2.stale_ids, [c2.id])
        self.assertEqual([e.leaf.id for e in evaluate_ledger(ledger).stale], [c2.id])
        norm_v2 = f"{p1}\n\n{p2_v2}\n\n{p3}"
        s3, e3 = ledger.leaves[2].source.char_span
        self.assertEqual(norm_v2[s3:e3], "100 partners joined")

        t3 = transport_source(ledger, "gdoc://1/t.0", f"Paragraph one revised.\n\n{p2_v2}\n\n{p3}")
        self.assertEqual(set(t3.stale_ids), {c1.id, c2.id})
        self.assertEqual(t3.transported_ids, [c3.id])

        t4 = transport_source(ledger, "gdoc://1/t.0", f"Paragraph one revised.\n\n{p2}\n\n{p3}")
        self.assertEqual(set(t4.transported_ids), {c2.id, c3.id})
        self.assertEqual(t4.stale_ids, [c1.id])

    def test_core_cap_brief_excludes_raw_source_and_inspect_pure_stdout(self) -> None:
        ledger = CutLedger.new("brief-1", core_cap=CoreCap(max_items=2, max_chars=2400))
        ingest_source(ledger, "gdoc://1/t.0", "SECRET_RAW_SOURCE_MARKER\n\nSecond paragraph with 5ms latency on TPU v6.")
        r_auth, _ = add_cut(ledger, kind="rule", authority="author_directive", core=True, payload={"instruction": "Author core rule"})
        r_pub, _ = add_cut(ledger, kind="rule", authority="publisher_policy", core=True, payload={"instruction": "Publisher core rule"})
        r_extra, _ = add_cut(ledger, kind="rule", authority="author_directive", core=True, payload={"instruction": "Third core rule overflows"})
        add_cut(ledger, kind="rule", authority="reviewer_suggestion", payload={"instruction": "Advisory tip"})

        brief = build_brief(ledger)
        self.assertTrue(brief["ok"])
        self.assertFalse(brief["has_blockers"])
        self.assertEqual([item["id"] for item in brief["core"]], [r_pub.id, r_auth.id])
        self.assertEqual(brief["core_overflow_ids"], [r_extra.id])
        self.assertEqual(brief["advisory_count"], 1)
        self.assertEqual(brief["advisory"], [])
        self.assertNotIn("SECRET_RAW_SOURCE_MARKER", json.dumps(brief))

        tight = CutLedger.new("tight-1", core_cap=CoreCap(max_items=10, max_chars=220))
        t1, _ = add_cut(tight, kind="rule", authority="publisher_policy", core=True, payload={"instruction": "A" * 120})
        t2, _ = add_cut(tight, kind="rule", authority="author_directive", core=True, payload={"instruction": "B" * 120})
        core_items, overflow = select_core(tight)
        self.assertEqual([c["id"] for c in core_items], [t1.id])
        self.assertEqual(overflow, [t2.id])
        self.assertEqual([q["id"] for q in query_cuts(ledger, status="advisory", authority="reviewer_suggestion")], [ledger.leaves[3].id])

        report_txt = format_inspect_report(ledger)
        self.assertIn("brief-1", report_txt)
        self.assertIn(r_pub.id, report_txt)


class TestCutsCLI(unittest.TestCase):
    def test_end_to_end_cli_flow_exit_codes_and_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            src1 = Path(tmp) / "notes_v1.md"
            src2 = Path(tmp) / "notes_v2.md"
            batch_file = Path(tmp) / "batch.json"
            src1.write_text("First block.\n\nPrefix caching saves 15% on paid tiers.", encoding="utf-8")
            src2.write_text("First block.\n\nPrefix caching saves 20% on paid tiers.", encoding="utf-8")
            batch_file.write_text(json.dumps([
                {
                    "kind": "evidence",
                    "authority": "author_directive",
                    "core": True,
                    "source_uri": "file://notes.md",
                    "excerpt": "saves 15% on paid tiers",
                    "payload": {"claim": "Saves 15%", "metric": "15%", "qualifier": "on paid tiers", "required_terms": ["paid tiers"]},
                },
                {
                    "kind": "prohibition",
                    "authority": "publisher_policy",
                    "core": True,
                    "payload": {"claim_or_entity": "GA", "reason": "Preview only", "forbidden_terms": ["general availability"]},
                },
            ]), encoding="utf-8")

            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(cli_main(["cuts", "init", "demo-art", "--memory-dir", str(mem), "--json"]), 0)
                self.assertEqual(cli_main(["cuts", "ingest-source", "demo-art", "--memory-dir", str(mem), "--uri", "file://notes.md", "--file", str(src1), "--json"]), 0)
                self.assertEqual(cli_main(["cuts", "add-batch", "demo-art", "--memory-dir", str(mem), "--file", str(batch_file), "--json"]), 0)

            brief_buf = io.StringIO()
            with redirect_stdout(brief_buf):
                self.assertEqual(cli_main(["cuts", "brief", "demo-art", "--memory-dir", str(mem)]), 0)
            brief = json.loads(brief_buf.getvalue())
            self.assertFalse(brief["has_blockers"])
            self.assertEqual(len(brief["binding"]["evidence"]), 1)
            self.assertEqual(len(brief["binding"]["prohibitions"]), 1)

            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["cuts", "transport", "demo-art", "--memory-dir", str(mem), "--uri", "file://notes.md", "--file", str(src2), "--json"]), 0)
                self.assertEqual(cli_main(["cuts", "brief", "demo-art", "--memory-dir", str(mem), "--fail-on-blockers"]), 1)

            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["cuts", "add", "demo-art", "--memory-dir", str(mem), "--kind", "delta", "--authority", "author_directive", "--field", "soft_max_words", "--value-json", "1250", "--json"]), 0)
            rp_buf = io.StringIO()
            with redirect_stdout(rp_buf):
                self.assertEqual(cli_main(["cuts", "resolve-profile", "demo-art", "--memory-dir", str(mem)]), 0)
            self.assertEqual(json.loads(rp_buf.getvalue())["profile"]["soft_max_words"], 1250)

            bad_json = Path(tmp) / "bad.json"
            bad_json.write_text("{broken", encoding="utf-8")
            non_list_json = Path(tmp) / "obj.json"
            non_list_json.write_text('{"kind": "rule"}', encoding="utf-8")
            before_batch_err = (mem / "demo-art.cuts.json").read_text(encoding="utf-8")
            err_buf1 = io.StringIO()
            with redirect_stderr(io.StringIO()), redirect_stdout(err_buf1):
                self.assertEqual(cli_main(["cuts", "add-batch", "demo-art", "--memory-dir", str(mem), "--file", str(bad_json), "--json"]), 2)
            self.assertEqual(json.loads(err_buf1.getvalue())["error_code"], "CLI_INPUT_ERROR")
            err_buf2 = io.StringIO()
            with redirect_stderr(io.StringIO()), redirect_stdout(err_buf2):
                self.assertEqual(cli_main(["cuts", "add-batch", "demo-art", "--memory-dir", str(mem), "--file", str(non_list_json), "--json"]), 1)
            err2_payload = json.loads(err_buf2.getvalue())
            self.assertFalse(err2_payload["ok"])
            self.assertEqual(err2_payload["error_code"], "BATCH_VALIDATION_FAILED")
            self.assertEqual((mem / "demo-art.cuts.json").read_text(encoding="utf-8"), before_batch_err)
            with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["cuts", "brief", "missing-id", "--memory-dir", str(mem)]), 2)

            old_env = os.environ.get("GLOWWORM_MEMORY_DIR")
            try:
                os.environ["GLOWWORM_MEMORY_DIR"] = str(mem)
                q_buf = io.StringIO()
                with redirect_stdout(q_buf):
                    self.assertEqual(cli_main(["cuts", "query", "demo-art", "--kind", "prohibition"]), 0)
                self.assertEqual(json.loads(q_buf.getvalue())["count"], 1)
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["cuts", "guard", "demo-art", "--kind", "opposes", "--target", "cut_0002", "--authority", "publisher_policy", "--reason", "GA approved", "--json"]), 0)
            finally:
                if old_env is None:
                    os.environ.pop("GLOWWORM_MEMORY_DIR", None)
                else:
                    os.environ["GLOWWORM_MEMORY_DIR"] = old_env

            before_files = sorted(p.name for p in mem.iterdir())
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["cuts", "inspect", "demo-art", "--memory-dir", str(mem)]), 0)
            self.assertEqual(sorted(p.name for p in mem.iterdir()), before_files)

    def test_source_role_backward_compat_transport_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            ledger, path = init_ledger("role-test", memory_dir=mem)
            snap = ingest_source(ledger, "gdoc://1/root", "Draft para one.\n\nDraft para two.", role="root_draft")
            self.assertEqual(snap.role, "root_draft")
            with self.assertRaises(CutValidationError) as bad_role:
                ingest_source(ledger, "gdoc://1/bad", "text", role="unknown")
            self.assertEqual(bad_role.exception.code, "INVALID_PAYLOAD")

            transport_source(ledger, "gdoc://1/root", "Draft para one.\n\nDraft para two revised.")
            self.assertEqual(ledger.sources["gdoc://1/root"].role, "root_draft")
            self.assertEqual(build_brief(ledger)["sources"]["gdoc://1/root"]["role"], "root_draft")

            save_ledger(ledger, memory_dir=mem)
            raw = json.loads(path.read_text(encoding="utf-8"))
            del raw["sources"]["gdoc://1/root"]["role"]
            path.write_text(json.dumps(raw), encoding="utf-8")
            reloaded = load_ledger("role-test", memory_dir=mem)
            self.assertEqual(reloaded.sources["gdoc://1/root"].role, "reference")

            src = Path(tmp) / "draft.md"
            src.write_text("Author root paragraph.", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main([
                    "cuts", "ingest-source", "role-test", "--memory-dir", str(mem),
                    "--uri", "file://draft.md", "--role", "root_draft", "--file", str(src), "--json",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["role"], "root_draft")

    def test_research_notes_role_ingest_transport_persistence_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            ledger, _ = init_ledger("research-role-test", memory_dir=mem)
            uri = "https://cloud.google.com/spot-vms"
            snap = ingest_source(
                ledger,
                uri,
                "Spot VMs offer up to 91% discounts compared to standard on-demand VMs.",
                role="research_notes",
            )
            self.assertEqual(snap.role, "research_notes")

            transport_source(
                ledger,
                uri,
                "Spot VMs offer up to 91% discounts compared to standard on-demand VMs for batch jobs.",
            )
            self.assertEqual(ledger.sources[uri].role, "research_notes")
            self.assertEqual(build_brief(ledger)["sources"][uri]["role"], "research_notes")

            save_ledger(ledger, memory_dir=mem)
            reloaded = load_ledger("research-role-test", memory_dir=mem)
            self.assertEqual(reloaded.sources[uri].role, "research_notes")

            notes_file = Path(tmp) / "notes.md"
            notes_file.write_text(
                "Published benchmark summary for verified architecture notes.",
                encoding="utf-8",
            )
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main([
                    "cuts", "ingest-source", "research-role-test", "--memory-dir", str(mem),
                    "--uri", "https://deepmind.google/discover/blog/demo/",
                    "--role", "research_notes",
                    "--file", str(notes_file),
                    "--json",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["role"], "research_notes")

    def test_add_cuts_batch_auto_ingests_inline_sources_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            ledger, _ = init_ledger("batch-auto-ingest", memory_dir=mem)
            spot_uri = "https://cloud.google.com/spot-vms"
            spot_text = "Spot VMs provide up to 91% savings compared to standard on-demand VMs."
            paper_uri = "https://arxiv.org/abs/2609.21650"
            paper_text = "SynthDemo-RL achieves 97.8% average success rate on LIBERO-PRO Position."

            batch_items = [
                {
                    "kind": "evidence",
                    "authority": "author_directive",
                    "source_uri": spot_uri,
                    "source_text": spot_text,
                    "source_role": None,  # explicit null defaults cleanly to research_notes
                    "excerpt": "91% savings compared to standard on-demand VMs",
                    "payload": {
                        "claim": "Spot VMs offer up to 91% savings compared to on-demand VMs",
                        "metric": "91%",
                        "qualifier": "compared to standard on-demand VMs",
                        "required_terms": ["on-demand"],
                    },
                },
                {
                    "kind": "rule",
                    "authority": "author_directive",
                    "source_uri": spot_uri,
                    "source_text": spot_text,  # identical repeated source_text is idempotent
                    "excerpt": "Spot VMs provide up to 91% savings",
                    "payload": {"instruction": "Mention Spot VM discounting with on-demand qualifier."},
                },
                {
                    "kind": "evidence",
                    "authority": "author_directive",
                    "source_uri": paper_uri,
                    "source_text": paper_text,
                    "source_role": "reference",
                    "excerpt": "97.8% average success rate on LIBERO-PRO Position",
                    "payload": {
                        "claim": "SynthDemo-RL reaches 97.8% average success on LIBERO-PRO Position",
                        "metric": "97.8%",
                        "qualifier": "LIBERO-PRO Position average success",
                        "required_terms": ["LIBERO-PRO"],
                    },
                },
            ]
            leaves, _ = add_cuts_batch(ledger, batch_items)
            self.assertEqual(len(leaves), 3)
            self.assertEqual(ledger.sources[spot_uri].role, "research_notes")
            self.assertEqual(ledger.sources[paper_uri].role, "reference")

            # Conflicting source_text on existing URI must fail atomically without mutating ledger
            before_leaf_count = len(ledger.leaves)
            before_source_count = len(ledger.sources)
            with self.assertRaises(CutValidationError) as ctx:
                add_cuts_batch(
                    ledger,
                    [
                        {
                            "kind": "rule",
                            "authority": "author_directive",
                            "source_uri": "https://deepmind.google/new/",
                            "source_text": "Brand new source that must roll back.",
                            "excerpt": "Brand new source",
                            "payload": {"instruction": "Keep clean"},
                        },
                        {
                            "kind": "rule",
                            "authority": "author_directive",
                            "source_uri": spot_uri,
                            "source_text": "Different text that conflicts with existing revision 1.",
                            "excerpt": "Different text",
                            "payload": {"instruction": "Should fail"},
                        },
                    ],
                )
            self.assertEqual(ctx.exception.code, "BATCH_VALIDATION_FAILED")
            self.assertEqual(len(ledger.leaves), before_leaf_count)
            self.assertEqual(len(ledger.sources), before_source_count)
            self.assertNotIn("https://deepmind.google/new/", ledger.sources)

            # CLI add-batch surfaces auto_ingested_sources in JSON output
            save_ledger(ledger, memory_dir=mem)
            batch_file = Path(tmp) / "batch.json"
            batch_file.write_text(
                json.dumps(
                    [
                        {
                            "kind": "evidence",
                            "authority": "author_directive",
                            "source_uri": "https://deepmind.google/robotics/",
                            "source_text": "Google DeepMind partners with Boston Dynamics and Apptronik.",
                            "excerpt": "Boston Dynamics and Apptronik",
                            "payload": {"claim": "DeepMind partners with Boston Dynamics and Apptronik"},
                        }
                    ]
                ),
                encoding="utf-8",
            )
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(
                    ["cuts", "add-batch", "batch-auto-ingest", "--memory-dir", str(mem), "--file", str(batch_file), "--json"]
                )
            self.assertEqual(rc, 0)
            resp = json.loads(out.getvalue())
            self.assertEqual(resp["auto_ingested_sources"], ["https://deepmind.google/robotics/"])

    def test_voice_anchor_cut_auto_anchors_brief_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            ledger, _ = init_ledger("voice-anchor-test", memory_dir=mem)
            root_text = "How do you train a robot without breaking hardware?\n\nCounterintuitively, you don't. You lock it inside a fake one."
            ingest_source(ledger, "gdoc://1/root", root_text, role="root_draft")
            leaf, _ = add_cut(
                ledger,
                kind="voice_anchor",
                authority="author_directive",
                source_uri="gdoc://1/root",
                payload={
                    "text": "Counterintuitively, you don't. You lock it inside a fake one.",
                    "why": "Preserves the author's deadpan opening turn.",
                    "preserve_terms": ["lock it inside", "fake one"],
                },
            )
            self.assertEqual(leaf.kind, "voice_anchor")
            self.assertIsNotNone(leaf.source.char_span)
            self.assertTrue(leaf.source.paragraph_hashes)
            brief = build_brief(ledger)
            self.assertEqual(len(brief["binding"]["voice_anchors"]), 1)
            self.assertEqual(brief["binding"]["voice_anchors"][0]["payload"]["preserve_terms"], ["lock it inside", "fake one"])

            save_ledger(ledger, memory_dir=mem)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(
                    [
                        "cuts",
                        "add",
                        "voice-anchor-test",
                        "--memory-dir",
                        str(mem),
                        "--kind",
                        "voice_anchor",
                        "--authority",
                        "author_directive",
                        "--source-uri",
                        "gdoc://1/root",
                        "--text",
                        "How do you train a robot without breaking hardware?",
                        "--why",
                        "Direct question opener.",
                        "--preserve-term",
                        "breaking hardware",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            data = json.loads(out.getvalue())
            self.assertTrue(data["ok"])
            reloaded = load_ledger("voice-anchor-test", memory_dir=mem)
            added_cut = [lf for lf in reloaded.leaves if lf.id == data["id"]][0]
            self.assertEqual(added_cut.kind, "voice_anchor")
            self.assertEqual(added_cut.payload["preserve_terms"], ["breaking hardware"])

    def test_cuts_init_unique_auto_suffixes_existing_slug_via_api_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            l1, _ = init_ledger("smart-robots", memory_dir=mem)
            self.assertEqual(l1.article_id, "smart-robots")

            l2, p2 = init_ledger("smart-robots", memory_dir=mem, unique=True)
            self.assertTrue(l2.article_id.startswith("smart-robots-"))
            self.assertNotEqual(l2.article_id, "smart-robots")
            self.assertTrue(p2.exists())

            l3, p3 = init_ledger("smart-robots", memory_dir=mem, unique=True)
            self.assertTrue(l3.article_id.endswith("-2"))
            self.assertNotEqual(l3.article_id, l2.article_id)
            self.assertTrue(p3.exists())

            # CLI --unique creates a fresh suffixed ledger cleanly
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(["cuts", "init", "smart-robots", "--memory-dir", str(mem), "--unique", "--json"])
            self.assertEqual(rc, 0)
            resp = json.loads(out.getvalue())
            self.assertTrue(resp["ok"])
            self.assertTrue(resp["article_id"].endswith("-3"))

            # Combining --force and --unique fails cleanly with argparse exit code 2
            err_buf = io.StringIO()
            with redirect_stderr(err_buf), self.assertRaises(SystemExit) as sysexit:
                cli_main(
                    ["cuts", "init", "smart-robots", "--memory-dir", str(mem), "--force", "--unique", "--json"]
                )
            self.assertEqual(sysexit.exception.code, 2)

    def test_anchor_excerpt_normalizes_smart_quotes_and_nbsp_preserving_exact_spans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            ledger, _ = init_ledger("smart-quotes-test", memory_dir=mem)
            src_text = "It\u2019s \u201cfast\u201d\u00a0today.\n\nLater it\u2019s \u201cfaster\u201d across clusters."
            snap = ingest_source(ledger, "gdoc://doc/t.0", src_text, role="root_draft")

            # Straight apostrophe + straight quotes + regular space match curly quotes + NBSP
            leaf1, _ = add_cut(
                ledger,
                kind="evidence",
                authority="author_directive",
                source_uri="gdoc://doc/t.0",
                excerpt='it\'s "faster" across clusters.',
                payload={
                    "claim": "Faster execution across clusters.",
                    "metric": "faster",
                    "qualifier": "across clusters",
                },
            )
            self.assertEqual(leaf1.source.excerpt, "it\u2019s \u201cfaster\u201d across clusters.")
            self.assertIsNotNone(leaf1.source.char_span)
            s0, s1 = leaf1.source.char_span
            self.assertEqual(src_text[s0:s1], "it\u2019s \u201cfaster\u201d across clusters.")

            # Occurrence > 1 works accurately with normalized smart quotes
            leaf2, _ = add_cut(
                ledger,
                kind="rule",
                authority="author_directive",
                source_uri="gdoc://doc/t.0",
                excerpt='It\'s "fast" today.',
                occurrence=1,
                payload={"instruction": "Preserve opening claim.", "scope": "opening"},
            )
            self.assertEqual(leaf2.source.excerpt, "It\u2019s \u201cfast\u201d\u00a0today.")

            # Second occurrence of case-exact lowercase/mixed? Check explicit repeated curly phrase
            src_repeat = "First it\u2019s fast. Second it\u2019s fast."
            snap2 = ingest_source(ledger, "gdoc://doc/t.1", src_repeat, role="root_draft")
            leaf3, _ = add_cut(
                ledger,
                kind="rule",
                authority="author_directive",
                source_uri="gdoc://doc/t.1",
                excerpt="it's fast",
                occurrence=2,
                payload={"instruction": "Match second occurrence.", "scope": "body"},
            )
            r0, r1 = leaf3.source.char_span
            self.assertEqual(src_repeat[r0:r1], "it\u2019s fast")
            self.assertGreater(r0, 15)

    def test_cuts_add_batch_schema_flag_and_help_epilog(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli_main(["cuts", "add-batch", "--schema"])
        self.assertEqual(rc, 0)
        schema_doc = json.loads(out.getvalue())
        self.assertTrue(schema_doc["ok"])
        self.assertIsInstance(schema_doc["examples"], list)
        kinds = {item["kind"] for item in schema_doc["examples"]}
        self.assertTrue({"evidence", "quote", "rule", "prohibition", "voice_anchor", "delta"}.issubset(kinds))
        ev_item = [item for item in schema_doc["examples"] if item["kind"] == "evidence"][0]
        self.assertIn("payload", ev_item)
        self.assertIn("claim", ev_item["payload"])
        self.assertIn("excerpt", ev_item)

        help_buf = io.StringIO()
        with redirect_stdout(help_buf), self.assertRaises(SystemExit) as sysexit:
            cli_main(["cuts", "add-batch", "--help"])
        self.assertEqual(sysexit.exception.code, 0)
        help_text = help_buf.getvalue()
        self.assertIn('"payload"', help_text)
        self.assertIn('"excerpt"', help_text)

    def test_cuts_inspect_json_flag_matches_ledger_and_writes_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            ledger, path = init_ledger("inspect-json-test", memory_dir=mem)
            ingest_source(ledger, "gdoc://doc/t.0", "Latency dropped 42% on TPU v5p.", role="root_draft")
            add_cut(
                ledger,
                kind="evidence",
                authority="author_directive",
                source_uri="gdoc://doc/t.0",
                excerpt="Latency dropped 42% on TPU v5p.",
                payload={"claim": "Latency dropped 42%.", "metric": "42%", "qualifier": "on TPU v5p"},
            )
            save_ledger(ledger, memory_dir=mem)
            before_bytes = path.read_bytes()

            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(["cuts", "inspect", "inspect-json-test", "--memory-dir", str(mem), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["article_id"], "inspect-json-test")
            self.assertEqual(payload["status_counts"]["binding"], 1)
            self.assertEqual(len(payload["sources"]), 1)
            self.assertEqual(len(payload["leaves"]), 1)
            self.assertEqual(path.read_bytes(), before_bytes)

    def test_evidence_cut_coerces_blank_metric_string_to_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            ledger, _ = init_ledger("blank-metric-test", memory_dir=mem)
            ingest_source(
                ledger,
                "https://cloud.google.com/terms/service-terms",
                "We do not use customer data to train foundation models without prior permission.",
                role="research_notes",
            )
            leaf, _ = add_cut(
                ledger,
                kind="evidence",
                authority="author_directive",
                source_uri="https://cloud.google.com/terms/service-terms",
                excerpt="without prior permission",
                payload={"claim": "Customer data is not used for training without prior permission.", "metric": "", "qualifier": ""},
            )
            self.assertIsNone(leaf.payload["metric"])

            leaves, _ = add_cuts_batch(
                ledger,
                [
                    {
                        "kind": "evidence",
                        "authority": "author_directive",
                        "source_uri": "https://cloud.google.com/terms/service-terms",
                        "excerpt": "without prior permission",
                        "payload": {"claim": "Policy requires permission.", "metric": "   "},
                    }
                ],
            )
            self.assertIsNone(leaves[0].payload["metric"])

    def test_add_batch_warns_on_digitless_evidence_metric(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            ledger, _ = init_ledger("digitless-warn", memory_dir=mem)
            ingest_source(
                ledger,
                "doc://brief",
                "Simulation scales across thousands of parallel virtual environments.",
                role="root_draft",
            )
            save_ledger(ledger, memory_dir=mem)
            batch_file = mem / "batch.json"
            batch_file.write_text(
                json.dumps([
                    {
                        "kind": "evidence",
                        "authority": "author_directive",
                        "source_uri": "doc://brief",
                        "excerpt": "thousands of parallel virtual environments",
                        "payload": {
                            "claim": "Simulation scales across thousands of parallel virtual environments.",
                            "metric": "thousands",
                            "qualifier": "parallel virtual environments",
                        },
                    }
                ]),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    ["cuts", "add-batch", "digitless-warn", "--file", str(batch_file), "--memory-dir", str(mem), "--json"]
                )
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertTrue(out["ok"])
            self.assertIn("warnings", out)
            self.assertIn("thousands", out["warnings"][0])

            # cuts brief --compact strips internal hashes/spans and shrinks output significantly
            buf_full, buf_compact = io.StringIO(), io.StringIO()
            with redirect_stdout(buf_full):
                self.assertEqual(cli_main(["cuts", "brief", "digitless-warn", "--memory-dir", str(mem)]), 0)
            with redirect_stdout(buf_compact):
                self.assertEqual(
                    cli_main(["cuts", "brief", "digitless-warn", "--compact", "--memory-dir", str(mem)]), 0
                )
            compact_obj = json.loads(buf_compact.getvalue())
            self.assertTrue(compact_obj["ok"])
            self.assertEqual(compact_obj["binding_counts"]["evidence"], 1)
            self.assertNotIn("paragraph_hashes", buf_compact.getvalue())
            self.assertLess(len(buf_compact.getvalue()), len(buf_full.getvalue()))


if __name__ == "__main__":
    unittest.main()
