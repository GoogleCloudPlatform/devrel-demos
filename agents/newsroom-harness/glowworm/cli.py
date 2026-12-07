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
"""Command-line interface for Glowworm Newsroom — a newsroom for your AI agents."""

import argparse
import json
from pathlib import Path
import sys
from typing import Dict, List, Optional

from .analyzer import AnalysisResult, analyze_markdown
from .critic_cli import handle_critic_command, register_critic_subparser
from .cuts import CutLedger, CutValidationError, load_ledger
from .cuts_cli import handle_cuts_command, register_cuts_subparser
from .evolution_cli import handle_evolution_command, register_evolution_subparser
from .export_cli import handle_export_command, register_export_subparser
from .hooks_cli import handle_hook_command, register_hook_subparser
from .intake_cli import handle_intake_command, register_intake_subparser
from .memory_cli import handle_memory_command, register_memory_subparser
from .newsroom_cli import handle_newsroom_command, register_newsroom_subparser
from .office_rules import OfficeRulesError, OfficeRulesRegistry, load_office_rules
from .profiles import SETTING_DIMENSIONS


def _emit_lint_error(as_json: bool, error_code: str, message: str) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error_code": error_code, "message": message}, indent=2))
    else:
        print(f"Error: {message}", file=sys.stderr)
    return 2


def _parse_mix_arg(mix_str: Optional[str]) -> Optional[Dict[str, str]]:
    if not mix_str:
        return None
    result: Dict[str, str] = {}
    for pair in mix_str.split(","):
        pair = pair.strip()
        if not pair:
            continue
        if "=" not in pair:
            raise ValueError(f"Invalid --mix entry '{pair}'. Expected key=executive|technical.")
        k, v = pair.split("=", 1)
        k = k.strip().lower()
        v = v.strip().lower()
        if k not in SETTING_DIMENSIONS:
            raise ValueError(f"Unknown --mix dimension '{k}'. Valid dimensions: {', '.join(SETTING_DIMENSIONS)}")
        if v not in ("executive", "technical"):
            raise ValueError(f"Invalid value '{v}' for '{k}'. Expected 'executive' or 'technical'.")
        result[k] = v
    return result


