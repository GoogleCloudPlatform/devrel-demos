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
"""CLI subcommands for Glowworm V2 Google Docs intake (`glowworm intake ...`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Optional

from .cuts import (
    BaseVoiceConfig,
    CutLedger,
    CutValidationError,
    SOURCE_ROLES,
    _make_unique_article_id,
    load_ledger,
    resolve_ledger_path,
    save_ledger,
    slugify_article_id,
)
from .intake import IntakeError, IntakeResult, intake_gdoc


def _emit_error(as_json: bool, error_code: str, message: str, exit_code: int = 2) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error_code": error_code, "message": message}, indent=2))
    else:
        print(f"Error [{error_code}]: {message}", file=sys.stderr)
    return exit_code


def _load_json_input(source: str, label: str) -> Any:
    try:
        if source == "-":
            raw = sys.stdin.read()
        else:
            path = Path(source)
            if not path.exists():
                raise IntakeError("FILE_NOT_FOUND", f"{label} file not found: {path}")
            raw = path.read_text(encoding="utf-8")
    except IntakeError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise IntakeError("FILE_READ_ERROR", f"Failed to read {label} '{source}': {exc}") from exc

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise IntakeError("INVALID_JSON", f"Invalid JSON in {label} '{source}': {exc}") from exc


def _format_human_intake(
    result: IntakeResult,
    out_md: Optional[Path] = None,
    article_id: Optional[str] = None,
    ledger_path: Optional[Path] = None,
) -> str:
    ex = result.extract
    gt = result.glowworm_tab
    tab_status = (
        f"reuse existing ({gt.target_tab_id})"
        if gt.target_tab_exists
        else "create fresh tab"
    )
    lines = [
        f"Glowworm Google Docs Intake — {ex.title or ex.document_id}",
        f"  Source URI: {ex.source_uri} (tab: {ex.tab_title or ex.tab_id})",
        f"  Target Glowworm tab: {gt.target_tab_title} [{tab_status}]",
        (
            f"  Metadata: {result.unresolved_comments_count} open comment(s) | "
            f"{ex.unresolved_suggestions_count} suggestion(s) | "
            f"{ex.smart_chips_count} Smart Canvas chip(s)"
        ),
        f"  Granular writeback required: {'yes' if result.requires_granular_writeback else 'no'}",
    ]
    if article_id:
        lp = f" ({ledger_path})" if ledger_path else ""
        lines.append(f"  Article ID: {article_id}{lp}")
    if gt.create_command:
        lines.append(f"  Create tab command: {gt.create_command}")
    if result.source_action:
        lines.append(f"  Ledger source: {result.source_action} (role={result.source_role})")
    if result.transport_summary:
        ts = result.transport_summary
        lines.append(
            f"  Transport: rev {ts['revision']} | transported={len(ts['transported_ids'])} | stale={len(ts['stale_ids'])}"
        )
    if out_md is not None:
        lines.append(f"  Markdown written: {out_md}")
    if result.comment_candidates:
        lines.append(f"  Comment candidates ({len(result.comment_candidates)}):")
        for c in result.comment_candidates:
            confirm = " [confirm authority]" if c.needs_confirmation else ""
            anchor = f' (on "{c.quoted_anchor[:50]}")' if c.quoted_anchor else ""
            lines.append(f"    - [{c.authority}{confirm}] {c.speaker}: {c.content}{anchor}")
    else:
        lines.append("  No open comment candidates.")
    return "\n".join(lines)


def register_intake_subparser(subparsers: Any) -> None:
    """Register `glowworm intake <subcommand>` onto the main CLI parser."""
    intake_p = subparsers.add_parser(
        "intake",
        help="Deterministically ingest external draft sources and collaborator feedback.",
    )
    intake_sub = intake_p.add_subparsers(dest="intake_command", required=True)

    gdocs_p = intake_sub.add_parser(
        "gdocs",
        help="Parse `gdocs readonly read --json` (and optional `list-comments --json`) into Glowworm.",
    )
    gdocs_p.add_argument(
        "--doc-json",
        required=True,
        help="Path to JSON from `gdocs readonly read DOC_ID --json`, or '-' for stdin.",
    )
    gdocs_p.add_argument(
        "--comments-json",
        default=None,
        help="Optional path to JSON from `gdocs readonly list-comments DOC_ID --json`, or '-' for stdin.",
    )
    gdocs_p.add_argument(
        "--tabs-json",
        default=None,
        help="Optional path to JSON from `gdocs readonly list-tabs DOC_ID --json` or `gdocs readonly info DOC_ID --json` to detect existing '(glowworm)' tabs.",
    )
    gdocs_p.add_argument(
        "--tab",
        default=None,
        help="Tab ID or case-insensitive tab title to select when doc JSON has multiple tabs.",
    )
    gdocs_p.add_argument(
        "--tab-title",
        default=None,
        help="Optional fallback source tab title (from `gdocs readonly list-tabs`) when --doc-json lacks tab metadata.",
    )
    gdocs_p.add_argument(
        "--cuts",
        default=None,
        help="Optional article ID of a Lifted Evidence Cuts ledger to ingest/transport the source into (or base slug with --auto-init).",
    )
    gdocs_p.add_argument(
        "--auto-init",
        action="store_true",
        help="Auto-initialize a fresh ledger from the Google Doc title (or --cuts base slug) and ingest in one command.",
    )
    gdocs_p.add_argument(
        "--voice",
        default="executive",
        choices=["executive", "technical", "blend"],
        help="Base voice profile when using --auto-init (default: executive).",
    )
    gdocs_p.add_argument(
        "--unique",
        action="store_true",
        help="With --auto-init, auto-append a date/counter suffix if the slug already exists.",
    )
    gdocs_p.add_argument(
        "--memory-dir",
        type=Path,
        default=None,
        help="Override ledger directory when using --cuts or --auto-init.",
    )
    gdocs_p.add_argument(
        "--role",
        default="root_draft",
        choices=list(SOURCE_ROLES),
        help="Source role when ingesting a new source into --cuts (default: root_draft).",
    )
    gdocs_p.add_argument(
        "--publisher",
        action="append",
        default=[],
        help="Publisher email or display name to tag as publisher_policy (repeatable).",
    )
    gdocs_p.add_argument(
        "--author",
        action="append",
        default=[],
        help="Author email or display name to tag as author_directive (repeatable).",
    )
    gdocs_p.add_argument(
        "--include-resolved",
        action="store_true",
        help="Include resolved comments in comment_candidates.",
    )
    gdocs_p.add_argument(
        "--out-md",
        type=Path,
        default=None,
        help="Optional path to write the extracted Markdown text.",
    )
    gdocs_p.add_argument("--json", action="store_true", help="Output machine-readable JSON.")


def handle_intake_command(args: argparse.Namespace) -> int:
    """Execute a parsed `glowworm intake ...` command."""
    as_json = bool(getattr(args, "json", False))

    if args.intake_command == "gdocs":
        stdin_inputs = [
            flag
            for flag, val in (
                ("--doc-json", args.doc_json),
                ("--comments-json", args.comments_json),
                ("--tabs-json", args.tabs_json),
            )
            if val == "-"
        ]
        if len(stdin_inputs) > 1:
            return _emit_error(
                as_json,
                "INVALID_ARGUMENTS",
                f"Cannot read multiple inputs ({', '.join(stdin_inputs)}) from stdin ('-').",
            )
        try:
            doc_data = _load_json_input(args.doc_json, "doc JSON")
            comments_data = (
                _load_json_input(args.comments_json, "comments JSON")
                if args.comments_json is not None
                else None
            )
            tabs_data = (
                _load_json_input(args.tabs_json, "tabs JSON")
                if args.tabs_json is not None
                else None
            )
        except IntakeError as exc:
            return _emit_error(as_json, exc.code, exc.message)

        if args.unique and not args.auto_init:
            return _emit_error(
                as_json,
                "INVALID_ARGUMENTS",
                "--unique requires --auto-init.",
            )

        ledger: Optional[CutLedger] = None
        if args.auto_init:
            if isinstance(doc_data, dict):
                raw_title = doc_data.get("title") or doc_data.get("documentId") or "article"
            else:
                raw_title = "article"
            try:
                base_slug = args.cuts if args.cuts else slugify_article_id(str(raw_title))
                resolved_id = (
                    _make_unique_article_id(base_slug, memory_dir=args.memory_dir)
                    if args.unique
                    else base_slug
                )
                target_path = resolve_ledger_path(resolved_id, memory_dir=args.memory_dir)
                if target_path.exists():
                    raise CutValidationError(
                        "LEDGER_EXISTS",
                        f"Ledger already exists for '{resolved_id}' at {target_path}. Pass --unique to auto-suffix.",
                    )
                ledger = CutLedger.new(resolved_id, base_voice=BaseVoiceConfig(voice=args.voice))
            except CutValidationError as exc:
                return _emit_error(as_json, exc.code, exc.message)
        elif args.cuts:
            try:
                ledger = load_ledger(args.cuts, memory_dir=args.memory_dir)
            except CutValidationError as exc:
                return _emit_error(as_json, exc.code, exc.message)

        try:
            result = intake_gdoc(
                doc_data,
                comments_data=comments_data,
                tabs_data=tabs_data,
                tab_selector=args.tab,
                tab_title=args.tab_title,
                publishers=args.publisher,
                authors=args.author,
                include_resolved=args.include_resolved,
                ledger=ledger,
                role=args.role,
            )
        except (IntakeError, CutValidationError) as exc:
            return _emit_error(as_json, exc.code, exc.message)

        saved_ledger_path: Optional[Path] = None
        if ledger is not None:
            try:
                saved_ledger_path = save_ledger(ledger, memory_dir=args.memory_dir)
            except (CutValidationError, OSError) as exc:
                err_code = exc.code if isinstance(exc, CutValidationError) else "LEDGER_SAVE_ERROR"
                err_msg = exc.message if isinstance(exc, CutValidationError) else str(exc)
                return _emit_error(as_json, err_code, err_msg)

        if args.out_md is not None:
            try:
                args.out_md.parent.mkdir(parents=True, exist_ok=True)
                args.out_md.write_text(result.extract.markdown_text, encoding="utf-8")
            except OSError as exc:
                return _emit_error(as_json, "FILE_WRITE_ERROR", f"Failed to write --out-md '{args.out_md}': {exc}")

        if as_json:
            payload = result.to_dict()
            if ledger is not None:
                payload["article_id"] = ledger.article_id
            if saved_ledger_path is not None:
                payload["ledger_path"] = str(saved_ledger_path)
            if args.out_md is not None:
                payload["out_md"] = str(args.out_md)
            print(json.dumps(payload, indent=2))
        else:
            print(
                _format_human_intake(
                    result,
                    out_md=args.out_md,
                    article_id=ledger.article_id if ledger is not None else None,
                    ledger_path=saved_ledger_path,
                )
            )
        return 0

    return _emit_error(as_json, "UNKNOWN_COMMAND", f"Unknown intake subcommand: {args.intake_command}")
