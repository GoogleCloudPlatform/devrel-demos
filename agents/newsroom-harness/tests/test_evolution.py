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
"""Unit and CLI integration tests for Glowworm V2 Sub-Project 4 (Rule Evolution & Promoter)."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from glowworm.analyzer import analyze_markdown
from glowworm.cli import main as cli_main
from glowworm.critic import CRITIC_GATES, CriticHistory, CriticRound, save_critic_history
from glowworm.cuts import BaseVoiceConfig, CutLedger, add_cut, add_guard, ingest_source, init_ledger, save_ledger
from glowworm.evolution import (
    ArchiveArticle,
    EvolutionError,
    RuleHypothesis,
    default_archive_articles,
    evaluate_hypothesis,
    load_archive_dir,
    measure_edit_survival,
    mine_rule_candidates,
    promote_hypothesis,
    rollback_office_rule,
)
from glowworm.office_rules import (
    OfficeRule,
    OfficeRulesError,
    OfficeRulesRegistry,
    load_office_rules,
    save_office_rules,
)


class TestOfficeRulesRegistry(unittest.TestCase):
    def test_roundtrip_validation_and_strict_profile_override_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "office_rules.json"
            rule = OfficeRule(
                id="office-ban-buzzword",
                kind="banned_term",
                voice_scope="executive",
                value="synergistic",
                severity="error",
                rationale="Keep enterprise prose concrete.",
                status="active",
                provenance={"evidence_articles": ["a1", "a2"]},
            )
            reg = OfficeRulesRegistry.empty().with_candidate_rule(rule)
            save_office_rules(reg, path=reg_path)
            loaded = load_office_rules(path=reg_path)
            self.assertEqual(len(loaded.rules), 1)
            self.assertEqual(loaded.rules[0].id, "office-ban-buzzword")

            # Missing explicit path raises OFFICE_RULES_NOT_FOUND
            with self.assertRaises(OfficeRulesError) as ctx_miss:
                load_office_rules(path=Path(tmp) / "does_not_exist.json")
            self.assertEqual(ctx_miss.exception.code, "OFFICE_RULES_NOT_FOUND")

            # Strict bool/int rejection on profile_override
            with self.assertRaises(OfficeRulesError) as ctx_bool:
                OfficeRule.from_dict(
                    {
                        "id": "bad-override",
                        "kind": "profile_override",
                        "voice_scope": "executive",
                        "value": {"field": "max_para_words", "value": True},
                        "severity": "error",
                        "rationale": "Bad bool for int field",
                        "status": "active",
                    }
                )
            self.assertEqual(ctx_bool.exception.code, "CORRUPT_OFFICE_RULES")

            with self.assertRaises(OfficeRulesError) as ctx_int:
                OfficeRule.from_dict(
                    {
                        "id": "bad-bool-field",
                        "kind": "profile_override",
                        "voice_scope": "executive",
                        "value": {"field": "allow_markdown_tables", "value": 1},
                        "severity": "error",
                        "rationale": "Bad int for bool field",
                        "status": "active",
                    }
                )
            self.assertEqual(ctx_int.exception.code, "CORRUPT_OFFICE_RULES")

    def test_voice_scoping_rollback_and_ledger_delta_precedence(self) -> None:
        ban_exec = OfficeRule(
            id="office-ban-hypergrowth",
            kind="banned_term",
            voice_scope="executive",
            value="hypergrowth",
            severity="error",
            rationale="Avoid marketing hype in executive voice.",
            status="active",
        )
        rolled_back = OfficeRule(
            id="office-old-rule",
            kind="banned_term",
            voice_scope="all",
            value="workflow",
            severity="error",
            rationale="Rolled back rule should never fire.",
            status="rolled_back",
        )
        req_all = OfficeRule(
            id="office-req-cloud",
            kind="required_term",
            voice_scope="all",
            value="Google Cloud",
            severity="warning",
            rationale="Brand anchor.",
            status="active",
        )
        no_tables_all = OfficeRule(
            id="office-no-tables",
            kind="profile_override",
            voice_scope="all",
            value={"field": "allow_markdown_tables", "value": False},
            severity="error",
            rationale="Prefer bullets over tables.",
            status="active",
        )
        reg = OfficeRulesRegistry(
            schema_version="1.0",
            updated_at="2026-12-01T00:00:00Z",
            rules=[ban_exec, rolled_back, req_all, no_tables_all],
        )

        draft = "# Launch\n\nOur workflow avoids hype except hypergrowth.\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n"
        # Executive mode triggers banned_term ("hypergrowth"), required_term ("Google Cloud"), and no tables,
        # but NOT rolled_back ("workflow")
        res_exec = analyze_markdown(draft, voice="executive", office_rules=reg)
        codes_exec = {i.code for i in res_exec.issues}
        self.assertIn("OFFICE_BANNED_TERM", codes_exec)
        self.assertIn("OFFICE_REQUIRED_TERM_MISSING", codes_exec)
        self.assertIn("MARKDOWN_TABLE_NOT_ALLOWED", codes_exec)
        banned_excerpts = [i.excerpt for i in res_exec.issues if i.code == "OFFICE_BANNED_TERM"]
        self.assertEqual(banned_excerpts, ["hypergrowth"])

        # Technical mode does NOT fire executive-scoped "hypergrowth" rule!
        res_tech = analyze_markdown(draft, voice="technical", office_rules=reg)
        self.assertNotIn("OFFICE_BANNED_TERM", {i.code for i in res_tech.issues})
        # But "all"-scoped allow_markdown_tables=False DOES apply in technical mode
        self.assertIn("MARKDOWN_TABLE_NOT_ALLOWED", {i.code for i in res_tech.issues})

        # Article-specific ledger delta (allow_markdown_tables=True) retains precedence over office profile_override
        ledger = CutLedger.new("prec-demo")
        add_cut(
            ledger,
            kind="delta",
            authority="author_directive",
            payload={"field": "allow_markdown_tables", "value": True},
        )
        res_ledger = analyze_markdown(draft, voice="executive", ledger=ledger, office_rules=reg)
        self.assertNotIn("MARKDOWN_TABLE_NOT_ALLOWED", {i.code for i in res_ledger.issues})


class TestSurvivalAndMining(unittest.TestCase):
    def test_measure_edit_survival_distinguishes_survived_and_reverted_cuts(self) -> None:
        ledger = CutLedger.new("surv-1")
        add_cut(
            ledger,
            kind="delta",
            authority="publisher_policy",
            payload={"field": "banned_terms", "value": ["hypergrowth", "synergy"]},
        )
        add_cut(
            ledger,
            kind="delta",
            authority="author_directive",
            payload={"field": "required_terms", "value": ["Google Cloud", "Cloud Run"]},
        )
        add_cut(
            ledger,
            kind="rule",
            authority="author_directive",
            payload={"instruction": "Avoid turnkey", "must_avoid": ["turnkey"], "must_include": ["audit logs"]},
        )
        add_cut(
            ledger,
            kind="delta",
            authority="author_directive",
            payload={"field": "allow_markdown_tables", "value": False},
        )

        before = (
            "# Launch on Google Cloud\n\n"
            "Our Cloud Run workflow captures audit logs across teams.\n"
        )
        # Human edit re-introduces "hypergrowth" (reverted) and drops "Cloud Run" (reverted),
        # while keeping "synergy" out, keeping "Google Cloud" and "audit logs", avoiding "turnkey", and avoiding tables!
        after = (
            "# Launch on Google Cloud\n\n"
            "Our enterprise workflow captures audit logs and drives hypergrowth across teams.\n"
        )
        report = measure_edit_survival(before, after, ledger=ledger)
        self.assertEqual(len(report.survived_cuts), 5)
        self.assertEqual(len(report.reverted_cuts), 2)
        self.assertAlmostEqual(report.overall_survival_rate or 0.0, 5 / 7, places=3)
        reverted_targets = {item.target for item in report.reverted_cuts}
        self.assertEqual(reverted_targets, {"hypergrowth", "Cloud Run"})
        self.assertGreater(report.lines_added, 0)
        self.assertGreater(report.lines_removed, 0)

    def test_mine_rule_candidates_filters_non_binding_advisory_and_corrupt_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            # Two executive articles sharing a binding banned_term ("hypergrowth") and profile_override
            for aid in ("art-1", "art-2"):
                led, _ = init_ledger(aid, base_voice=BaseVoiceConfig(voice="executive"), memory_dir=mem)
                add_cut(
                    led,
                    kind="delta",
                    authority="publisher_policy",
                    payload={"field": "banned_terms", "value": ["hypergrowth"]},
                )
                add_cut(
                    led,
                    kind="delta",
                    authority="author_directive",
                    payload={"field": "soft_max_words", "value": 900},
                )
                # Advisory suggestion should NOT be mined as a binding rule candidate
                add_cut(
                    led,
                    kind="rule",
                    authority="reviewer_suggestion",
                    payload={"instruction": "Avoid maybe-ban", "must_avoid": ["maybe-ban"]},
                )
                # Superseded cut should NOT be mined
                old_cut, _ = add_cut(
                    led,
                    kind="rule",
                    authority="author_directive",
                    payload={"instruction": "Old ban", "must_avoid": ["obsolete-term"]},
                )
                new_cut, _ = add_cut(
                    led,
                    kind="rule",
                    authority="author_directive",
                    payload={"instruction": "Replacement", "must_avoid": ["different-term-" + aid]},
                )
                add_guard(
                    led,
                    kind="supersedes",
                    target_id=old_cut.id,
                    defeater_id=new_cut.id,
                    authority="author_directive",
                    reason="Replaced",
                )
                save_ledger(led, memory_dir=mem)

                # Add recurring critic blocking findings across both articles
                hist = CriticHistory.new(aid)
                hist.rounds.append(
                    CriticRound(
                        iteration=1,
                        recorded_at="2026-12-01T00:00:00Z",
                        draft_sha256="a" * 64,
                        builder_model="gemini-2.5-pro",
                        critic_model="claude-opus-4",
                        cross_family=True,
                        lint_passed=True,
                        trust_score={"score": 95, "grade": "A", "passed": True},
                        writing_score={"score": 82, "grade": "B-", "passed": False},
                        publish_ready=False,
                        escalate_to_human=False,
                        blocking_findings=[
                            {
                                "gate": CRITIC_GATES[0],
                                "severity": "error",
                                "issue": "Opening paragraph lacks concrete scale number.",
                                "fix": "Lead with verified adoption or latency scale.",
                            }
                        ],
                    )
                )
                save_critic_history(hist, memory_dir=mem)

            # Corrupt ledger file must be skipped into warnings cleanly (no crash)
            (mem / "broken.cuts.json").write_text("{corrupt json", encoding="utf-8")

            mining = mine_rule_candidates(memory_dir=mem, min_articles=2)
            self.assertEqual(mining.scanned_ledgers, 2)
            self.assertEqual(len(mining.warnings), 1)

            cand_keys = {(h.kind, json.dumps(h.value, sort_keys=True)) for h in mining.hypotheses}
            self.assertIn(("banned_term", '"hypergrowth"'), cand_keys)
            self.assertIn(("profile_override", '{"field": "soft_max_words", "value": 900}'), cand_keys)
            # Advisory and superseded terms must be excluded
            self.assertNotIn(("banned_term", '"maybe-ban"'), cand_keys)
            self.assertNotIn(("banned_term", '"obsolete-term"'), cand_keys)

            hyper_h = next(h for h in mining.hypotheses if h.kind == "banned_term" and h.value == "hypergrowth")
            self.assertEqual(hyper_h.voice_scope, "executive")
            self.assertEqual(sorted(hyper_h.evidence_articles), ["art-1", "art-2"])
            self.assertEqual(len(mining.critic_signals), 1)
            self.assertEqual(mining.critic_signals[0].article_count, 2)


class TestFGSEAndGUARDPromotion(unittest.TestCase):
    def test_fgse_probes_guard_scope_rescue_and_low_survival_rejection(self) -> None:
        # 0. Built-in default archive articles must all pass baseline lint cleanly (>= B+)
        archives = default_archive_articles()
        self.assertGreaterEqual(len(archives), 2)
        self.assertEqual({a.voice for a in archives}, {"executive", "technical"})
        for art in archives:
            base_res = analyze_markdown(art.text, voice=art.voice, use_default_office_rules=False)
            self.assertTrue(base_res.passed, msg=f"Default archive {art.article_id} failed baseline: {base_res.issues}")

        # 1. Clean executive banned_term passes all 3 FGSE/GUARD gates -> PROMOTE_READY
        good_h = RuleHypothesis(
            id="office-ban-hypergrowth",
            kind="banned_term",
            voice_scope="executive",
            value="hypergrowth",
            severity="error",
            rationale="Avoid marketing hype in flagship posts.",
            evidence_articles=["art-1", "art-2"],
            survival_rate=0.9,
        )
        ev_good = evaluate_hypothesis(good_h)
        self.assertTrue(ev_good.target_transfer.passed)
        self.assertTrue(ev_good.falsification.passed)
        self.assertEqual(ev_good.archived_regression.regression_count, 0)
        self.assertEqual(ev_good.archived_regression.total_regret, 0)
        self.assertEqual(ev_good.verdict, "PROMOTE_READY")

        # 2. Unsafe short term (< 3 chars) fails FGSE falsification -> REJECT
        short_h = RuleHypothesis(
            id="office-ban-ai",
            kind="banned_term",
            voice_scope="executive",
            value="ai",
            severity="error",
            rationale="Too short/overbroad",
        )
        ev_short = evaluate_hypothesis(short_h)
        self.assertFalse(ev_short.falsification.passed)
        self.assertEqual(ev_short.verdict, "REJECT")

        # 3. GUARD scope rescue: "all"-scoped rule disallowing tables regresses technical archive
        # while executive archive has 0 regressions -> NARROW_SCOPE recommending "executive"
        tables_all = RuleHypothesis(
            id="office-ban-tables",
            kind="profile_override",
            voice_scope="all",
            value={"field": "allow_markdown_tables", "value": False},
            severity="error",
            rationale="Prefer bold bullets over tables.",
        )
        ev_scope = evaluate_hypothesis(tables_all)
        self.assertGreater(ev_scope.archived_regression.regression_count, 0)
        self.assertEqual(ev_scope.verdict, "NARROW_SCOPE")
        self.assertEqual(ev_scope.recommended_scope, "executive")

        # 4. Low human-edit survival rate (< 0.75) -> REJECT
        low_surv = RuleHypothesis(
            id="office-ban-hypergrowth-low",
            kind="banned_term",
            voice_scope="executive",
            value="hypergrowth",
            severity="error",
            rationale="Often reverted by human editors.",
            survival_rate=0.40,
        )
        ev_low = evaluate_hypothesis(low_surv)
        self.assertEqual(ev_low.verdict, "REJECT")
        self.assertIn("LOW_SURVIVAL_RATE", ev_low.reasons)

    def test_approval_gated_promotion_enforcement_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "office_rules.json"
            save_office_rules(OfficeRulesRegistry.empty(), path=reg_path)

            good_h = RuleHypothesis(
                id="office-ban-synergize",
                kind="banned_term",
                voice_scope="executive",
                value="synergize",
                severity="error",
                rationale="Replace corporate jargon with concrete action.",
                evidence_articles=["a1", "a2"],
                survival_rate=1.0,
            )

            # Without approved=True -> APPROVAL_REQUIRED, registry untouched
            with self.assertRaises(EvolutionError) as ctx_app:
                promote_hypothesis(good_h, approved=False, registry_path=reg_path)
            self.assertEqual(ctx_app.exception.code, "APPROVAL_REQUIRED")
            self.assertEqual(load_office_rules(path=reg_path).rules, [])

            # Unsafe hypothesis even with approved=True -> PROMOTION_BLOCKED
            bad_h = RuleHypothesis(
                id="office-ban-go",
                kind="banned_term",
                voice_scope="all",
                value="go",
                severity="error",
                rationale="Overbroad short token",
            )
            with self.assertRaises(EvolutionError) as ctx_blk:
                promote_hypothesis(bad_h, approved=True, registry_path=reg_path)
            self.assertEqual(ctx_blk.exception.code, "PROMOTION_BLOCKED")
            self.assertEqual(load_office_rules(path=reg_path).rules, [])

            # Approved + PROMOTE_READY -> persisted, immediately enforced, and cleanly reversible via rollback
            promo = promote_hypothesis(good_h, approved=True, registry_path=reg_path)
            self.assertEqual(promo.rule.id, "office-ban-synergize")
            self.assertEqual(promo.rule.status, "active")

            # Duplicate active ID rejected
            with self.assertRaises(EvolutionError) as ctx_dup:
                promote_hypothesis(good_h, approved=True, registry_path=reg_path)
            self.assertEqual(ctx_dup.exception.code, "DUPLICATE_RULE_ID")

            sample = "# Cloud Architecture\n\nTeams synergize workflows across regions.\n"
            reg_after = load_office_rules(path=reg_path)
            res_active = analyze_markdown(sample, voice="executive", office_rules=reg_after)
            self.assertIn("OFFICE_BANNED_TERM", {i.code for i in res_active.issues})

            rolled = rollback_office_rule("office-ban-synergize", registry_path=reg_path, reason="Superseded by style guide")
            self.assertEqual(rolled.status, "rolled_back")
            self.assertEqual(rolled.provenance.get("rollback_reason"), "Superseded by style guide")

            reg_rolled = load_office_rules(path=reg_path)
            res_rolled = analyze_markdown(sample, voice="executive", office_rules=reg_rolled)
            self.assertNotIn("OFFICE_BANNED_TERM", {i.code for i in res_rolled.issues})


class TestEvolutionCLI(unittest.TestCase):
    def test_evolve_cli_mine_survival_probe_promote_lint_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "mem"
            reg_path = Path(tmp) / "office_rules.json"
            save_office_rules(OfficeRulesRegistry.empty(), path=reg_path)

            for aid in ("e1", "e2"):
                led, _ = init_ledger(aid, base_voice=BaseVoiceConfig(voice="executive"), memory_dir=mem)
                add_cut(
                    led,
                    kind="delta",
                    authority="publisher_policy",
                    payload={"field": "banned_terms", "value": ["hypergrowth"]},
                )
                save_ledger(led, memory_dir=mem)

            # 1. glowworm evolve mine
            buf_mine = io.StringIO()
            with redirect_stdout(buf_mine):
                rc_mine = cli_main(["evolve", "mine", "--memory-dir", str(mem), "--json"])
            self.assertEqual(rc_mine, 0)
            mined = json.loads(buf_mine.getvalue())
            self.assertEqual(len(mined["hypotheses"]), 1)
            hyp_file = Path(tmp) / "hyp.json"
            hyp_file.write_text(json.dumps(mined["hypotheses"][0]), encoding="utf-8")

            # 2. glowworm evolve survival
            before_md = Path(tmp) / "before.md"
            after_md = Path(tmp) / "after.md"
            before_md.write_text("# Draft\n\nOur platform grows steadily.\n", encoding="utf-8")
            after_md.write_text("# Draft\n\nOur platform scales reliably.\n", encoding="utf-8")
            buf_surv = io.StringIO()
            with redirect_stdout(buf_surv):
                rc_surv = cli_main(
                    [
                        "evolve",
                        "survival",
                        "--before",
                        str(before_md),
                        "--after",
                        str(after_md),
                        "--cuts",
                        "e1",
                        "--memory-dir",
                        str(mem),
                        "--json",
                    ]
                )
            self.assertEqual(rc_surv, 0)
            self.assertEqual(json.loads(buf_surv.getvalue())["overall_survival_rate"], 1.0)

            # 3. glowworm evolve probe (PROMOTE_READY -> exit 0; NARROW_SCOPE -> exit 1)
            buf_probe = io.StringIO()
            with redirect_stdout(buf_probe):
                rc_probe = cli_main(
                    ["evolve", "probe", "--hypothesis", str(hyp_file), "--office-rules", str(reg_path), "--json"]
                )
            self.assertEqual(rc_probe, 0)
            self.assertEqual(json.loads(buf_probe.getvalue())["verdict"], "PROMOTE_READY")

            narrow_hyp = Path(tmp) / "narrow.json"
            narrow_hyp.write_text(
                json.dumps(
                    {
                        "id": "office-no-tables-all",
                        "kind": "profile_override",
                        "voice_scope": "all",
                        "value": {"field": "allow_markdown_tables", "value": False},
                        "severity": "error",
                        "rationale": "Disallow tables",
                    }
                ),
                encoding="utf-8",
            )
            buf_narrow = io.StringIO()
            with redirect_stdout(buf_narrow):
                rc_narrow = cli_main(
                    ["evolve", "probe", "--hypothesis", str(narrow_hyp), "--office-rules", str(reg_path), "--json"]
                )
            self.assertEqual(rc_narrow, 1)
            self.assertEqual(json.loads(buf_narrow.getvalue())["verdict"], "NARROW_SCOPE")

            # 4. glowworm evolve promote: blocked without --approve (exit 1), succeeds with --approve (exit 0)
            buf_noapp = io.StringIO()
            with redirect_stdout(buf_noapp), redirect_stderr(io.StringIO()):
                rc_noapp = cli_main(
                    ["evolve", "promote", "--hypothesis", str(hyp_file), "--office-rules", str(reg_path), "--json"]
                )
            self.assertEqual(rc_noapp, 1)
            self.assertEqual(json.loads(buf_noapp.getvalue())["error_code"], "APPROVAL_REQUIRED")

            buf_prom = io.StringIO()
            with redirect_stdout(buf_prom):
                rc_prom = cli_main(
                    [
                        "evolve",
                        "promote",
                        "--hypothesis",
                        str(hyp_file),
                        "--office-rules",
                        str(reg_path),
                        "--approve",
                        "--json",
                    ]
                )
            self.assertEqual(rc_prom, 0)
            promoted_id = json.loads(buf_prom.getvalue())["rule"]["id"]

            # 5. glowworm lint --office-rules flags promoted rule; --no-office-rules bypasses it
            draft = Path(tmp) / "draft.md"
            draft.write_text("# Title\n\nOur teams saw hypergrowth across regions.\n", encoding="utf-8")
            buf_lint_on = io.StringIO()
            with redirect_stdout(buf_lint_on):
                rc_on = cli_main(["lint", str(draft), "--office-rules", str(reg_path), "--json"])
            self.assertEqual(rc_on, 1)
            self.assertIn("OFFICE_BANNED_TERM", {i["code"] for i in json.loads(buf_lint_on.getvalue())["issues"]})

            buf_lint_off = io.StringIO()
            with redirect_stdout(buf_lint_off):
                rc_off = cli_main(["lint", str(draft), "--no-office-rules", "--json"])
            self.assertEqual(rc_off, 0)
            self.assertNotIn("OFFICE_BANNED_TERM", {i["code"] for i in json.loads(buf_lint_off.getvalue())["issues"]})

            # 6. glowworm evolve list & rollback
            buf_list = io.StringIO()
            with redirect_stdout(buf_list):
                rc_list = cli_main(["evolve", "list", "--office-rules", str(reg_path), "--json"])
            self.assertEqual(rc_list, 0)
            self.assertEqual(len(json.loads(buf_list.getvalue())["rules"]), 1)

            buf_rb = io.StringIO()
            with redirect_stdout(buf_rb):
                rc_rb = cli_main(
                    [
                        "evolve",
                        "rollback",
                        promoted_id,
                        "--office-rules",
                        str(reg_path),
                        "--reason",
                        "Editorial reset",
                        "--json",
                    ]
                )
            self.assertEqual(rc_rb, 0)
            self.assertEqual(json.loads(buf_rb.getvalue())["rule"]["status"], "rolled_back")

            # After rollback, lint --office-rules no longer flags "hypergrowth"
            buf_after_rb = io.StringIO()
            with redirect_stdout(buf_after_rb):
                rc_after_rb = cli_main(["lint", str(draft), "--office-rules", str(reg_path), "--json"])
            self.assertEqual(rc_after_rb, 0)

    def test_review_regression_tightening_probes_survival_and_nan_guards(self) -> None:
        # 1. Tightening profile_override hypotheses must trigger target_transfer without overshooting baseline
        for hid, fld, val in (
            ("office-soft-900", "soft_max_words", 900),
            ("office-sent-20", "max_avg_sentence_words", 20.0),
            ("office-para-105", "max_para_words", 105),
        ):
            hyp = RuleHypothesis(
                id=hid,
                kind="profile_override",
                voice_scope="executive",
                value={"field": fld, "value": val},
                severity="warning" if fld == "soft_max_words" else "error",
                rationale=f"Tighten {fld} to {val}",
            )
            ev = evaluate_hypothesis(hyp)
            self.assertTrue(ev.target_transfer.passed, msg=f"{hid} failed target_transfer: {ev.target_transfer}")

        # 2. _check_profile_override_survival must not be contaminated by unrelated errors and must format '>' on revert
        ledger = CutLedger.new("surv-edge")
        add_cut(
            ledger,
            kind="delta",
            authority="author_directive",
            payload={"field": "allow_first_person_singular", "value": False},
        )
        add_cut(
            ledger,
            kind="delta",
            authority="author_directive",
            payload={"field": "max_para_words", "value": 10},
        )
        # Draft has NO first-person singular (should survive), has a 15-word paragraph (> 10 -> reverted),
        # AND has unrelated errors (exclamation mark / missing bullets)
        before = "# Draft\n\nShort clean line.\n"
        after = "# Draft\n\nThis single paragraph deliberately contains fifteen separate words so it exceeds the ten word cap!\n"
        surv = measure_edit_survival(before, after, ledger=ledger)
        survived_targets = {c.target for c in surv.survived_cuts}
        reverted_by_target = {c.target: c for c in surv.reverted_cuts}
        self.assertIn("allow_first_person_singular=False", survived_targets)
        self.assertIn("max_para_words=10", reverted_by_target)
        self.assertIn("> 10", reverted_by_target["max_para_words=10"].detail)
        self.assertNotIn("<= 10", reverted_by_target["max_para_words=10"].detail)

        # 3. NaN and Infinity floats must be rejected by validate_office_rule_value
        for bad_float in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(OfficeRulesError) as ctx_nan:
                OfficeRule(
                    id="office-bad-float",
                    kind="profile_override",
                    voice_scope="executive",
                    value={"field": "max_avg_sentence_words", "value": bad_float},
                )
            self.assertEqual(ctx_nan.exception.code, "CORRUPT_OFFICE_RULES")

        # 4. Re-promoting a rolled-back rule preserves prior_rollbacks provenance,
        #    and --office-rules + --no-office-rules are mutually exclusive
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "office_rules.json"
            save_office_rules(OfficeRulesRegistry.empty(), path=reg_path)
            hyp = RuleHypothesis(
                id="office-ban-repromote",
                kind="banned_term",
                voice_scope="executive",
                value="hypergrowth",
                severity="error",
                rationale="Ban hype",
            )
            promote_hypothesis(hyp, approved=True, registry_path=reg_path)
            rollback_office_rule("office-ban-repromote", registry_path=reg_path, reason="Temp pause")
            re_promo = promote_hypothesis(hyp, approved=True, registry_path=reg_path)
            prior = re_promo.rule.provenance.get("prior_rollbacks", [])
            self.assertEqual(len(prior), 1)
            self.assertEqual(prior[0].get("rollback_reason"), "Temp pause")

            draft_p = Path(tmp) / "d.md"
            draft_p.write_text("# Hi\n\nText.\n", encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx_mut:
                    cli_main(["lint", str(draft_p), "--office-rules", str(reg_path), "--no-office-rules"])
            self.assertEqual(ctx_mut.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
