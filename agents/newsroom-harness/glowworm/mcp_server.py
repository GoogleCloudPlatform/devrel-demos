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
"""Zero-dependency Python 3.12+ stdio MCP server for the Glowworm Newsroom MCP App.

Exposes:
- Resource `ui://glowworm/newsroom.html` (`text/html;profile=mcp-app`)
- Model tool `open_newsroom` (renders the inline Newsroom HQ + 3-field intake form in chat)
- App-only tool `stage_intake_file` (`visibility: ["app"]`) for secure local file staging
"""

from __future__ import annotations

import argparse
import base64
import binascii
import importlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Dict, List, Optional, TextIO
from urllib.parse import urlparse
import uuid

from . import newsroom_app as _newsroom_app
from .cuts import CutValidationError
from .memory_compact import compact_memory
from .newsroom import (
    NewsroomError,
    VALID_VOICES,
    collect_newsroom_state,
    format_newsroom_status_text,
)
from .newsroom_app import MCP_APP_MIME_TYPE, MCP_APP_URI


JSONRPC_VERSION = "2.0"
MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "glowworm-newsroom", "version": "2.0.0"}

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603

ALLOWED_INTAKE_EXTENSIONS = frozenset({".md", ".txt", ".docx", ".pdf", ".html"})
ALLOWED_DRAFT_EXTENSIONS = frozenset({".md", ".txt"})
MAX_INTAKE_FILE_BYTES = 5 * 1024 * 1024  # 5 MiB
MAX_DRAFT_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_BASE64_CHARS = ((MAX_INTAKE_FILE_BYTES + 2) // 3) * 4 + 1024
_SAFE_STEM_CHAR_RE = re.compile(r"[^A-Za-z0-9._-]+")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE_OR_CTRL_RE = re.compile(r"[\x00-\x20\x7f]")


def _validate_draft_path(raw_path: Any) -> Path:
    """Validate an optional local Markdown/text draft path for live telemetry inspection."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("'draft_path' must be a non-empty string when provided.")
    trimmed = raw_path.strip()
    if _CONTROL_CHAR_RE.search(trimmed):
        raise ValueError("'draft_path' contains forbidden control characters.")
    candidate = Path(trimmed).expanduser()
    if candidate.is_symlink():
        raise ValueError("Refusing to read symlinked draft_path.")
    if candidate.suffix.lower() not in ALLOWED_DRAFT_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_DRAFT_EXTENSIONS))
        raise ValueError(f"Unsupported draft_path extension '{candidate.suffix or '(none)'}'. Allowed: {allowed}.")
    if not candidate.exists() or not candidate.is_file():
        raise ValueError(f"draft_path does not exist or is not a regular file: {candidate.name}")
    size = candidate.stat().st_size
    if size > MAX_DRAFT_FILE_BYTES:
        raise ValueError(f"draft_path exceeds maximum allowed size ({MAX_DRAFT_FILE_BYTES} bytes).")
    return candidate


def _validate_gdoc_url(raw_url: Any) -> str:
    """Strictly validate an optional HTTPS URL for the Newsroom dashboard button."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError("'gdoc_url' must be a non-empty https:// URL string when provided.")
    trimmed = raw_url.strip()
    if len(trimmed) > 2048 or _WHITESPACE_OR_CTRL_RE.search(trimmed):
        raise ValueError("'gdoc_url' must be a valid https:// URL without spaces or control characters.")
    parsed = urlparse(trimmed)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("'gdoc_url' must use the https:// scheme with a valid host.")
    return trimmed


def _sanitize_intake_filename(raw_filename: Any) -> str:
    """Strictly validate and normalize an uploaded bare filename (rejects paths, traversal, hidden files, bad ext)."""
    if not isinstance(raw_filename, str):
        raise ValueError("filename must be a non-empty string.")
    trimmed = raw_filename.strip()
    if not trimmed:
        raise ValueError("filename must be a non-empty string.")
    if _CONTROL_CHAR_RE.search(trimmed):
        raise ValueError("filename contains forbidden control characters.")
    if "/" in trimmed or "\\" in trimmed or ".." in trimmed:
        raise ValueError("filename must be a bare filename without path separators or traversal segments.")
    if trimmed.startswith("."):
        raise ValueError("Hidden filenames starting with '.' are not allowed.")

    base = os.path.basename(trimmed)
    if base != trimmed or base in (".", ".."):
        raise ValueError("filename must be a bare filename.")

    ext = Path(base).suffix.lower()
    if ext not in ALLOWED_INTAKE_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_INTAKE_EXTENSIONS))
        raise ValueError(f"Unsupported file extension '{ext or '(none)'}'. Allowed: {allowed}.")

    raw_stem = Path(base).stem
    safe_stem = _SAFE_STEM_CHAR_RE.sub("_", raw_stem).strip("._-")
    if not safe_stem:
        safe_stem = "document"
    safe_stem = safe_stem[:100]
    return f"{safe_stem}{ext}"


