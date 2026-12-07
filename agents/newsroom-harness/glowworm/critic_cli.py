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
"""CLI subcommands for the Glowworm V2 Blind Editorial Critic (`glowworm critic ...`)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Callable, Dict, Optional

from .critic import (
    CRITIC_CHAIRS,
    CRITIC_GATES,
    ChairCheckResult,
    CriticError,
    CriticGradeResult,
    CriticHistory,
    DEFAULT_MAX_ITERATIONS,
    build_critic_packet,
    check_chair_verdict,
    critic_history_path,
    grade_critic_verdict,
    grade_dual_chair_verdicts,
    load_critic_history,
    summarize_critic_history,
)
from .cuts import CutLedger, CutValidationError, load_ledger


def _emit_error(as_json: bool, error_code: str, message: str, exit_code: int = 2) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error_code": error_code, "message": message}, indent=2))
    else:
        print(f"Error [{error_code}]: {message}", file=sys.stderr)
    return exit_code


def _atomic_write_json_file(target: Path, payload: Dict[str, Any]) -> None:
    """Atomically write JSON to `target` (0o600 on POSIX), refusing symlinked targets."""
    if target.is_symlink():
        raise CriticError("UNSAFE_OUT_PATH", f"Refusing to write to symlinked path: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise CriticError("UNSAFE_OUT_PATH", f"Refusing to write to symlinked path: {target}")
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            if os.name == "posix" and hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), 0o600)
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        if target.is_symlink():
            raise CriticError("UNSAFE_OUT_PATH", f"Refusing to write to symlinked path: {target}")
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _add_shared_draft_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("file", type=Path, help="Path to the Markdown draft file.")
    parser.add_argument("--cuts", type=str, default=None, help="Article ID of a Lifted Evidence Cuts ledger.")
    parser.add_argument(
        "--article-id",
        type=str,
        default=None,
        help="Article ID for critic round history (defaults to --cuts if set).",
    )
    parser.add_argument("--memory-dir", type=Path, default=None, help="Override ledger/critic memory directory.")
    parser.add_argument(
        "--reference-file",
        action="append",
        type=Path,
        default=[],
        help="Reference source file for unattributed source copy checks (repeatable).",
    )
    parser.add_argument(
        "--voice",
        default="executive",
        choices=["executive", "technical", "blend"],
        help="Voice preset when --cuts is not provided.",
    )
    parser.add_argument("--executive-weight", type=float, default=None, help="Weight for Executive voice (0.0-1.0).")
    parser.add_argument("--technical-weight", type=float, default=None, help="Weight for Technical voice (0.0-1.0).")
    parser.add_argument("--mix", type=str, default=None, help="Per-dimension voice override.")
    parser.add_argument("--builder-model", type=str, default=None, help="Model identifier used for drafting.")
    parser.add_argument("--critic-model", type=str, default=None, help="Model identifier chosen for Blind Critic.")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON.")


def _load_draft_and_context(
    args: argparse.Namespace,
    parse_mix_fn: Callable[[Optional[str]], Optional[Dict[str, str]]],
) -> tuple[str, Optional[Dict[str, str]], Optional[CutLedger], Optional[Dict[str, str]]]:
    if not args.file.exists():
        raise CriticError("FILE_NOT_FOUND", f"Draft file not found: {args.file}")
    try:
        mix = parse_mix_fn(args.mix)
    except ValueError as exc:
        raise CriticError("INVALID_MIX", str(exc)) from exc

    ledger: Optional[CutLedger] = None
    if args.cuts:
        try:
            ledger = load_ledger(args.cuts, memory_dir=args.memory_dir)
        except CutValidationError as exc:
            raise CriticError(exc.code, exc.message) from exc

    reference_texts: Optional[Dict[str, str]] = None
    if args.reference_file:
        reference_texts = {}
        for ref_path in args.reference_file:
            if not ref_path.exists():
                raise CriticError("REFERENCE_FILE_NOT_FOUND", f"Reference file not found: {ref_path}")
            try:
                reference_texts[str(ref_path)] = ref_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise CriticError("REFERENCE_FILE_READ_ERROR", f"Failed to read reference file '{ref_path}': {exc}") from exc

    try:
        draft_text = args.file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CriticError("FILE_READ_ERROR", f"Failed to read draft file '{args.file}': {exc}") from exc

    return draft_text, mix, ledger, reference_texts


def _format_human_grade(path: Path, result: CriticGradeResult) -> str:
    ts = result.trust_score
    ws = result.writing_score
    if result.publish_ready:
        status = "PUBLISH_READY"
    elif result.escalate_to_human:
        status = "ESCALATE_TO_HUMAN"
    else:
        status = "REVISE"

    ts_status = "PASS" if ts["passed"] else "FAIL"
    ws_status = "PASS" if ws.passed else "FAIL"
    gate_fail_note = f" — failed gates: {', '.join(ws.failed_gates)}" if ws.failed_gates else ""
    hf_note = f" — hard-fail: {', '.join(ts['hard_fail_codes'])}" if ts.get("hard_fail_codes") else ""

    lines = [
        f"Glowworm Blind Critic [{status}] — {path} (round {result.iteration}/{result.max_iterations})",
        (
            f"  Trust Score: {ts['score']}/100 ({ts['grade']}) "
            f"[{ts_status}, floor: {ts['passing_grade']}/{ts['passing_score']}{hf_note}]"
        ),
        (
            f"  Writing Score: {ws.score}/100 ({ws.grade}) "
            f"[{ws_status}, floor: {ws.passing_grade}/{ws.passing_score}{gate_fail_note}]"
        ),
    ]
    if result.chair_mode == "dual":
        lines.append(
            f"  Two-Chair Split: Technical Verifier={result.tech_chair_score}/40 | "
            f"Writing Editor={result.writing_chair_score}/60"
        )
    if result.previous_writing_score is not None and result.score_delta_from_previous is not None:
        delta = result.score_delta_from_previous
        best_sha = result.best_draft_sha256[:12] if result.best_draft_sha256 else "unknown"
        if result.score_regressed:
            lines.append(
                f"  Trend: REGRESSED ({delta:+d} vs Round {result.iteration - 1}; "
                f"best: Round {result.best_iteration} at {result.best_writing_score}/100, sha={best_sha})"
            )
        else:
            lines.append(
                f"  Trend: {delta:+d} vs Round {result.iteration - 1} "
                f"(best: Round {result.best_iteration} at {result.best_writing_score}/100)"
            )
    if result.builder_model or result.critic_model:
        cf = (
            "cross-family"
            if result.cross_family is True
            else ("same-family" if result.cross_family is False else "unclassified")
        )
        lines.append(
            f"  Models: builder={result.builder_model or 'unspecified'} | "
            f"critic={result.critic_model or 'unspecified'} ({cf})"
        )
    lines.append("  Gates:")
    for gid in CRITIC_GATES:
        gv = result.gates[gid]
        lines.append(f"    - {gid}: {gv.score}/20 [{gv.status.upper()}] — {gv.rationale}")
    if result.blocking_findings:
        lines.append(f"  Blocking Findings ({len(result.blocking_findings)}):")
        for f in result.blocking_findings:
            ex = f" [{f.excerpt}]" if f.excerpt else ""
            lines.append(f"    - [{f.severity.upper()}] {f.gate}: {f.issue} -> Fix: {f.fix}{ex}")
    if result.escalate_to_human:
        lines.append(
            f"  Escalation: Reached max iterations ({result.max_iterations}) without publish readiness; "
            "handing remaining findings to human author."
        )
    return "\n".join(lines)


def _format_human_history(history: CriticHistory) -> str:
    lines = [f"Glowworm Critic History — {history.article_id} ({len(history.rounds)} round(s))"]
    if not history.rounds:
        lines.append("  No critic rounds recorded yet.")
        return "\n".join(lines)
    summary = summarize_critic_history(history.rounds)
    if summary["best_iteration"] is not None:
        best_sha = str(summary["best_draft_sha256"] or "")[:12]
        lines.append(
            f"  Best Round: Round {summary['best_iteration']} "
            f"({summary['best_writing_score']}/100 {summary['best_writing_grade']}, sha={best_sha})"
        )
    running_best: Optional[int] = None
    prev_score: Optional[int] = None
    for r in history.rounds:
        status = "PUBLISH_READY" if r.publish_ready else ("ESCALATE" if r.escalate_to_human else "REVISE")
        cur_score = r.writing_score.get("score")
        reg_note = ""
        if isinstance(cur_score, int) and not isinstance(cur_score, bool):
            if (prev_score is not None and cur_score < prev_score) or (
                running_best is not None and cur_score < running_best
            ):
                reg_note = " [REGRESSED]"
            running_best = cur_score if running_best is None else max(running_best, cur_score)
            prev_score = cur_score
        lines.append(
            f"  - Round {r.iteration} [{status}]{reg_note} ({r.recorded_at}): "
            f"Trust={r.trust_score.get('score')}/{r.trust_score.get('grade')} | "
            f"Writing={r.writing_score.get('score')}/{r.writing_score.get('grade')} | "
            f"builder={r.builder_model or '?'} critic={r.critic_model or '?'} | "
            f"findings={len(r.blocking_findings)}"
        )
    return "\n".join(lines)


def register_critic_subparser(subparsers: Any) -> None:
    """Register `glowworm critic <subcommand>` onto the main CLI parser."""
    critic_p = subparsers.add_parser(
        "critic",
        help="Build writer-blind Critic Packets, grade verdicts, and inspect critic history.",
    )
    critic_sub = critic_p.add_subparsers(dest="critic_command", required=True)

    packet_p = critic_sub.add_parser(
        "packet",
        help="Build a self-contained, writer-blind Critic Packet (combined 5-Gate or scoped Two-Chair).",
    )
    _add_shared_draft_args(packet_p)
    packet_p.add_argument(
        "--chair",
        default="combined",
        choices=list(CRITIC_CHAIRS),
        help="Critic chair scope: 'combined' (all 5 gates), 'technical' (Gates 4-5, 40 pts), or 'writing' (Gates 1-3, 60 pts).",
    )
    packet_p.add_argument(
        "--allow-unverified",
        action="store_true",
        help="Build packet even if deterministic lint has not yet passed Trust Score >= B+.",
    )
    packet_p.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Write full Critic Packet JSON to this path instead of printing to stdout.",
    )

    check_p = critic_sub.add_parser(
        "check-chair",
        help="Read-only validation of a single staggered chair verdict (technical first, writing second) before merging.",
    )
    check_p.add_argument("file", type=Path, help="Path to the Markdown draft file.")
    check_p.add_argument(
        "--chair",
        required=True,
        choices=["technical", "writing"],
        help="Chair to validate: 'technical' (Gates 4-5, 40 pts) or 'writing' (Gates 1-3, 60 pts).",
    )
    check_p.add_argument(
        "--verdict",
        required=True,
        help="Path to the chair verdict JSON or raw Swarm board file (or '-' for stdin).",
    )
    check_p.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional path to save the full untruncated chair report JSON (readable via read_file up to 46 KB).",
    )
    check_p.add_argument(
        "--compact",
        action="store_true",
        help="With --json, keep errors verbatim and budget warnings for shell stdout while linking full_report_path.",
    )
    check_p.add_argument("--json", action="store_true", help="Output machine-readable JSON.")

    grade_p = critic_sub.add_parser(
        "grade",
        help="Validate single or Two-Chair Blind Critic verdicts (auto-unwrapping raw Swarm board output) and log history.",
    )
    _add_shared_draft_args(grade_p)
    grade_p.add_argument(
        "--verdict",
        default=None,
        help="Path to combined 5-Gate verdict JSON or raw Swarm board file (or '-' for stdin).",
    )
    grade_p.add_argument(
        "--tech-verdict",
        default=None,
        help="[Two-Chair] Path to Chair 1 (Technical, Gates 4-5) verdict JSON or raw Swarm board file (or '-').",
    )
    grade_p.add_argument(
        "--writing-verdict",
        default=None,
        help="[Two-Chair] Path to Chair 2 (Writing, Gates 1-3) verdict JSON or raw Swarm board file (or '-').",
    )
    grade_p.add_argument(
        "--tech-critic-model",
        type=str,
        default=None,
        help="[Two-Chair] Model identifier chosen for Chair 1 (Technical & Sourcing Verifier).",
    )
    grade_p.add_argument(
        "--writing-critic-model",
        type=str,
        default=None,
        help="[Two-Chair] Model identifier chosen for Chair 2 (Human-Grade Writing Editor).",
    )
    grade_p.add_argument(
        "--max-iterations",
        type=int,
        default=DEFAULT_MAX_ITERATIONS,
        help=f"Circuit breaker threshold before escalating to human author (default: {DEFAULT_MAX_ITERATIONS}).",
    )
    grade_p.add_argument(
        "--no-save-history",
        action="store_true",
        help="Do not append this round to memory/<article-id>.critic.json.",
    )
    grade_p.add_argument(
        "--report-out",
        type=Path,
        default=None,
        help="Optional path to save the full untruncated grade report JSON (readable via read_file up to 46 KB).",
    )
    grade_p.add_argument(
        "--compact",
        action="store_true",
        help="With --json, budget warnings for shell stdout while linking full_report_path for read_file.",
    )

    hist_p = critic_sub.add_parser(
        "history",
        help="Inspect persisted Blind Critic grading rounds for an article.",
    )
    hist_p.add_argument("article_id", type=str, help="Article ID slug.")
    hist_p.add_argument("--memory-dir", type=Path, default=None, help="Override critic memory directory.")
    hist_p.add_argument("--json", action="store_true", help="Output machine-readable JSON.")


def handle_critic_command(
    args: argparse.Namespace,
    *,
    parse_mix_fn: Callable[[Optional[str]], Optional[Dict[str, str]]],
) -> int:
    """Execute a parsed `glowworm critic ...` command."""
    as_json = bool(getattr(args, "json", False))

    if args.critic_command == "packet":
        try:
            draft_text, mix, ledger, reference_texts = _load_draft_and_context(args, parse_mix_fn)
            packet = build_critic_packet(
                draft_text,
                article_id=args.article_id,
                ledger=ledger,
                memory_dir=args.memory_dir,
                reference_texts=reference_texts,
                voice=args.voice,
                executive_weight=args.executive_weight,
                technical_weight=args.technical_weight,
                mix=mix,
                builder_model=args.builder_model,
                critic_model=args.critic_model,
                allow_unverified=args.allow_unverified,
                chair=args.chair,
            )
        except CriticError as exc:
            exit_code = 1 if exc.code == "LINT_NOT_PASSED" else 2
            return _emit_error(as_json, exc.code, exc.message, exit_code=exit_code)
        except CutValidationError as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)
        except ValueError as exc:
            return _emit_error(as_json, "INVALID_ARGUMENTS", str(exc))

        serialized = json.dumps(packet.to_dict(), indent=2, ensure_ascii=False)
        if args.out is not None:
            try:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(serialized + "\n", encoding="utf-8")
            except OSError as exc:
                return _emit_error(as_json, "FILE_WRITE_ERROR", f"Failed to write packet '{args.out}': {exc}")
            if as_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "chair": packet.chair,
                            "packet_path": str(args.out),
                            "article_id": packet.article_id,
                            "iteration": packet.iteration,
                            "draft_sha256": packet.draft_sha256,
                            "lint_passed": packet.lint_summary["passed"],
                            "trust_score": packet.lint_summary["trust_score"],
                        },
                        indent=2,
                    )
                )
            else:
                ts = packet.lint_summary["trust_score"]
                print(
                    f"Critic packet ({packet.chair}) written to {args.out} "
                    f"(round {packet.iteration}, sha256={packet.draft_sha256[:12]}, "
                    f"Trust Score={ts['score']}/100 {ts['grade']})"
                )
        else:
            print(serialized)
        return 0

    if args.critic_command == "check-chair":
        try:
            if not args.file.exists():
                raise CriticError("FILE_NOT_FOUND", f"Draft file not found: {args.file}")
            try:
                draft_text = args.file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise CriticError("FILE_READ_ERROR", f"Failed to read draft '{args.file}': {exc}") from exc
            if args.verdict == "-":
                raw_verdict = sys.stdin.read()
            else:
                vpath = Path(args.verdict)
                if not vpath.exists():
                    raise CriticError("FILE_NOT_FOUND", f"Chair verdict file not found: {vpath}")
                try:
                    raw_verdict = vpath.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise CriticError("FILE_READ_ERROR", f"Failed to read chair verdict '{vpath}': {exc}") from exc
            check_res: ChairCheckResult = check_chair_verdict(draft_text, raw_verdict, chair=args.chair)
        except CriticError as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)

        full_report_path: Optional[str] = None
        if args.out is not None:
            try:
                _atomic_write_json_file(args.out, check_res.to_dict())
            except CriticError as exc:
                return _emit_error(as_json, exc.code, exc.message)
            except OSError as exc:
                return _emit_error(as_json, "FILE_WRITE_ERROR", f"Failed to write chair report '{args.out}': {exc}")
            full_report_path = str(args.out)
        elif args.verdict != "-":
            full_report_path = str(Path(args.verdict))

        if as_json:
            payload = (
                check_res.to_compact_dict(full_report_path=full_report_path)
                if getattr(args, "compact", False)
                else check_res.to_dict()
            )
            if not getattr(args, "compact", False) and full_report_path:
                payload["full_report_path"] = full_report_path
            print(json.dumps(payload, indent=2))
        else:
            status_lbl = "PASS" if check_res.chair_passed else "REVISE"
            print(
                f"Glowworm Chair Check [{status_lbl}] — {check_res.chair} "
                f"({check_res.chair_score}/{check_res.chair_max}, floor {check_res.chair_pass_floor}/{check_res.chair_max}, "
                f"errors: {check_res.error_findings_count}) -> {check_res.recommended_action}"
            )
        return 0 if check_res.chair_passed else 1

    if args.critic_command == "grade":
        def _read_verdict_arg(spec: str, label: str) -> str:
            if spec == "-":
                return sys.stdin.read()
            vpath = Path(spec)
            if not vpath.exists():
                raise CriticError("FILE_NOT_FOUND", f"{label} file not found: {vpath}")
            try:
                return vpath.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise CriticError("FILE_READ_ERROR", f"Failed to read {label} '{vpath}': {exc}") from exc

        try:
            draft_text, mix, ledger, reference_texts = _load_draft_and_context(args, parse_mix_fn)
            has_single = args.verdict is not None
            has_tech = args.tech_verdict is not None
            has_writing = args.writing_verdict is not None

            if has_single and (has_tech or has_writing):
                raise CriticError(
                    "INVALID_ARGUMENTS",
                    "Specify either --verdict (combined mode) OR both --tech-verdict and --writing-verdict (Two-Chair mode), not both.",
                )
            if not has_single and not (has_tech and has_writing):
                raise CriticError(
                    "INVALID_ARGUMENTS",
                    "Missing verdict input: pass --verdict <file> (combined mode) OR both --tech-verdict <file> and --writing-verdict <file> (Two-Chair mode).",
                )

            if has_single:
                if args.tech_critic_model is not None or args.writing_critic_model is not None:
                    raise CriticError(
                        "INVALID_ARGUMENTS",
                        "Use --critic-model (not --tech-critic-model / --writing-critic-model) in single-verdict mode.",
                    )
                raw_verdict = _read_verdict_arg(args.verdict, "Verdict")
                result = grade_critic_verdict(
                    draft_text,
                    raw_verdict,
                    article_id=args.article_id,
                    ledger=ledger,
                    memory_dir=args.memory_dir,
                    reference_texts=reference_texts,
                    voice=args.voice,
                    executive_weight=args.executive_weight,
                    technical_weight=args.technical_weight,
                    mix=mix,
                    builder_model=args.builder_model,
                    critic_model=args.critic_model,
                    max_iterations=args.max_iterations,
                    persist_history=not args.no_save_history,
                )
            else:
                if args.critic_model is not None:
                    raise CriticError(
                        "INVALID_ARGUMENTS",
                        "Use --tech-critic-model and --writing-critic-model (not --critic-model) in Two-Chair mode.",
                    )
                if args.tech_verdict == "-" and args.writing_verdict == "-":
                    shared_stdin = sys.stdin.read()
                    raw_tech = shared_stdin
                    raw_writing = shared_stdin
                else:
                    raw_tech = _read_verdict_arg(args.tech_verdict, "Technical verdict")
                    raw_writing = _read_verdict_arg(args.writing_verdict, "Writing verdict")
                result = grade_dual_chair_verdicts(
                    draft_text,
                    raw_tech,
                    raw_writing,
                    article_id=args.article_id,
                    ledger=ledger,
                    memory_dir=args.memory_dir,
                    reference_texts=reference_texts,
                    voice=args.voice,
                    executive_weight=args.executive_weight,
                    technical_weight=args.technical_weight,
                    mix=mix,
                    builder_model=args.builder_model,
                    tech_critic_model=args.tech_critic_model,
                    writing_critic_model=args.writing_critic_model,
                    max_iterations=args.max_iterations,
                    persist_history=not args.no_save_history,
                )
        except CriticError as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)
        except CutValidationError as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)
        except ValueError as exc:
            return _emit_error(as_json, "INVALID_ARGUMENTS", str(exc), exit_code=2)

        full_report_path: Optional[str] = None
        if getattr(args, "report_out", None) is not None:
            try:
                _atomic_write_json_file(args.report_out, result.to_dict())
            except CriticError as exc:
                return _emit_error(as_json, exc.code, exc.message)
            except OSError as exc:
                return _emit_error(
                    as_json, "FILE_WRITE_ERROR", f"Failed to write grade report '{args.report_out}': {exc}"
                )
            full_report_path = str(args.report_out)
        elif not args.no_save_history and result.article_id:
            try:
                hist_path = critic_history_path(result.article_id, memory_dir=args.memory_dir)
                if hist_path.exists():
                    full_report_path = str(hist_path)
            except CriticError:
                full_report_path = None

        if as_json:
            payload = (
                result.to_compact_dict(full_report_path=full_report_path)
                if getattr(args, "compact", False)
                else result.to_dict()
            )
            if not getattr(args, "compact", False) and full_report_path:
                payload["full_report_path"] = full_report_path
            print(json.dumps(payload, indent=2))
        else:
            print(_format_human_grade(args.file, result))
        return 0 if result.publish_ready else 1

    if args.critic_command == "history":
        try:
            history = load_critic_history(args.article_id, memory_dir=args.memory_dir)
        except CriticError as exc:
            return _emit_error(as_json, exc.code, exc.message, exit_code=2)
        if as_json:
            summary = summarize_critic_history(history.rounds)
            print(json.dumps({"ok": True, **history.to_dict(), **summary}, indent=2))
        else:
            print(_format_human_history(history))
        return 0

    return _emit_error(as_json, "UNKNOWN_COMMAND", f"Unknown critic subcommand: {args.critic_command}")
