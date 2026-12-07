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
"""CLI subcommands for deterministic Glowworm exports (`glowworm export gdocs-batch ...`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Dict

from .export_gdocs import detect_zero_pt_spacing, markdown_to_gdocs_batch


def register_export_subparser(subparsers: Any) -> None:
    """Register `glowworm export <subcommand>` onto the main CLI parser."""
    exp_p = subparsers.add_parser(
        "export",
        help="Export Glowworm Markdown drafts to downstream publishing formats.",
    )
    exp_sub = exp_p.add_subparsers(dest="export_command", required=True)

    p_gb = exp_sub.add_parser(
        "gdocs-batch",
        help="Convert a Markdown draft into a `gdocs mutate batch` JSON operations array.",
    )
    p_gb.add_argument("file", type=Path, help="Path to the Markdown draft file.")
    p_gb.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Write batch JSON array to this file (prints raw JSON array to stdout when omitted).",
    )
    p_gb.add_argument(
        "--doc-json",
        type=Path,
        default=None,
        help="Optional `gdocs readonly read --json` dump to auto-detect 0 PT NORMAL_TEXT spacing.",
    )
    spacer_grp = p_gb.add_mutually_exclusive_group()
    spacer_grp.add_argument(
        "--spacer-paragraphs",
        action="store_true",
        help="Force blank NORMAL_TEXT spacer paragraphs between body blocks.",
    )
    spacer_grp.add_argument(
        "--no-spacer-paragraphs",
        action="store_true",
        help="Omit blank NORMAL_TEXT spacer paragraphs between body blocks.",
    )
    p_gb.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable summary JSON (when --out is set).",
    )


def _emit_error(as_json: bool, code: str, message: str) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error_code": code, "message": message}, indent=2))
    else:
        print(f"Error: {message}", file=sys.stderr)
    return 2


def handle_export_command(args: argparse.Namespace) -> int:
    """Execute `glowworm export ...` and return process exit code (0 or 2)."""
    if args.export_command != "gdocs-batch":
        return _emit_error(bool(getattr(args, "json", False)), "UNKNOWN_COMMAND", f"Unknown export command: {args.export_command}")

    as_json = bool(getattr(args, "json", False))
    draft_path: Path = args.file
    if not draft_path.exists():
        return _emit_error(as_json, "FILE_NOT_FOUND", f"Draft file not found: {draft_path}")

    try:
        md_text = draft_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return _emit_error(as_json, "FILE_READ_ERROR", f"Failed to read draft '{draft_path}': {exc}")

    # Determine spacer paragraph behavior: explicit flag > --doc-json auto-detect > True default
    if args.spacer_paragraphs:
        use_spacers = True
    elif args.no_spacer_paragraphs:
        use_spacers = False
    elif args.doc_json is not None:
        if not args.doc_json.exists():
            return _emit_error(as_json, "DOC_JSON_NOT_FOUND", f"Doc JSON not found: {args.doc_json}")
        try:
            doc_data = json.loads(args.doc_json.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _emit_error(as_json, "INVALID_DOC_JSON", f"Failed to parse doc JSON '{args.doc_json}': {exc}")
        use_spacers = detect_zero_pt_spacing(doc_data)
    else:
        use_spacers = True

    ops = markdown_to_gdocs_batch(md_text, spacer_paragraphs=use_spacers)
    serialized = json.dumps(ops, indent=2, ensure_ascii=False) + "\n"

    if args.out is not None:
        try:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(serialized, encoding="utf-8")
        except OSError as exc:
            return _emit_error(as_json, "WRITE_ERROR", f"Failed to write batch file '{args.out}': {exc}")

        counts: Dict[str, int] = {}
        for op in ops:
            key = str(op.get("op", "unknown"))
            counts[key] = counts.get(key, 0) + 1
        summary = {
            "ok": True,
            "out_path": str(args.out),
            "op_count": len(ops),
            "spacer_paragraphs": use_spacers,
            "counts": counts,
        }
        if as_json:
            print(json.dumps(summary, indent=2))
        else:
            print(
                f"Exported {len(ops)} gdocs batch op(s) to {args.out} "
                f"(spacer_paragraphs={use_spacers})"
            )
        return 0

    print(serialized, end="")
    return 0