def stage_intake_file(
    filename: str,
    content_base64: str,
    *,
    data_dir: Path,
) -> Dict[str, Any]:
    """Validate and atomically save an uploaded intake file inside `<data_dir>/intake/`."""
    safe_name = _sanitize_intake_filename(filename)

    if not isinstance(content_base64, str) or not content_base64.strip():
        raise ValueError("content_base64 must be a non-empty base64 string.")
    if len(content_base64) > MAX_BASE64_CHARS * 2:
        raise ValueError(f"Encoded file exceeds maximum allowed size ({MAX_INTAKE_FILE_BYTES} bytes).")
    compact_b64 = re.sub(r"\s+", "", content_base64)
    if len(compact_b64) > MAX_BASE64_CHARS:
        raise ValueError(f"Encoded file exceeds maximum allowed size ({MAX_INTAKE_FILE_BYTES} bytes).")
    try:
        raw_bytes = base64.b64decode(compact_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"Invalid base64 payload: {exc}") from exc

    if len(raw_bytes) > MAX_INTAKE_FILE_BYTES:
        raise ValueError(f"Decoded file exceeds maximum allowed size ({MAX_INTAKE_FILE_BYTES} bytes).")

    resolved_data_dir = Path(data_dir).expanduser().resolve()
    intake_dir = resolved_data_dir / "intake"
    if intake_dir.is_symlink():
        raise ValueError("Refusing to use symlinked intake directory.")
    intake_dir.mkdir(parents=True, exist_ok=True)
    if intake_dir.is_symlink():
        raise ValueError("Refusing to use symlinked intake directory.")
    resolved_intake_dir = intake_dir.resolve()
    if resolved_intake_dir != intake_dir:
        raise ValueError("Refusing to use symlinked intake directory.")
    if os.name == "posix":
        os.chmod(resolved_intake_dir, 0o700)

    unique_name = f"{uuid.uuid4().hex[:12]}-{safe_name}"
    target = (resolved_intake_dir / unique_name).resolve()

    # Defense-in-depth containment check
    try:
        target.relative_to(resolved_intake_dir)
    except ValueError as exc:
        raise ValueError("Refusing to write staged file outside intake directory.") from exc
    if target.parent != resolved_intake_dir:
        raise ValueError("Refusing to write staged file outside intake directory.")

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(target), flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            if os.name == "posix" and hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), 0o600)
            handle.write(raw_bytes)
    except Exception:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "path": str(target),
        "filename": safe_name,
        "bytes": len(raw_bytes),
    }


def _jsonrpc_result(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "error": {"code": code, "message": message}}


def _tool_error(req_id: Any, message: str) -> Dict[str, Any]:
    return _jsonrpc_result(
        req_id,
        {
            "isError": True,
            "content": [{"type": "text", "text": message}],
        },
    )


