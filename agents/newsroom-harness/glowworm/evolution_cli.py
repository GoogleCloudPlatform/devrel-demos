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
"""CLI subcommands for Glowworm V2 Rule Evolution & Promoter (`glowworm evolve ...`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, List, Optional

from .cuts import CutLedger, CutValidationError, load_ledger
from .evolution import (
    DEFAULT_MAX_ALLOWED_REGRET,
    DEFAULT_MIN_SURVIVAL_RATE,
    EvolutionError,
    HypothesisEvaluation,
    MiningReport,
    RuleHypothesis,
    SurvivalReport,
    evaluate_hypothesis,
    load_archive_dir,
    measure_edit_survival,
    mine_rule_candidates,
    promote_hypothesis,
    rollback_office_rule,
)
from .office_rules import OfficeRulesError, OfficeRulesRegistry, load_office_rules


def _emit_error(as_json: bool, error_code: str, message: str, exit_code: int = 2) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error_code": error_code, "message": message}, indent=2))
    else:
        print(f"Error [{error_code}]: {message}", file=sys.stderr)
    return exit_code


def _load_hypothesis_input(source: str) -> RuleHypothesis:
    try:
        if source == "-":
            raw = sys.stdin.read()
        else:
            p = Path(source)
            if not p.exists():
                raise EvolutionError("FILE_NOT_FOUND", f"Hypothesis file not found: {p}")
            raw = p.read_text(encoding="utf-8")
    except EvolutionError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise EvolutionError("FILE_READ_ERROR", f"Failed to read hypothesis '{source}': {exc}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise EvolutionError("INVALID_JSON", f"Invalid JSON in hypothesis '{source}': {exc}") from exc
    return RuleHypothesis.from_dict(data)


def _load_target_texts(paths: List[Path]) -> Optional[List[str]]:
    if not paths:
        return None
    texts: List[str] = []
    for p in paths:
        if not p.exists():
            raise EvolutionError("TARGET_FILE_NOT_FOUND", f"Target file not found: {p}")
        try:
            texts.append(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise EvolutionError("TARGET_FILE_READ_ERROR", f"Failed to read target file '{p}': {exc}") from exc
    return texts


def _format_human_mining(report: MiningReport) -> str:
    lines = [
        f"Glowworm Rule Mining — {report.memory_dir}",
        (
            f"  Scanned: {report.scanned_ledgers} ledger(s), {report.scanned_critic_histories} critic history file(s) "
            f"(min_articles={report.min_articles})"
        ),
    ]
    if report.hypotheses:
        lines.append(f"  Rule Hypotheses ({len(report.hypotheses)}):")
        for h in report.hypotheses:
            lines.append(
                f"    - {h.id} [{h.kind}, scope={h.voice_scope}, sev={h.severity}] "
                f"value={h.value!r} (articles={len(h.evidence_articles)}: {', '.join(h.evidence_articles)})"
            )
    else:
        lines.append("  No recurring binding rule hypotheses found.")
    if report.critic_signals:
        lines.append(f"  Recurring Critic Signals ({len(report.critic_signals)}):")
        for s in report.critic_signals:
            lines.append(f"    - [{s.gate}] ({s.article_count} articles): {s.issue}")
    if report.warnings:
        lines.append(f"  Warnings ({len(report.warnings)}):")
        for w in report.warnings:
            lines.append(f"    - {w}")
    return "\n".join(lines)


def _format_human_survival(report: SurvivalReport) -> str:
    rate_str = f"{report.overall_survival_rate:.1%}" if report.overall_survival_rate is not None else "n/a"
    lines = [
        f"Glowworm Edit Survival — lines +{report.lines_added}/-{report.lines_removed}",
        (
            f"  Trust Score: {report.before_trust_score['score']}/100 ({report.before_trust_score['grade']}) -> "
            f"{report.after_trust_score['score']}/100 ({report.after_trust_score['grade']})"
        ),
        (
            f"  Cut Survival: {len(report.survived_cuts)} survived, {len(report.reverted_cuts)} reverted "
            f"(rate={rate_str})"
        ),
    ]
    for item in report.reverted_cuts:
        lines.append(f"    - [REVERTED] {item.cut_id} ({item.kind}: {item.target}) — {item.detail}")
    return "\n".join(lines)


def _format_human_evaluation(ev: HypothesisEvaluation) -> str:
    h = ev.hypothesis
    ar = ev.archived_regression
    lines = [
        f"Glowworm Evolution Probe [{ev.verdict}] — {h.id} ({h.kind}, scope={h.voice_scope})",
        f"  Target Transfer: {'PASS' if ev.target_transfer.passed else 'FAIL'} ({ev.target_transfer.detail})",
        f"  Falsification: {'PASS' if ev.falsification.passed else 'FAIL'} (checks={len(ev.falsification.checks_run)})",
        (
            f"  Archived Regression (GUARD): {ar.total_articles} article(s) | "
            f"regressions={ar.regression_count} | total_regret={ar.total_regret} | max_regret={ar.max_single_regret}"
        ),
    ]
    if ev.recommended_scope:
        lines.append(f"  GUARD Recommendation: Narrow voice_scope from '{h.voice_scope}' -> '{ev.recommended_scope}'.")
    if ev.reasons:
        lines.append(f"  Blocking Reasons: {', '.join(ev.reasons)}")
    for fail in ev.falsification.failures:
        lines.append(f"    - [FALSIFICATION] {fail}")
    for art in ar.articles:
        if art.flipped_to_fail or art.regret > 0:
            lines.append(
                f"    - [ARCHIVE] {art.article_id} ({art.voice}): "
                f"{art.baseline_score} -> {art.candidate_score} (regret={art.regret}, flipped={art.flipped_to_fail})"
            )
    return "\n".join(lines)


def _add_probe_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--hypothesis",
        required=True,
        help="Path to a RuleHypothesis JSON file, or '-' to read from stdin.",
    )
    parser.add_argument(
        "--archive-dir",
        type=Path,
        default=None,
        help="Optional directory of archived passing *.md articles (defaults to built-in benchmark archive).",
    )
    parser.add_argument(
        "--target-file",
        action="append",
        type=Path,
        default=[],
        help="Optional draft file exhibiting the target flaw (repeatable).",
    )
    parser.add_argument(
        "--office-rules",
        type=Path,
        default=None,
        help="Path to declarative office_rules.json registry (defaults to rules/office_rules.json).",
    )
    parser.add_argument(
        "--max-regret",
        type=int,
        default=DEFAULT_MAX_ALLOWED_REGRET,
        help=f"Maximum single-article GUARD directional regret allowed (default: {DEFAULT_MAX_ALLOWED_REGRET}).",
    )
    parser.add_argument(
        "--min-survival",
        type=float,
        default=DEFAULT_MIN_SURVIVAL_RATE,
        help=f"Minimum human-edit survival rate required when present (default: {DEFAULT_MIN_SURVIVAL_RATE}).",
    )
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON.")


def register_evolution_subparser(subparsers: Any) -> None:
    """Register `glowworm evolve <subcommand>` onto the main CLI parser."""
    evolve_p = subparsers.add_parser(
        "evolve",
        help="Mine recurring cuts, measure edit survival, run FGSE/GUARD probes, and promote/rollback office rules.",
    )
    ev_sub = evolve_p.add_subparsers(dest="evolve_command", required=True)

    mine_p = ev_sub.add_parser("mine", help="Mine recurring binding cuts and critic signals across articles.")
    mine_p.add_argument("--memory-dir", type=Path, default=None, help="Directory holding *.cuts.json and *.critic.json.")
    mine_p.add_argument("--min-articles", type=int, default=2, help="Minimum distinct articles required (default: 2).")
    mine_p.add_argument("--json", action="store_true", help="Output machine-readable JSON.")

    surv_p = ev_sub.add_parser("survival", help="Measure which ledger rules/deltas survived human edits.")
    surv_p.add_argument("--before", type=Path, required=True, help="Pre-human Glowworm draft Markdown file.")
    surv_p.add_argument("--after", type=Path, required=True, help="Post-human final Markdown file.")
    surv_p.add_argument("--cuts", type=str, default=None, help="Optional article ID of a Lifted Evidence Cuts ledger.")
    surv_p.add_argument("--memory-dir", type=Path, default=None, help="Override ledger directory.")
    surv_p.add_argument(
        "--voice",
        default=None,
        choices=["executive", "technical", "blend"],
        help="Voice preset (defaults to --cuts ledger base voice when provided, else 'executive').",
    )
    surv_p.add_argument("--json", action="store_true", help="Output machine-readable JSON.")

    probe_p = ev_sub.add_parser("probe", help="Run FGSE falsification/regression and GUARD directional regret probes.")
    _add_probe_args(probe_p)

    prom_p = ev_sub.add_parser("promote", help="Promote a validated RuleHypothesis into office_rules.json.")
    _add_probe_args(prom_p)
    prom_p.add_argument(
        "--approve",
        action="store_true",
        help="Explicit human approval required to persist a permanent office rule.",
    )

    list_p = ev_sub.add_parser("list", help="List promoted office rules in office_rules.json.")
    list_p.add_argument("--office-rules", type=Path, default=None, help="Path to office_rules.json.")
    list_p.add_argument("--include-rolled-back", action="store_true", help="Include rolled-back rules.")
    list_p.add_argument("--json", action="store_true", help="Output machine-readable JSON.")

    rb_p = ev_sub.add_parser("rollback", help="Deactivate a promoted office rule while preserving provenance.")
    rb_p.add_argument("rule_id", type=str, help="ID of the active office rule to roll back.")
    rb_p.add_argument("--office-rules", type=Path, default=None, help="Path to office_rules.json.")
    rb_p.add_argument("--reason", type=str, default=None, help="Optional rationale recorded in rule provenance.")
    rb_p.add_argument("--json", action="store_true", help="Output machine-readable JSON.")


def handle_evolution_command(args: argparse.Namespace) -> int:
    """Execute a parsed `glowworm evolve ...` command."""
    as_json = bool(getattr(args, "json", False))
    cmd = args.evolve_command

    if cmd == "mine":
        try:
            report = mine_rule_candidates(memory_dir=args.memory_dir, min_articles=args.min_articles)
        except (EvolutionError, OfficeRulesError, CutValidationError) as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)
        if as_json:
            print(json.dumps(report.to_dict(), indent=2))
        else:
            print(_format_human_mining(report))
        return 0

    if cmd == "survival":
        for label, path in (("before", args.before), ("after", args.after)):
            if not path.exists():
                return _emit_error(as_json, "FILE_NOT_FOUND", f"{label} file not found: {path}", exit_code=2)
        try:
            before_text = args.before.read_text(encoding="utf-8")
            after_text = args.after.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return _emit_error(as_json, "FILE_READ_ERROR", f"Failed to read draft file: {exc}", exit_code=2)

        ledger: Optional[CutLedger] = None
        if args.cuts:
            try:
                ledger = load_ledger(args.cuts, memory_dir=args.memory_dir)
            except CutValidationError as exc:
                return _emit_error(as_json, exc.code, exc.message, exit_code=2)

        resolved_voice = args.voice
        if resolved_voice is None:
            resolved_voice = ledger.base_voice.voice if (ledger is not None and ledger.base_voice) else "executive"

        try:
            report = measure_edit_survival(before_text, after_text, ledger=ledger, voice=resolved_voice)
        except (EvolutionError, CutValidationError, OfficeRulesError, ValueError) as exc:
            code = getattr(exc, "code", "INVALID_ARGUMENTS")
            msg = getattr(exc, "message", str(exc))
            return _emit_error(as_json, code, msg, exit_code=2)

        if as_json:
            print(json.dumps(report.to_dict(), indent=2))
        else:
            print(_format_human_survival(report))
        return 0

    if cmd == "probe":
        try:
            hypothesis = _load_hypothesis_input(args.hypothesis)
            archives = load_archive_dir(args.archive_dir) if args.archive_dir is not None else None
            targets = _load_target_texts(args.target_file)
            baseline_reg = load_office_rules(path=args.office_rules)
            evaluation = evaluate_hypothesis(
                hypothesis,
                archive_articles=archives,
                target_texts=targets,
                baseline_registry=baseline_reg,
                max_allowed_regret=args.max_regret,
                min_survival_rate=args.min_survival,
            )
        except (EvolutionError, OfficeRulesError, CutValidationError) as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)
        except ValueError as exc:
            return _emit_error(as_json, "INVALID_ARGUMENTS", str(exc), exit_code=2)

        if as_json:
            print(json.dumps(evaluation.to_dict(), indent=2))
        else:
            print(_format_human_evaluation(evaluation))
        return 0 if evaluation.verdict == "PROMOTE_READY" else 1

    if cmd == "promote":
        try:
            hypothesis = _load_hypothesis_input(args.hypothesis)
            archives = load_archive_dir(args.archive_dir) if args.archive_dir is not None else None
            targets = _load_target_texts(args.target_file)
            promo = promote_hypothesis(
                hypothesis,
                approved=bool(args.approve),
                registry_path=args.office_rules,
                archive_articles=archives,
                target_texts=targets,
                max_allowed_regret=args.max_regret,
                min_survival_rate=args.min_survival,
            )
        except EvolutionError as exc:
            exit_code = 1 if exc.code in ("APPROVAL_REQUIRED", "PROMOTION_BLOCKED", "DUPLICATE_RULE_ID") else 2
            return _emit_error(as_json, exc.code, exc.message, exit_code=exit_code)
        except (OfficeRulesError, CutValidationError) as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)
        except ValueError as exc:
            return _emit_error(as_json, "INVALID_ARGUMENTS", str(exc), exit_code=2)

        if as_json:
            print(json.dumps(promo.to_dict(), indent=2))
        else:
            print(
                f"Promoted office rule '{promo.rule.id}' ({promo.rule.kind}, scope={promo.rule.voice_scope}) "
                f"to {promo.registry_path}"
            )
        return 0

    if cmd == "list":
        try:
            reg: OfficeRulesRegistry = load_office_rules(path=args.office_rules)
        except OfficeRulesError as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)

        rules = reg.rules if args.include_rolled_back else [r for r in reg.rules if r.status == "active"]
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "schema_version": reg.schema_version,
                        "updated_at": reg.updated_at,
                        "rules": [r.to_dict() for r in rules],
                    },
                    indent=2,
                )
            )
        else:
            print(f"Glowworm Office Rules ({len(rules)} shown):")
            if not rules:
                print("  No office rules found.")
            for r in rules:
                print(f"  - {r.id} [{r.status}] ({r.kind}, scope={r.voice_scope}, sev={r.severity}): {r.value!r}")
        return 0

    if cmd == "rollback":
        try:
            rolled = rollback_office_rule(args.rule_id, registry_path=args.office_rules, reason=args.reason)
        except EvolutionError as exc:
            exit_code = 1 if exc.code in ("RULE_NOT_FOUND", "ALREADY_ROLLED_BACK") else 2
            return _emit_error(as_json, exc.code, exc.message, exit_code=exit_code)
        except OfficeRulesError as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)

        if as_json:
            print(json.dumps({"ok": True, "rule": rolled.to_dict()}, indent=2))
        else:
            print(f"Rolled back office rule '{rolled.id}' (status={rolled.status}).")
        return 0

    return _emit_error(as_json, "UNKNOWN_COMMAND", f"Unknown evolve subcommand: {cmd}")