def _format_human_report(path: Path, result: AnalysisResult) -> str:
    m = result.metrics
    ts = result.trust_score
    status = "PASS" if result.passed else "FAIL"
    ts_status = "PASS" if ts.passed else "FAIL"
    hard_fail_note = f" — hard-fail: {', '.join(ts.hard_fail_codes)}" if ts.hard_fail_codes else ""
    lines = [
        f"Glowworm Linter [{status}] — {path}",
        (
            f"  Trust Score: {ts.score}/100 ({ts.grade}) "
            f"[{ts_status}, floor: {ts.passing_grade}/{ts.passing_score}{hard_fail_note}]"
        ),
        (
            f"  Profile: {m.voice_profile} "
            f"(Executive={m.executive_weight:.2f}, Technical={m.technical_weight:.2f})"
        ),
        (
            f"  Words: {m.total_words} | Paragraphs: {m.total_paragraphs} "
            f"(avg {m.avg_para_words}w, max {m.max_para_words}w) | "
            f"Bullets: {m.total_bullets} ({m.bullet_block_ratio:.1%} of blocks, "
            f"{m.bold_lead_bullet_ratio:.1%} bold-lead)"
        ),
        (
            f"  Sentences: {m.total_sentences} (avg {m.avg_sentence_words}w, "
            f"Burstiness CV: {m.sentence_length_cv}) | "
            f"FK Grade: {m.fk_grade} | "
            f"Enterprise Pronouns: {m.enterprise_pronouns_per_1k}/1k | "
            f"Numeric Proof: {m.numbers_per_1k}/1k | "
            f"Trust Pillars: {m.trust_pillar_hits}"
        ),
    ]
    if not result.issues:
        lines.append("  No style or structural issues detected.")
    else:
        lines.append(f"  Issues ({len(result.issues)}):")
        for issue in result.issues:
            loc = f"line {issue.line}: " if issue.line else ""
            ex = f" [{issue.excerpt}]" if issue.excerpt else ""
            lines.append(f"    - [{issue.severity.upper()}] {issue.code}: {loc}{issue.message}{ex}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="glowworm",
        description="Glowworm Newsroom: a newsroom for your AI agents — writing workshop and verification engine.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    lint_p = subparsers.add_parser("lint", help="Lint a Markdown draft against the Glowworm profile.")
    lint_p.add_argument("file", type=Path, help="Path to the Markdown file to analyze.")
    lint_p.add_argument(
        "--voice",
        default="executive",
        choices=["executive", "technical", "blend"],
        help="Voice preset: 'executive' (default flagship), 'technical' (practitioner), or 'blend' (50/50).",
    )
    lint_p.add_argument("--executive-weight", type=float, default=None, help="Weight for Executive voice (0.0-1.0).")
    lint_p.add_argument(
        "--technical-weight", type=float, default=None, help="Weight for Cloud Technical voice (0.0-1.0)."
    )
    lint_p.add_argument(
        "--mix",
        type=str,
        default=None,
        help=(
            "Per-dimension override, e.g. "
            "voice_pronouns=executive,structure=executive,tables=technical"
        ),
    )
    lint_p.add_argument(
        "--cuts",
        type=str,
        default=None,
        help="Article ID of a Lifted Evidence Cuts ledger to enforce during lint.",
    )
    lint_p.add_argument(
        "--memory-dir",
        type=Path,
        default=None,
        help="Override ledger directory when using --cuts (defaults to GLOWWORM_MEMORY_DIR or <repo>/memory).",
    )
    lint_p.add_argument(
        "--reference-file",
        action="append",
        type=Path,
        default=[],
        help="Reference source file to check against unattributed >=10-word copying (repeatable).",
    )
    office_rules_group = lint_p.add_mutually_exclusive_group()
    office_rules_group.add_argument(
        "--office-rules",
        type=Path,
        default=None,
        help="Path to declarative office_rules.json registry (defaults to rules/office_rules.json).",
    )
    office_rules_group.add_argument(
        "--no-office-rules",
        action="store_true",
        help="Skip enforcing promoted rules from rules/office_rules.json.",
    )
    lint_p.add_argument("--json", action="store_true", help="Output machine-readable JSON.")

    register_cuts_subparser(subparsers)
    register_intake_subparser(subparsers)
    register_critic_subparser(subparsers)
    register_evolution_subparser(subparsers)
    register_newsroom_subparser(subparsers)
    register_export_subparser(subparsers)
    register_memory_subparser(subparsers)
    register_hook_subparser(subparsers)

    args = parser.parse_args(argv)

    if args.command == "cuts":
        return handle_cuts_command(args, parse_mix_fn=_parse_mix_arg)

    if args.command == "intake":
        return handle_intake_command(args)

    if args.command == "critic":
        return handle_critic_command(args, parse_mix_fn=_parse_mix_arg)

    if args.command == "evolve":
        return handle_evolution_command(args)

    if args.command == "newsroom":
        return handle_newsroom_command(args)

    if args.command == "export":
        return handle_export_command(args)

    if args.command == "memory":
        return handle_memory_command(args)

    if args.command == "hook":
        return handle_hook_command(args)

    if args.command == "lint":
        if not args.file.exists():
            return _emit_lint_error(args.json, "FILE_NOT_FOUND", f"file not found: {args.file}")
        try:
            mix = _parse_mix_arg(args.mix)
        except ValueError as exc:
            return _emit_lint_error(args.json, "INVALID_MIX", str(exc))

        ledger: Optional[CutLedger] = None
        if args.cuts:
            try:
                ledger = load_ledger(args.cuts, memory_dir=args.memory_dir)
            except CutValidationError as exc:
                return _emit_lint_error(args.json, exc.code, exc.message)

        reference_texts: Optional[Dict[str, str]] = None
        if args.reference_file:
            reference_texts = {}
            for ref_path in args.reference_file:
                if not ref_path.exists():
                    return _emit_lint_error(
                        args.json,
                        "REFERENCE_FILE_NOT_FOUND",
                        f"reference file not found: {ref_path}",
                    )
                try:
                    reference_texts[str(ref_path)] = ref_path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    return _emit_lint_error(
                        args.json,
                        "REFERENCE_FILE_READ_ERROR",
                        f"failed to read reference file '{ref_path}': {exc}",
                    )

        office_rules_reg: Optional[OfficeRulesRegistry] = None
        use_default_office = not bool(args.no_office_rules)
        if args.office_rules is not None and not args.no_office_rules:
            try:
                office_rules_reg = load_office_rules(path=args.office_rules)
            except OfficeRulesError as exc:
                return _emit_lint_error(args.json, exc.code, exc.message)

        try:
            text = args.file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return _emit_lint_error(
                args.json,
                "FILE_READ_ERROR",
                f"failed to read draft file '{args.file}': {exc}",
            )

        try:
            result = analyze_markdown(
                text,
                voice=args.voice,
                executive_weight=args.executive_weight,
                technical_weight=args.technical_weight,
                mix=mix,
                ledger=ledger,
                reference_texts=reference_texts,
                office_rules=office_rules_reg,
                use_default_office_rules=use_default_office,
            )
        except (CutValidationError, OfficeRulesError, ValueError) as exc:
            err_code = getattr(exc, "code", "INVALID_ARGUMENTS")
            err_msg = getattr(exc, "message", str(exc))
            return _emit_lint_error(args.json, err_code, err_msg)

        if args.json:
            print(json.dumps(result.to_dict(), indent=2))
        else:
            print(_format_human_report(args.file, result))
        return 0 if result.passed else 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