class GlowwormMcpServer:
    """Line-delimited JSON-RPC 2.0 MCP server for Glowworm Newsroom."""

    def __init__(
        self,
        *,
        data_dir: Path,
        memory_dir: Optional[Path] = None,
        html_override_path: Optional[Path] = None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.memory_dir = Path(memory_dir).expanduser().resolve() if memory_dir is not None else None
        self.html_override_path = html_override_path
        app_file = getattr(_newsroom_app, "__file__", None)
        self._newsroom_app_path: Optional[Path] = Path(app_file) if app_file else None
        self._newsroom_app_mtime_ns: Optional[int] = self._stat_mtime_ns(self._newsroom_app_path)

    @staticmethod
    def _stat_mtime_ns(path: Optional[Path]) -> Optional[int]:
        if path is None:
            return None
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return None

    def _tool_definitions(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "open_newsroom",
                "title": "Open Glowworm Newsroom",
                "description": (
                    "Open or refresh the inline Glowworm Newsroom UI. Call with fresh=true for the "
                    "HQ 3-field intake form, or with article_id (plus optional draft_path and gdoc_url, "
                    "fresh=false) after grading or syncing to display the live pixel-art Press/Critic "
                    "dashboard with verified Trust & Writing scores and a direct Google Doc link."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "article_id": {
                            "type": "string",
                            "description": "Article slug to display live scores and station progress (omit for fresh intake).",
                        },
                        "draft_path": {
                            "type": "string",
                            "description": "Optional local .md/.txt draft path to include live Trust Score, word count, and Burstiness CV.",
                        },
                        "gdoc_url": {
                            "type": "string",
                            "description": "Optional https:// URL to the synced Google Docs tab for a 1-click Open button.",
                        },
                        "voice": {
                            "type": "string",
                            "enum": list(VALID_VOICES),
                            "description": "Optional voice profile override (default: executive).",
                        },
                        "fresh": {
                            "type": "boolean",
                            "description": "Open fresh at HQ intake instead of live article dashboard (default: true when article_id omitted).",
                        },
                    },
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {
                        "resourceUri": MCP_APP_URI,
                    }
                },
            },
            {
                "name": "stage_intake_file",
                "title": "Stage Intake File",
                "description": "App-only tool to safely stage a dragged or selected local document for intake.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "filename": {
                            "type": "string",
                            "description": "Bare filename with allowed extension (.md, .txt, .docx, .pdf, .html).",
                        },
                        "content_base64": {
                            "type": "string",
                            "description": "Base64-encoded file bytes (max 5 MiB decoded).",
                        },
                    },
                    "required": ["filename", "content_base64"],
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {
                        "visibility": ["app"],
                    }
                },
            },
            {
                "name": "compact_memory",
                "title": "Compact Older Projects",
                "description": (
                    "App-only tool to deterministically compact older Glowworm project memory files "
                    "while keeping the current active project untouched."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "exclude_article_id": {
                            "type": "string",
                            "description": "Optional current article slug to keep strictly untouched.",
                        },
                    },
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {
                        "visibility": ["app"],
                    }
                },
            },
        ]

    def _read_app_html(self) -> str:
        if self.html_override_path is not None:
            return self.html_override_path.read_text(encoding="utf-8")
        current_mtime = self._stat_mtime_ns(self._newsroom_app_path)
        if current_mtime is not None and current_mtime != self._newsroom_app_mtime_ns:
            try:
                importlib.invalidate_caches()
                importlib.reload(_newsroom_app)
                self._newsroom_app_mtime_ns = current_mtime
            except Exception as exc:
                sys.stderr.write(f"glowworm-mcp: reload of newsroom_app failed: {exc}\n")
                sys.stderr.flush()
        return _newsroom_app.render_newsroom_mcp_app_html()

    def _handle_open_newsroom(self, req_id: Any, arguments: Dict[str, Any]) -> Dict[str, Any]:
        allowed_keys = {"article_id", "draft_path", "gdoc_url", "voice", "fresh"}
        unknown = sorted(set(arguments.keys()) - allowed_keys)
        if unknown:
            return _tool_error(req_id, f"Unknown open_newsroom argument(s): {', '.join(unknown)}.")

        article_id = arguments.get("article_id")
        if article_id is not None and not isinstance(article_id, str):
            return _tool_error(req_id, "'article_id' must be a string when provided.")

        draft_path_obj: Optional[Path] = None
        if arguments.get("draft_path") is not None:
            try:
                draft_path_obj = _validate_draft_path(arguments.get("draft_path"))
            except (ValueError, OSError) as exc:
                return _tool_error(req_id, str(exc))

        validated_gdoc_url: Optional[str] = None
        if arguments.get("gdoc_url") is not None:
            try:
                validated_gdoc_url = _validate_gdoc_url(arguments.get("gdoc_url"))
            except ValueError as exc:
                return _tool_error(req_id, str(exc))

        voice = arguments.get("voice")
        if voice is not None and (not isinstance(voice, str) or voice not in VALID_VOICES):
            return _tool_error(req_id, f"'voice' must be one of {VALID_VOICES}.")

        fresh_arg = arguments.get("fresh")
        if fresh_arg is not None and not isinstance(fresh_arg, bool):
            return _tool_error(req_id, "'fresh' must be a boolean when provided.")

        fresh = (article_id is None) if fresh_arg is None else fresh_arg
        try:
            state = collect_newsroom_state(
                article_id=article_id,
                draft_path=draft_path_obj,
                voice=voice,
                fresh=fresh,
                gdoc_url=validated_gdoc_url,
                memory_dir=self.memory_dir,
                active_override=True,
                stepped_out_override=False,
            )
        except NewsroomError as exc:
            return _tool_error(req_id, f"{exc.code}: {exc.message}")

        if state.article_id is not None or state.station > 0:
            guidance = (
                "\nUpdated Newsroom dashboard is open inline above — keep your reply to 1-2 sentences max "
                "confirming the doc is updated with a link to check it out. Do NOT add a Key Upgrades section "
                "or repeat the scorecard table."
            )
        else:
            guidance = (
                "\nInteractive 3-field intake form is open inline (auto-attaching selections to the user's next message) — "
                "keep your reply to 1 short sentence inviting the user to fill out the form above and let you know when ready."
            )
        summary_text = format_newsroom_status_text(state) + guidance
        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": summary_text}],
                "structuredContent": state.to_dict(),
            },
        )

    def _handle_stage_intake_file(self, req_id: Any, arguments: Dict[str, Any]) -> Dict[str, Any]:
        allowed_keys = {"filename", "content_base64"}
        unknown = sorted(set(arguments.keys()) - allowed_keys)
        if unknown:
            return _tool_error(req_id, f"Unknown stage_intake_file argument(s): {', '.join(unknown)}.")
        try:
            staged = stage_intake_file(
                arguments.get("filename"),  # type: ignore[arg-type]
                arguments.get("content_base64"),  # type: ignore[arg-type]
                data_dir=self.data_dir,
            )
        except ValueError as exc:
            return _tool_error(req_id, str(exc))
        except OSError as exc:
            return _tool_error(req_id, f"Failed to write staged file: {exc}")

        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": json.dumps(staged)}],
                "structuredContent": staged,
            },
        )

    def _handle_compact_memory(self, req_id: Any, arguments: Dict[str, Any]) -> Dict[str, Any]:
        allowed_keys = {"exclude_article_id"}
        unknown = sorted(set(arguments.keys()) - allowed_keys)
        if unknown:
            return _tool_error(req_id, f"Unknown compact_memory argument(s): {', '.join(unknown)}.")

        raw_exclude = arguments.get("exclude_article_id")
        exclude_ids: Optional[List[str]] = None
        if raw_exclude is not None:
            if not isinstance(raw_exclude, str) or not raw_exclude.strip():
                return _tool_error(req_id, "'exclude_article_id' must be a non-empty string when provided.")
            exclude_ids = [raw_exclude.strip()]

        try:
            res = compact_memory(
                memory_dir=self.memory_dir,
                exclude_article_ids=exclude_ids,
                keep_latest=True,
                dry_run=False,
            )
        except CutValidationError as exc:
            return _tool_error(req_id, f"{exc.code}: {exc.message}")
        except OSError as exc:
            return _tool_error(req_id, f"Failed to compact project memory: {exc}")

        payload = res.to_dict()
        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "structuredContent": payload,
            },
        )

    def handle_message(self, msg: Any) -> Optional[Dict[str, Any]]:
        """Process one decoded JSON-RPC 2.0 message; return response dict or None for notifications."""
        if not isinstance(msg, dict):
            return _jsonrpc_error(None, ERR_INVALID_REQUEST, "JSON-RPC message must be an object.")

        has_id = "id" in msg and msg["id"] is not None
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if not isinstance(method, str) or not method:
            return _jsonrpc_error(req_id, ERR_INVALID_REQUEST, "Missing or invalid 'method'.") if has_id else None

        # Notifications (no id) never receive a response
        if not has_id:
            return None

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "initialize":
            client_proto = params.get("protocolVersion")
            proto = client_proto if isinstance(client_proto, str) and client_proto.strip() else MCP_PROTOCOL_VERSION
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": proto,
                    "capabilities": {
                        "tools": {},
                        "resources": {},
                    },
                    "serverInfo": SERVER_INFO,
                },
            )

        if method == "resources/list":
            return _jsonrpc_result(
                req_id,
                {
                    "resources": [
                        {
                            "uri": MCP_APP_URI,
                            "name": "Glowworm Newsroom Intake App",
                            "description": "Sunlit pixel-art Glowworm Newsroom HQ with 3-field intake form.",
                            "mimeType": MCP_APP_MIME_TYPE,
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                },
            )

        if method == "resources/read":
            uri = params.get("uri")
            if uri != MCP_APP_URI:
                return _jsonrpc_error(req_id, ERR_INVALID_PARAMS, f"Unknown resource URI: {uri!r}")
            try:
                html_text = self._read_app_html()
            except Exception as exc:
                return _jsonrpc_error(req_id, ERR_INTERNAL, f"Failed to render MCP App HTML: {exc}")
            return _jsonrpc_result(
                req_id,
                {
                    "contents": [
                        {
                            "uri": MCP_APP_URI,
                            "mimeType": MCP_APP_MIME_TYPE,
                            "text": html_text,
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                },
            )

        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": self._tool_definitions()})

        if method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments")
            if tool_args is None:
                tool_args = {}
            if not isinstance(tool_name, str) or not isinstance(tool_args, dict):
                return _jsonrpc_error(req_id, ERR_INVALID_PARAMS, "tools/call requires string 'name' and object 'arguments'.")
            if tool_name == "open_newsroom":
                return self._handle_open_newsroom(req_id, tool_args)
            if tool_name == "stage_intake_file":
                return self._handle_stage_intake_file(req_id, tool_args)
            if tool_name == "compact_memory":
                return self._handle_compact_memory(req_id, tool_args)
            return _jsonrpc_error(req_id, ERR_INVALID_PARAMS, f"Unknown tool: {tool_name}")

        return _jsonrpc_error(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

    def serve_stdio(self, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
        """Read line-delimited JSON-RPC requests from stdin and write responses to stdout."""
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = _jsonrpc_error(None, ERR_PARSE, f"Parse error: {exc}")
                stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                stdout.flush()
                continue

            try:
                resp = self.handle_message(msg)
            except Exception as exc:
                req_id = msg.get("id") if isinstance(msg, dict) else None
                resp = _jsonrpc_error(req_id, ERR_INTERNAL, f"Internal error: {exc}") if req_id is not None else None

            if resp is not None:
                stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                stdout.flush()
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Glowworm Newsroom zero-dependency stdio MCP App server.")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Persistent directory for staged intake files (defaults to PLUGIN_DATA or temp dir).",
    )
    parser.add_argument(
        "--memory-dir",
        type=Path,
        default=None,
        help="Optional override for Glowworm ledger/critic memory directory.",
    )
    parser.add_argument(
        "--html-file",
        type=Path,
        default=None,
        help="Optional local HTML override for UI iteration (or set GLOWWORM_APP_HTML).",
    )
    args = parser.parse_args(argv)

    env_data = os.environ.get("PLUGIN_DATA", "").strip()
    default_tmp_name = f"glowworm_mcp_data_{os.getuid()}" if hasattr(os, "getuid") else "glowworm_mcp_data"
    data_dir = args.data_dir or (Path(env_data) if env_data else Path(tempfile.gettempdir()) / default_tmp_name)

    env_html = os.environ.get("GLOWWORM_APP_HTML", "").strip()
    html_override = args.html_file or (Path(env_html) if env_html else None)

    server = GlowwormMcpServer(
        data_dir=data_dir,
        memory_dir=args.memory_dir,
        html_override_path=html_override,
    )
    return server.serve_stdio()


if __name__ == "__main__":
    sys.exit(main())
