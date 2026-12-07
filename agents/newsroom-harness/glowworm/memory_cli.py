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
"""CLI subcommands for Glowworm Newsroom memory housekeeping (`glowworm memory ...`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .cuts import CutValidationError
from .memory_compact import MemoryCompactResult, compact_memory


def _emit_error(as_json: bool, error_code: str, message: str, exit_code: int = 2) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error_code": error_code, "message": message}, indent=2))
    else:
        print(f"Error [{error_code}]: {message}", file=sys.stderr)
    return exit_code


def _format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _format_human_compact(result: MemoryCompactResult) -> str:
    prefix = "[DRY RUN] " if result.dry_run else ""
    if result.already_clean:
        lines = [f"{prefix}Glowworm Memory Compact — already tidy ({result.memory_dir})."]
    else:
        lines = [
            (
                f"{prefix}Glowworm Memory Compact — cleaned {result.compacted_projects} older project(s) "
                f"({result.compacted_files} file(s)), saved {_format_bytes(result.bytes_saved)}."
            ),
            f"  Compacted: {', '.join(result.compacted_article_ids)}",
        ]
    if result.protected_article_ids:
        lines.append(f"  Protected (untouched): {', '.join(result.protected_article_ids)}")
    for w in result.warnings:
        lines.append(f"  Warning: {w}")
    return "\n".join(lines)


def register_memory_subparser(subparsers: Any) -> None:
    """Register `glowworm memory <subcommand>` onto the main CLI parser."""
    mem_p = subparsers.add_parser(
        "memory",
        help="Inspect and compact older Glowworm project memory files safely.",
    )
    mem_sub = mem_p.add_subparsers(dest="memory_command", required=True)

    compact_p = mem_sub.add_parser(
        "compact",
        help="Deterministically compact older project ledgers and critic histories while protecting current work.",
    )
    compact_p.add_argument(
        "--memory-dir",
        type=Path,
        default=None,
        help="Override Glowworm memory directory (defaults to GLOWWORM_MEMORY_DIR or <repo>/memory).",
    )
    compact_p.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Article ID to keep untouched (repeatable; active session & latest project are protected by default).",
    )
    compact_p.add_argument(
        "--include-latest",
        action="store_true",
        help="Also compact the most recently modified project unless explicitly excluded or active in session.",
    )
    compact_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview savings without modifying any files on disk.",
    )
    compact_p.add_argument("--json", action="store_true", help="Output machine-readable JSON.")


def handle_memory_command(args: argparse.Namespace) -> int:
    """Execute a parsed `glowworm memory ...` command."""
    as_json = bool(getattr(args, "json", False))
    if args.memory_command == "compact":
        try:
            result = compact_memory(
                memory_dir=args.memory_dir,
                exclude_article_ids=args.exclude,
                keep_latest=not bool(args.include_latest),
                dry_run=bool(args.dry_run),
            )
        except CutValidationError as exc:
            return _emit_error(as_json, exc.code, exc.message)
        except OSError as exc:
            return _emit_error(as_json, "MEMORY_COMPACT_ERROR", str(exc))

        if as_json:
            print(json.dumps(result.to_dict(), indent=2))
        else:
            print(_format_human_compact(result))
        return 0

    return _emit_error(as_json, "UNKNOWN_COMMAND", f"Unknown memory subcommand: {args.memory_command}")
