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
"""CLI subcommands for the Glowworm Newsroom virtual workshop (`glowworm newsroom`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Dict

from .newsroom import (
    NewsroomError,
    VALID_VOICES,
    collect_newsroom_state,
    enter_newsroom,
    format_newsroom_status_text,
    leave_newsroom,
)


def _emit_error(as_json: bool, code: str, message: str) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error_code": code, "message": message}, indent=2))
    else:
        print(f"Error: {message}", file=sys.stderr)
    return 2


def _add_common_args(parser: argparse.ArgumentParser, *, include_out: bool, include_draft: bool) -> None:
    parser.add_argument("--article", type=str, default=None, help="Article ID slug for ledger and critic telemetry.")
    if include_draft:
        parser.add_argument("--draft", type=Path, default=None, help="Optional Markdown draft to verify live.")
        parser.add_argument(
            "--station",
            type=int,
            default=None,
            choices=[0, 1, 2, 3, 4, 5],
            help="Explicitly open on station 0 (HQ) through 5 (Press).",
        )
    parser.add_argument(
        "--voice",
        type=str,
        default=None,
        choices=list(VALID_VOICES),
        help="Newsroom voice beat: executive, technical, or blend.",
    )
    parser.add_argument(
        "--memory-dir",
        type=Path,
        default=None,
        help="Override memory directory (defaults to GLOWWORM_MEMORY_DIR or <repo>/memory).",
    )
    rules_group = parser.add_mutually_exclusive_group()
    rules_group.add_argument(
        "--office-rules",
        type=Path,
        default=None,
        help="Path to declarative office_rules.json registry (defaults to rules/office_rules.json).",
    )
    rules_group.add_argument(
        "--no-office-rules",
        action="store_true",
        help="Skip reading promoted rules from rules/office_rules.json.",
    )
    if include_out:
        parser.add_argument(
            "--out",
            type=Path,
            default=None,
            help="Output HTML file path for Antigravity <agent-embed> rendering.",
        )
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON.")


def register_newsroom_subparser(subparsers: argparse._SubParsersAction) -> None:
    nr = subparsers.add_parser(
        "newsroom",
        help="Enter, inspect, or leave the Glowworm Newsroom virtual workshop.",
    )
    nr_sub = nr.add_subparsers(dest="newsroom_command", required=True)

    enter_p = nr_sub.add_parser("enter", help="Enter the Glowworm Newsroom and render live pixel-art UI.")
    _add_common_args(enter_p, include_out=True, include_draft=True)
    enter_p.add_argument(
        "--fresh",
        action="store_true",
        help="Start a fresh HQ session without resuming the previous article (saved ledgers stay untouched).",
    )

    leave_p = nr_sub.add_parser("leave", help="Step out of the Glowworm Newsroom cleanly (ledgers preserved).")
    _add_common_args(leave_p, include_out=True, include_draft=False)

    status_p = nr_sub.add_parser("status", help="Inspect current Glowworm Newsroom workshop status without mutating session.")
    _add_common_args(status_p, include_out=False, include_draft=True)


def handle_newsroom_command(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "json", False))
    use_default_rules = not bool(getattr(args, "no_office_rules", False))
    office_rules_path = getattr(args, "office_rules", None)

    try:
        if args.newsroom_command == "enter":
            state, html_path = enter_newsroom(
                article_id=args.article,
                draft_path=args.draft,
                voice=args.voice,
                station=args.station,
                fresh=bool(getattr(args, "fresh", False)),
                memory_dir=args.memory_dir,
                out_path=args.out,
                office_rules_path=office_rules_path,
                use_default_office_rules=use_default_rules,
            )
            payload: Dict[str, Any] = {
                "ok": True,
                "action": "enter",
                "html_path": str(html_path),
                "state": state.to_dict(),
            }
            if as_json:
                print(json.dumps(payload, indent=2))
            else:
                print(format_newsroom_status_text(state, html_path=html_path))
            return 0

        if args.newsroom_command == "leave":
            state, html_path = leave_newsroom(
                article_id=args.article,
                voice=args.voice,
                memory_dir=args.memory_dir,
                out_path=args.out,
                office_rules_path=office_rules_path,
                use_default_office_rules=use_default_rules,
            )
            payload = {
                "ok": True,
                "action": "leave",
                "html_path": str(html_path),
                "state": state.to_dict(),
            }
            if as_json:
                print(json.dumps(payload, indent=2))
            else:
                print(format_newsroom_status_text(state, html_path=html_path))
            return 0

        if args.newsroom_command == "status":
            state = collect_newsroom_state(
                article_id=args.article,
                draft_path=args.draft,
                voice=args.voice,
                station=args.station,
                memory_dir=args.memory_dir,
                office_rules_path=office_rules_path,
                use_default_office_rules=use_default_rules,
            )
            payload = {
                "ok": True,
                "action": "status",
                "state": state.to_dict(),
            }
            if as_json:
                print(json.dumps(payload, indent=2))
            else:
                print(format_newsroom_status_text(state))
            return 0

    except NewsroomError as exc:
        return _emit_error(as_json, exc.code, exc.message)

    return _emit_error(as_json, "UNKNOWN_COMMAND", f"Unknown newsroom subcommand: {args.newsroom_command}")
