#!/usr/bin/env python3
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Zero-dependency Python 3.10+ stdio JSON-RPC 2.0 MCP server for Flash Design Grid."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import pathlib
import re
import shutil
import sys
import threading
import time
from typing import Any, TextIO

try:
    from . import grid_server
    from .mcp_app_html import MCP_APP_MIME_TYPE, MCP_APP_URI, render_mcp_app_html
except ImportError:
    _SCRIPTS_DIR = str(pathlib.Path(__file__).resolve().parent)
    if _SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, _SCRIPTS_DIR)
    import grid_server
    from mcp_app_html import MCP_APP_MIME_TYPE, MCP_APP_URI, render_mcp_app_html

JSONRPC_VERSION = "2.0"
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "flash-design-grid", "version": "1.0.0"}

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "error": {"code": code, "message": message}}


def _tool_ok(
    text: str,
    structured: dict[str, Any],
) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
    }


def _tool_err(message: str) -> dict[str, Any]:
    return {
        "isError": True,
        "content": [{"type": "text", "text": message}],
    }


def _atomic_write_json(path: pathlib.Path, data: dict[str, Any]) -> None:
    grid_server._atomic_write_json(path, data)


def _sniff_markup_artifact_type(raw_content: str) -> str | None:
    cleaned, _ = grid_server._strip_code_fences(raw_content or "")
    head = re.sub(r"^\s*(?:<!--.*?-->\s*)+", "", cleaned.lstrip("\ufeff"), flags=re.DOTALL).lstrip().lower()
    if (
        re.match(r"^<svg(?:[\s/>]|$)", head)
        or re.match(r"^<!doctype\s+svg\b", head)
        or (head.startswith("<?xml") and re.search(r"<svg(?:[\s/>]|$)", head))
    ):
        return "svg"
    if re.match(r"^<!doctype\s+html\b", head) or re.match(
        r"^<(?:html|head|body|style|script|div|main|section|article|header|footer|nav|aside|h[1-6]|p|form|table|ul|ol|span)(?:[\s/>]|$)",
        head,
    ):
        return "html"
    return None


def _atomic_write_text(path: pathlib.Path, content: str) -> None:
    grid_server._atomic_write_text(path, content)


class FlashDesignGridMcpServer:
    """Line-delimited JSON-RPC 2.0 MCP server managing StudioSheetServer and workspace cells."""

    def __init__(
        self,
        workspace_dir: pathlib.Path,
        host: str = "127.0.0.1",
        port: int = 8970,
        default_count: int = 16,
        enable_live_runner: bool = False,
        public_host: str = "",
    ) -> None:
        self.workspace_dir = pathlib.Path(workspace_dir).expanduser().resolve()
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.host = host
        self.preferred_port = int(port)
        self.default_count = max(1, min(16, int(default_count)))
        self.enable_live_runner = bool(enable_live_runner)
        self.public_host = str(public_host or "").strip()
        self._server: grid_server.StudioSheetServer | None = None
        self._server_lock = threading.Lock()
        self._closed = False
        self._reply_lock = threading.Lock()
        self._ack_reply_counts: dict[str, int] = {}

    def _carry_over_ack_reply_count(self, legacy_id: str | None) -> None:
        if not legacy_id:
            return
        with self._reply_lock:
            if "default" in self._ack_reply_counts and legacy_id not in self._ack_reply_counts:
                self._ack_reply_counts[legacy_id] = self._ack_reply_counts.pop("default", 0)

    def _sync_projects_locked(self, srv: grid_server.StudioSheetServer) -> str | None:
        """Unconditionally sync project index under _project_lock + projects_file_lock and rekey ack counts."""
        _changed, legacy_id = srv.sync_projects_from_disk_locked()
        self._carry_over_ack_reply_count(legacy_id)
        return legacy_id

    def ensure_server(self) -> grid_server.StudioSheetServer:
        with self._server_lock:
            if self._closed:
                raise RuntimeError("FlashDesignGridMcpServer is shut down")
            if self._server is None:
                srv = grid_server.StudioSheetServer(
                    watch_dir=self.workspace_dir,
                    host=self.host,
                    port=self.preferred_port,
                    default_count=self.default_count,
                    enable_live_runner=self.enable_live_runner,
                    public_host=self.public_host,
                )
                srv.start()
                self._server = srv
            return self._server

    def shutdown(self) -> None:
        with self._server_lock:
            self._closed = True
            srv = self._server
            self._server = None
        if srv is not None:
            srv.stop()

    def _read_all_replies(self, project_dir: pathlib.Path | None = None) -> list[dict[str, Any]]:
        target_dir = project_dir if project_dir is not None else self.ensure_server().watch_dir
        path = target_dir / "replies.jsonl"
        if not path.is_file():
            return []
        out: list[dict[str, Any]] = []
        for raw_ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    out.append(obj)
            except Exception:
                continue
        return out

    def _pending_replies(
        self,
        mark_read: bool = False,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        srv = self.ensure_server()
        state = self._full_state(project_id=project_id)
        pid = str(state.get("project_id") or srv.active_project_id)
        pdir = pathlib.Path(state["watch_dir"])
        all_replies = self._read_all_replies(pdir)
        with self._reply_lock:
            ack_cnt = int(self._ack_reply_counts.get(pid, 0))
            if ack_cnt > len(all_replies):
                ack_cnt = 0
                self._ack_reply_counts[pid] = 0
            pending = all_replies[ack_cnt:]
            if mark_read:
                self._ack_reply_counts[pid] = len(all_replies)
        enriched: list[dict[str, Any]] = []
        for rep in pending:
            item = dict(rep)
            item["plan"] = grid_server.resolve_reply_plan(rep, state, default_count=self.default_count)
            enriched.append(item)
        return enriched

    def _full_state(self, project_id: str | None = None) -> dict[str, Any]:
        srv = self.ensure_server()
        st = srv.current_state(project_id=project_id)
        self._carry_over_ack_reply_count(srv._legacy_default_id or None)
        st["live_url"] = srv.public_base_url
        pid = str(st.get("project_id") or srv.active_project_id)
        all_replies = self._read_all_replies(pathlib.Path(st["watch_dir"]))
        with self._reply_lock:
            ack_cnt = int(self._ack_reply_counts.get(pid, 0))
            if ack_cnt > len(all_replies):
                ack_cnt = 0
                self._ack_reply_counts[pid] = 0
            st["pending_replies_count"] = max(0, len(all_replies) - ack_cnt)
        return st

    def _tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "open_design_grid",
                "title": "Flash Design Grid",
                "description": (
                    "Start or connect to the local Studio Sheet server and open the interactive "
                    "Flash Design Grid MCP App side pane with live HTML5/SVG visual card previews."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string", "description": "Optional topic title for the grid."},
                        "count": {"type": "integer", "minimum": 1, "maximum": 16, "description": "Optional slot count (1-16)."},
                        "project_id": {"type": "string", "description": "Optional project ID to switch active view to."},
                    },
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {"resourceUri": MCP_APP_URI},
                    "com.google.antigravity/ui": {
                        "entrypoints": [
                            {
                                "type": "aux_pane",
                                "title": "Flash Design Grid",
                                "tabKey": "resourceUri",
                            },
                        ]
                    },
                },
            },
            {
                "name": "get_grid_state",
                "title": "Get Grid State",
                "description": "Return the current Studio Sheet state, cells, kept keys, worker status, pending web UI replies, saved projects, and live URL.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "project_id": {"type": "string", "description": "Optional project ID to inspect without switching active project."},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "stage_generation",
                "title": "Stage Generation",
                "description": (
                    "Mark target slots (e.g. 1A..1D) as spinning immediately and return watch_dir plus "
                    "per-slot target_paths so parallel subagents can write each <watch_dir>/<KEY>.html or "
                    "<watch_dir>/<KEY>.svg directly. Automatically creates and activates a new project "
                    "for a fresh gen=1 run when the active grid is already populated."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string", "description": "Design prompt topic."},
                        "count": {"type": "integer", "minimum": 1, "maximum": 16, "description": "Number of variations (1-16)."},
                        "gen": {"type": "integer", "minimum": 1, "maximum": 99, "description": "Generation number (default 1, or inferred from targets[0] when targets are given)."},
                        "parent_gen": {"type": "integer", "minimum": 1, "maximum": 99, "description": "Optional parent generation number."},
                        "artifact_type": {"type": "string", "enum": ["html", "svg"], "description": "Artifact type (html or svg)."},
                        "targets": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional explicit target cell keys (e.g. ['1A', '1B']).",
                        },
                        "project_id": {"type": "string", "description": "Optional existing project ID to target."},
                        "new_project": {"type": "boolean", "description": "Force creating a new project (gen=1) or staying in active project (false)."},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "stage_keep_and_regenerate",
                "title": "Stage Keep and Regenerate",
                "description": (
                    "Non-destructively spawn the next generation (Gen N+1) keeping keep_keys untouched "
                    "in their original slot letters (e.g. keep 1A, 1B -> creates Gen 2 carrying 1A, 1B "
                    "with quiet slate Kept badges and new targets 2C, 2D while leaving Gen 1 completely untouched "
                    "on disk). Works across generations (e.g. keep 1A, 2D -> Gen 3 with 3B, 3C). "
                    "Returns project_id, watch_dir, target_paths, target_keys/targets, slots, generation, "
                    "parent_gen, path, and HTML/SVG excerpts of kept cells."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "keep_keys": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Cell keys to keep untouched (e.g. ['1A', '2B']).",
                        },
                        "instruction": {"type": "string", "description": "User keep-and-regenerate instruction."},
                        "gen": {"type": "integer", "minimum": 1, "maximum": 99, "description": "Optional active generation (default latest)."},
                        "parent_gen": {"type": "integer", "minimum": 1, "maximum": 99, "description": "Optional explicit parent generation to branch from."},
                        "count": {"type": "integer", "minimum": 1, "maximum": 16, "description": "Optional slot count (1-16)."},
                        "project_id": {"type": "string", "description": "Optional existing project ID to operate in."},
                    },
                    "required": ["keep_keys"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "write_design_cell",
                "title": "Write Design Cell",
                "description": (
                    "Atomically write HTML or SVG markup for a cell key (e.g. 1A, 2C, 3B), update grid_manifest.json, "
                    "clear that cell's spinner in live worker telemetry, and trigger SSE browser refresh."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "cell_key": {"type": "string", "description": "Target cell key (e.g. 1A, 1C, 2B)."},
                        "content": {"type": "string", "description": "Complete HTML5 or SVG document."},
                        "artifact_type": {
                            "type": "string",
                            "enum": ["html", "svg"],
                            "description": "Artifact type (html or svg; when omitted, inherits project manifest artifact_type or infers svg from markup, else html).",
                        },
                        "name": {"type": "string", "description": "Concise visual style name for the card."},
                        "accent": {"type": "string", "description": "Optional hex accent color (e.g. #3fb950)."},
                        "lineage": {"type": "string", "description": "Optional lineage note (e.g. inspired by 1A, 2B)."},
                        "parent": {"type": "string", "description": "Optional parent cell key."},
                        "project_id": {"type": "string", "description": "Optional target project ID."},
                    },
                    "required": ["cell_key", "content"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_pending_replies",
                "title": "Get Pending Replies",
                "description": "Return unacknowledged user replies submitted in the standalone browser tab with resolved keep/target plans.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "mark_read": {"type": "boolean", "description": "Acknowledge returned replies (default true)."},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "wait_for_grid_feedback",
                "title": "Wait For Grid Feedback",
                "description": "Poll up to timeout_seconds for the next user reply from the browser Studio Sheet and return it with resolved keep/target plan.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 120, "description": "Max seconds to wait (default 30, max 120)."},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "reset_grid",
                "title": "Reset Grid",
                "description": (
                    "Clear all generated cell files, manifest, replies, and worker telemetry for only "
                    "the active (or specified project_id) project, leaving saved sibling projects untouched. "
                    "For a fresh topic, stage_generation automatically creates a new project."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string", "description": "Optional new topic title."},
                        "count": {"type": "integer", "minimum": 1, "maximum": 16, "description": "Optional default slot count (1-16)."},
                        "project_id": {"type": "string", "description": "Optional project ID to reset (defaults to active project)."},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "app_submit_reply",
                "title": "App Submit Reply",
                "description": "App-only tool invoked by the MCP App UI to stage instant spinners and persist a reply before sending ui/message.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "message": {"type": "string"},
                        "gen": {"type": "integer", "minimum": 1, "maximum": 99},
                        "parent_gen": {"type": "integer", "minimum": 1, "maximum": 99},
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "project_id": {"type": "string"},
                    },
                    "required": ["message"],
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {"visibility": ["app"]},
                },
            },
            {
                "name": "app_get_previews",
                "title": "App Get Previews",
                "description": (
                    "App-only tool invoked by the MCP App UI to poll live grid state and fetch "
                    "rendered HTML5/SVG preview markup for changed cells, supporting wait_ms long-polling "
                    "so newly written files wake the UI right away."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "gen": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 99,
                            "description": "Optional generation number to return previews for.",
                        },
                        "known_mtimes": {
                            "type": "object",
                            "additionalProperties": {"type": "string"},
                            "description": "Map of cell key to cached preview token returned by preview_mtimes.",
                        },
                        "wait_ms": {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": 5000,
                            "description": "Optional long-poll wait in milliseconds (0 = return immediately; up to 5000).",
                        },
                        "since_version": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Optional state_version from the previous app_get_previews response.",
                        },
                        "project_id": {
                            "type": "string",
                            "description": "Optional client active project_id for mismatch detection.",
                        },
                    },
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {"visibility": ["app"]},
                },
            },
            {
                "name": "app_switch_project",
                "title": "App Switch Project",
                "description": "App-only tool invoked by the MCP App header switcher to switch projects or start a new blank project with 1-RTT previews.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "project_id": {"type": "string", "description": "Target project ID when action is 'switch'."},
                        "action": {"type": "string", "enum": ["switch", "new", "create"], "description": "Switch to an existing project or create a new blank project."},
                        "topic": {"type": "string", "description": "Optional topic title for a newly created project."},
                        "known_mtimes": {
                            "type": "object",
                            "additionalProperties": {"type": "string"},
                            "description": "Optional map of currently cached client preview tokens.",
                        },
                    },
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {"visibility": ["app"]},
                },
            },
        ]

    def _resource_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "uri": MCP_APP_URI,
                "name": "Flash Design Grid Studio App",
                "description": "Interactive Studio Sheet MCP App for comparing, keeping, and regenerating design directions.",
                "mimeType": MCP_APP_MIME_TYPE,
                "_meta": {"ui": {"prefersBorder": False}},
            }
        ]

    def _handle_open_design_grid(self, args: dict[str, Any]) -> dict[str, Any]:
        srv = self.ensure_server()
        topic = str(args.get("topic") or "").strip()
        count = args.get("count")
        raw_pid_val = args.get("project_id")
        has_raw_pid = raw_pid_val is not None and raw_pid_val != ""
        switched = False
        mutated = False
        target_pid = "default"

        with srv._project_lock:
            with grid_server.projects_file_lock(srv.workspace_root):
                self._sync_projects_locked(srv)
                if has_raw_pid:
                    try:
                        target_pid, _pdir = srv.switch_project_locked(raw_pid_val)
                    except (ValueError, KeyError) as exc:
                        return _tool_err(str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc))
                    switched = True
                else:
                    target_pid = srv.active_project_id
                    if topic or count is not None:
                        active_wr = srv._peek_worker_status(target_pid)
                        if not grid_server.is_project_populated(srv.watch_dir, active_wr):
                            manifest_path = srv.watch_dir / "grid_manifest.json"
                            with grid_server.manifest_file_lock(srv.watch_dir):
                                manifest = grid_server._read_manifest(srv.watch_dir)
                                if topic:
                                    manifest["topic"] = topic
                                if count is not None:
                                    clamped = max(1, min(16, int(count)))
                                    manifest["count"] = clamped
                                    srv.default_count = clamped
                                _atomic_write_json(manifest_path, manifest)
                            if topic:
                                srv.touch_project_metadata_locked(
                                    target_pid,
                                    topic=topic,
                                    bump_updated_at=False,
                                )
                            mutated = True

        if switched:
            srv._broadcast_state()
            srv._broadcast_workers(srv.current_worker_status(broadcast=False))
        elif mutated:
            srv._broadcast_state()

        state = self._full_state(project_id=target_pid)
        summary = (
            f"Opened Flash Design Grid side pane "
            f"(project_id: {state['project_id']}, topic: {state['topic']}, "
            f"ready cells: {state['existing_ready_count']}, project_dir: {state['watch_dir']}). "
            f"Keep desktop users inside the interactive side pane. "
            f"Optional CLI-only browser URL: {state['live_url']}."
        )
        return _tool_ok(summary, state)

    def _handle_get_grid_state(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_pid_val = (args or {}).get("project_id")
        target_pid = raw_pid_val if (raw_pid_val is not None and raw_pid_val != "") else None
        try:
            state = self._full_state(project_id=target_pid)
        except (ValueError, KeyError) as exc:
            return _tool_err(str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc))
        state["pending_replies"] = self._pending_replies(mark_read=False, project_id=target_pid)
        summary = (
            f"Grid at {state['live_url']} (project {state['project_id']}): "
            f"{state['existing_ready_count']} ready cells, "
            f"kept={state.get('kept_keys', [])}, phase={state['worker_run'].get('phase')}."
        )
        projects_list = state.get("projects") or []
        if projects_list:
            proj_lines = [
                f"- {proj['id']}{' [active]' if proj.get('active') else ''}: {proj.get('topic')} "
                f"({proj.get('gen_count')}g, {proj.get('ready_count')}/{proj.get('slot_count')} ready, {proj.get('status')})"
                for proj in projects_list
            ]
            summary += "\nProjects:\n" + "\n".join(proj_lines)
        return _tool_ok(summary, state)

    def _handle_stage_generation(self, args: dict[str, Any]) -> dict[str, Any]:
        srv = self.ensure_server()
        raw_topic = args.get("topic")
        has_raw_topic = raw_topic is not None and str(raw_topic).strip() != ""
        clean_raw_topic = str(raw_topic).strip() if has_raw_topic else ""

        raw_gen = args.get("gen")
        has_raw_gen = raw_gen is not None and str(raw_gen).strip() != ""

        raw_art = args.get("artifact_type")
        raw_art_norm = str(raw_art).strip().lower() if raw_art is not None and str(raw_art).strip() != "" else ""
        has_raw_art = raw_art_norm in ("html", "svg")

        raw_targets = args.get("targets")
        explicit_targets = False
        targets: list[str] = []
        if isinstance(raw_targets, list) and len(raw_targets) > 0:
            targets = [
                str(k).strip().lstrip("@").upper()
                for k in raw_targets
                if grid_server.parse_cell_key(k)
            ]
            if not targets:
                return _tool_err("targets must contain at least one valid cell key (e.g. 1A, 1B).")
            explicit_targets = True

        if has_raw_gen:
            gen = max(1, min(grid_server.MAX_GEN, int(raw_gen)))
        elif explicit_targets:
            parsed_first = grid_server.parse_cell_key(targets[0])
            gen = max(1, min(grid_server.MAX_GEN, parsed_first[0] if parsed_first else 1))
        else:
            gen = 1

        raw_pid_val = args.get("project_id")
        has_raw_pid = raw_pid_val is not None and raw_pid_val != ""
        raw_new = args.get("new_project")
        if has_raw_pid and raw_new is True:
            return _tool_err("Cannot pass both project_id and new_project=true.")
        if raw_new is True and gen != 1:
            return _tool_err("new_project=true requires gen=1.")

        raw_parent = args.get("parent_gen")
        explicit_parent: int | None = None
        if raw_parent is not None and str(raw_parent).strip() != "":
            pg_int = int(raw_parent)
            if 1 <= pg_int < gen:
                explicit_parent = pg_int

        if explicit_targets:
            count = len(targets)
        else:
            count = max(1, min(16, int(args.get("count") or srv.default_count or 16)))
            targets = [f"{gen}{grid_server.ALL_LETTERS[i]}" for i in range(count)]

        new_proj_topic = clean_raw_topic or "Parallel Design Exploration"
        new_proj_art = raw_art_norm if has_raw_art else "html"
        created_new = False
        was_populated = False

        with srv._project_lock:
            with grid_server.projects_file_lock(srv.workspace_root):
                self._sync_projects_locked(srv)
                wr = srv._peek_worker_status(srv.active_project_id) or {}
                pending_g1_handoff = bool(
                    wr.get("staged_handoff")
                    and wr.get("mode") in ("generate", "regenerate_all")
                    and wr.get("phase") == "working"
                    and bool(wr.get("targets"))
                    and all((grid_server.parse_cell_key(k) or (0, ""))[0] == 1 for k in (wr.get("targets") or []))
                )
                if has_raw_pid:
                    try:
                        target_pid, project_dir = srv.switch_project_locked(raw_pid_val)
                    except (ValueError, KeyError) as exc:
                        return _tool_err(str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc))
                    target_wr = srv._peek_worker_status(target_pid) or {}
                    was_populated = grid_server.is_project_populated(project_dir, target_wr)
                elif raw_new is True:
                    if grid_server.is_project_populated(srv.watch_dir, wr):
                        target_pid, project_dir, promoted_legacy, created_new = srv.create_new_project_locked(
                            topic=new_proj_topic,
                            count=count,
                            artifact_type=new_proj_art,
                            allow_dedup=False,
                        )
                        self._carry_over_ack_reply_count(promoted_legacy)
                    else:
                        target_pid, project_dir = srv.active_project_id, srv.watch_dir
                elif raw_new is False:
                    target_pid, project_dir = srv.active_project_id, srv.watch_dir
                    was_populated = grid_server.is_project_populated(project_dir, wr)
                else:
                    active_populated = grid_server.is_project_populated(srv.watch_dir, wr)
                    if (
                        gen == 1
                        and not explicit_targets
                        and not pending_g1_handoff
                        and active_populated
                    ):
                        target_pid, project_dir, promoted_legacy, created_new = srv.create_new_project_locked(
                            topic=new_proj_topic,
                            count=count,
                            artifact_type=new_proj_art,
                            allow_dedup=False,
                        )
                        self._carry_over_ack_reply_count(promoted_legacy)
                    else:
                        target_pid, project_dir = srv.active_project_id, srv.watch_dir
                        was_populated = active_populated

                in_place = (not created_new) and was_populated
                if gen == 1 and not explicit_targets:
                    srv.default_count = count

                manifest_path = project_dir / "grid_manifest.json"
                with grid_server.manifest_file_lock(project_dir):
                    manifest = grid_server._read_manifest(project_dir)
                    prev_art_type = str(manifest.get("artifact_type") or "").strip().lower()
                    if has_raw_art:
                        artifact_type = raw_art_norm
                    elif prev_art_type in ("svg", "html"):
                        artifact_type = prev_art_type
                    elif in_place:
                        artifact_type = grid_server._infer_project_artifact_type(project_dir, manifest)
                    else:
                        artifact_type = "html"

                    existing_topic = str(manifest.get("topic") or "").strip()
                    if in_place and explicit_targets and existing_topic:
                        topic = existing_topic
                    elif not has_raw_topic and existing_topic:
                        topic = existing_topic
                    else:
                        topic = clean_raw_topic or "Parallel Design Exploration"

                    manifest.setdefault("briefs", {})
                    manifest.setdefault("revisions", {})
                    manifest.setdefault("cell_times_s", {})
                    manifest.setdefault("lineage_edges", [])
                    manifest["topic"] = topic
                    manifest["status"] = "running"
                    if gen == 1 and not explicit_targets:
                        manifest["count"] = count
                        manifest["kept_keys"] = []
                    else:
                        manifest["count"] = max(1, min(16, int(manifest.get("count") or count)))
                        manifest.setdefault("kept_keys", [])
                    manifest["artifact_type"] = artifact_type
                    if gen > 1:
                        for t_key in targets:
                            manifest["briefs"].setdefault(t_key, {})

                    alt_ext = "html" if artifact_type == "svg" else "svg"
                    if (
                        has_raw_art
                        or (prev_art_type and prev_art_type != artifact_type)
                        or any((project_dir / f"{t_key}.{alt_ext}").is_file() for t_key in targets)
                    ):
                        for t_key in targets:
                            alt_fp = project_dir / f"{t_key}.{alt_ext}"
                            if alt_fp.is_file():
                                try:
                                    alt_fp.unlink()
                                except OSError:
                                    pass

                    record_slots = list(targets)
                    record_kept: list[str] = []
                    existing_gen_meta = (manifest.get("generations") or {}).get(str(gen))
                    existing_parent: int | None = None
                    existing_instruction = ""
                    if explicit_targets:
                        if (
                            isinstance(existing_gen_meta, dict)
                            and isinstance(existing_gen_meta.get("slots"), list)
                            and existing_gen_meta["slots"]
                        ):
                            record_slots = [
                                str(slot_item).strip().upper()
                                for slot_item in existing_gen_meta["slots"]
                                if grid_server.parse_cell_key(slot_item)
                            ]
                            record_kept = [
                                str(kept_item).strip().upper()
                                for kept_item in (existing_gen_meta.get("kept_keys") or [])
                                if grid_server.parse_cell_key(kept_item)
                            ]
                            raw_ep = existing_gen_meta.get("parent_gen")
                            if isinstance(raw_ep, int) and 1 <= raw_ep < gen:
                                existing_parent = raw_ep
                            existing_instruction = str(existing_gen_meta.get("instruction") or "").strip()
                        else:
                            disk_letters: set[str] = set()
                            if project_dir.is_dir():
                                for entry in project_dir.iterdir():
                                    if entry.name.startswith("."):
                                        continue
                                    stem = entry.name if entry.is_dir() else entry.stem
                                    parsed_entry = grid_server.parse_cell_key(stem)
                                    if parsed_entry and parsed_entry[0] == gen:
                                        disk_letters.add(parsed_entry[1])
                            if gen == 1:
                                max_idx = max((grid_server.ALL_LETTERS.index(ch) + 1 for ch in disk_letters), default=0)
                                base_cnt = max(1, min(16, max(int(manifest.get("count") or count), max_idx)))
                                record_slots = [f"1{grid_server.ALL_LETTERS[i]}" for i in range(base_cnt)]
                            elif disk_letters:
                                max_idx = max(grid_server.ALL_LETTERS.index(ch) + 1 for ch in disk_letters)
                                record_slots = [f"{gen}{grid_server.ALL_LETTERS[i]}" for i in range(max_idx)]
                            else:
                                record_slots = []
                            manifest_kept = [
                                str(kept_item).strip().upper()
                                for kept_item in (manifest.get("kept_keys") or [])
                                if grid_server.parse_cell_key(kept_item)
                            ]
                            if manifest_kept:
                                record_kept = [item for item in manifest_kept if item in record_slots]
                        for t_key in targets:
                            if t_key not in record_slots:
                                record_slots.append(t_key)

                    resolved_parent = (
                        explicit_parent
                        if explicit_parent is not None
                        else (existing_parent if existing_parent is not None else ((gen - 1) if gen > 1 else None))
                    )
                    gen_instruction = clean_raw_topic or existing_instruction or topic
                    grid_server.ensure_generation_record(
                        manifest,
                        gen_num=gen,
                        slots=record_slots,
                        kept_keys=record_kept,
                        target_keys=targets,
                        parent_gen=resolved_parent,
                        instruction=gen_instruction,
                        base_count=int(manifest.get("count") or count),
                    )
                    _atomic_write_json(manifest_path, manifest)
                    target_set = set(targets)
                    worker_kept = [item for item in record_kept if item not in target_set]
                    worker_snap = srv.stage_reply_workers(
                        targets=targets,
                        kept_keys=worker_kept,
                        mode="generate",
                        phase="working",
                        message=f"Generating {len(targets)} variations ({targets[0]}..{targets[-1]})",
                        backend_label="Antigravity",
                        project_id=target_pid,
                        broadcast=False,
                    )

                srv.clear_staged_targets(target_pid, targets)
                srv.touch_project_metadata_locked(
                    target_pid,
                    topic=topic,
                    artifact_type=artifact_type,
                    bump_updated_at=True,
                )

            was_active = target_pid == srv.active_project_id
            if grid_server._needs_safe_staging_dir(project_dir):
                write_dir = srv.get_project_staging_dir(target_pid, create=True)
            else:
                write_dir = project_dir

        if was_active and worker_snap is not None:
            srv._broadcast_workers(worker_snap)
        if was_active:
            srv.refresh_disk_fingerprint()
        srv._broadcast_state()

        full_st = self._full_state(project_id=target_pid)
        gen_entry = next((g for g in full_st.get("generations") or [] if int(g.get("gen") or 0) == gen), {})
        ext = "svg" if artifact_type == "svg" else "html"
        target_paths = {t_key: str(write_dir / f"{t_key}.{ext}") for t_key in targets}
        out = {
            "mode": "generate",
            "project_id": target_pid,
            "project_dir": str(project_dir),
            "topic": topic,
            "gen": gen,
            "parent_gen": gen_entry.get("parent_gen"),
            "path": list(gen_entry.get("path") or [gen]),
            "artifact_type": artifact_type,
            "watch_dir": str(write_dir),
            "targets": targets,
            "target_keys": targets,
            "target_paths": target_paths,
            "kept_keys": record_kept,
            "live_url": srv.public_base_url,
            "state_version": full_st["state_version"],
            "worker_run": worker_snap,
        }
        return _tool_ok(
            f"Staged spinners on {len(targets)} targets ({', '.join(targets)}) in project {target_pid} ({write_dir}). "
            f"Write each slot directly to its target path: {', '.join(f'{t}={target_paths[t]}' for t in targets)}.",
            out,
        )

    def _handle_stage_keep_and_regenerate(self, args: dict[str, Any]) -> dict[str, Any]:
        srv = self.ensure_server()
        raw_keep = args.get("keep_keys") or []
        keep_keys = [
            str(k).strip().lstrip("@").upper()
            for k in raw_keep
            if grid_server.parse_cell_key(k)
        ]
        if not keep_keys:
            return _tool_err("keep_keys must contain at least one valid cell key (e.g. 1A, 2B).")

        raw_pid_val = args.get("project_id")
        has_raw_pid = raw_pid_val is not None and raw_pid_val != ""
        instruction = str(
            args.get("instruction")
            or f"Keep {', '.join(keep_keys)} and generate more variations like them"
        ).strip()

        with srv._project_lock:
            with grid_server.projects_file_lock(srv.workspace_root):
                self._sync_projects_locked(srv)
                if has_raw_pid:
                    try:
                        target_pid, project_dir = srv.switch_project_locked(raw_pid_val)
                    except (ValueError, KeyError) as exc:
                        return _tool_err(str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc))
                else:
                    target_pid = srv.active_project_id
                    project_dir = srv.watch_dir

                state = srv._build_state_for_dir(
                    target_pid,
                    project_dir,
                    is_active=(target_pid == srv.active_project_id),
                    broadcast=False,
                )
                plan = grid_server.resolve_reply_plan(
                    {
                        "keep_keys": keep_keys,
                        "mode": "keep_and_regenerate",
                        "gen": args.get("gen"),
                        "parent_gen": args.get("parent_gen"),
                        "count": args.get("count"),
                        "message": instruction,
                    },
                    state,
                    default_count=srv.default_count,
                )
                if plan.get("mode") == "blocked":
                    return _tool_err(str(plan.get("notice") or f"Generation limit ({grid_server.MAX_GEN}) reached. Reset the grid to continue."))

                clean_keep = plan["keep"]
                targets = plan["targets"]
                target_gen = int(plan["target_gen"])
                parent_gen = plan.get("parent_gen")
                slots = list(plan.get("slots") or [])

                worker_snap: dict[str, Any] | None = None
                manifest_path = project_dir / "grid_manifest.json"
                with grid_server.manifest_file_lock(project_dir):
                    manifest = grid_server._read_manifest(project_dir)
                    manifest.setdefault("briefs", {})
                    manifest["status"] = "running" if targets else "ready"
                    manifest["kept_keys"] = clean_keep
                    base_count = max(1, min(16, int(manifest.get("count") or args.get("count") or srv.default_count or len(slots) or 4)))
                    if slots:
                        grid_server.ensure_generation_record(
                            manifest,
                            gen_num=target_gen,
                            slots=slots,
                            kept_keys=clean_keep,
                            target_keys=targets,
                            parent_gen=parent_gen,
                            instruction=instruction,
                            base_count=base_count,
                        )
                    _atomic_write_json(manifest_path, manifest)
                    if targets:
                        worker_snap = srv.stage_reply_workers(
                            targets=targets,
                            kept_keys=clean_keep,
                            mode="keep_and_regenerate",
                            phase="working",
                            message=(
                                f"Gen {target_gen} · {len(clean_keep)} kept · generating {len(targets)} "
                                f"new card{'s' if len(targets) != 1 else ''}"
                            ),
                            backend_label="Antigravity",
                            staged_handoff=False,
                            project_id=target_pid,
                            broadcast=False,
                        )
                srv.clear_staged_targets(target_pid, targets)
                srv.touch_project_metadata_locked(target_pid, bump_updated_at=True)

            was_active = target_pid == srv.active_project_id
            if grid_server._needs_safe_staging_dir(project_dir):
                write_dir = srv.get_project_staging_dir(target_pid, create=True)
            else:
                write_dir = project_dir

        if not targets:
            worker_snap = srv.current_worker_status(project_id=target_pid, broadcast=False)
        if was_active and targets and worker_snap is not None:
            srv._broadcast_workers(worker_snap)
        if was_active:
            srv.refresh_disk_fingerprint()
        srv._broadcast_state()

        kept_cells: list[dict[str, Any]] = []
        briefs_map = manifest.get("briefs") or {}
        raw_art = str(manifest.get("artifact_type") or "").strip().lower()
        inferred_art = (
            raw_art
            if raw_art in ("html", "svg")
            else grid_server._infer_project_artifact_type(project_dir, manifest)
        )
        pref_type = inferred_art
        for kk in clean_keep:
            kind, src_path = grid_server._locate_cell_source(project_dir, kk, preferred_type=pref_type)
            excerpt = ""
            if src_path is not None and src_path.is_file():
                excerpt = src_path.read_text(encoding="utf-8", errors="replace")[:1800]
            b_meta = briefs_map.get(kk) or {}
            kept_cells.append(
                {
                    "key": kk,
                    "name": str(b_meta.get("name") or f"Variation {kk}"),
                    "kind": kind,
                    "excerpt": excerpt,
                }
            )

        updated_state = self._full_state(project_id=target_pid)
        target_entry = next(
            (g for g in updated_state.get("generations") or [] if int(g.get("gen") or 0) == target_gen),
            {},
        )
        target_path = list(target_entry.get("path") or [target_gen])

        art_ext = "svg" if inferred_art == "svg" else "html"
        target_paths = {t_key: str(write_dir / f"{t_key}.{art_ext}") for t_key in targets}
        out = {
            "mode": "keep_and_regenerate",
            "project_id": target_pid,
            "project_dir": str(project_dir),
            "generation": target_gen,
            "target_gen": target_gen,
            "parent_gen": target_entry.get("parent_gen", parent_gen),
            "path": target_path,
            "count": len(slots),
            "slots": slots,
            "watch_dir": str(write_dir),
            "keep_keys": clean_keep,
            "targets": targets,
            "target_keys": targets,
            "target_paths": target_paths,
            "instruction": instruction,
            "kept_cells": kept_cells,
            "live_url": srv.public_base_url,
            "state_version": updated_state["state_version"],
            "worker_run": worker_snap,
        }
        summary_msg = (
            f"Staged Gen {target_gen} ({len(clean_keep)}/{len(slots)} ready, slots: {', '.join(slots)}) "
            f"in project {target_pid} ({write_dir}). Left earlier generations untouched. Keep {', '.join(clean_keep)} as is "
            f"and write each new slot directly to its target path: "
            f"{', '.join(f'{k}={target_paths[k]}' for k in targets)}."
            if targets
            else f"All {len(clean_keep)} slot(s) kept in Gen {target_gen}; unlock at least one slot to regenerate."
        )
        return _tool_ok(summary_msg, out)

    def _handle_write_design_cell(self, args: dict[str, Any]) -> dict[str, Any]:
        srv = self.ensure_server()
        cell_key = str(args.get("cell_key") or "").strip().lstrip("@").upper()
        if not grid_server.CELL_KEY_RE.match(cell_key):
            return _tool_err(f"Invalid cell_key: {cell_key!r}. Expected format like 1A or 2B.")
        raw_content = str(args.get("content") or "")
        if not raw_content.strip():
            return _tool_err("content must not be empty.")

        raw_pid_val = args.get("project_id")
        has_raw_pid = raw_pid_val is not None and raw_pid_val != ""
        raw_art = args.get("artifact_type")
        raw_art_norm = str(raw_art).strip().lower() if raw_art is not None and str(raw_art).strip() != "" else ""
        name = str(args.get("name") or "").strip() or f"Variation {cell_key}"

        with srv._project_lock:
            with grid_server.projects_file_lock(srv.workspace_root):
                self._sync_projects_locked(srv)
                if has_raw_pid:
                    if not grid_server.is_valid_project_id(raw_pid_val):
                        return _tool_err(f"Invalid project_id: {raw_pid_val!r}.")
                    target_pid = grid_server.resolve_project_id(srv.workspace_root, raw_pid_val)
                    project_dir = srv._resolve_project_dir_by_id(target_pid)
                    if project_dir is None:
                        return _tool_err(f"Unknown project_id: {raw_pid_val}.")
                else:
                    target_pid = srv.active_project_id
                    project_dir = srv.watch_dir

                manifest_path = project_dir / "grid_manifest.json"
                with grid_server.manifest_file_lock(project_dir):
                    manifest = grid_server._read_manifest(project_dir)
                    m_art = str(manifest.get("artifact_type") or "").strip().lower()
                    has_project_art = m_art in ("svg", "html")
                    if raw_art_norm in ("svg", "html"):
                        cell_art_type = raw_art_norm
                    else:
                        sniffed = _sniff_markup_artifact_type(raw_content)
                        if sniffed in ("svg", "html"):
                            cell_art_type = sniffed
                        elif has_project_art:
                            cell_art_type = m_art
                        else:
                            cell_art_type = "html"
                    ext = "svg" if cell_art_type == "svg" else "html"
                    repaired, _ = grid_server.recover_markup(raw_content, kind=ext, title=f"{cell_key} {name}")

                    target_path = project_dir / f"{cell_key}.{ext}"
                    alt_ext = "html" if ext == "svg" else "svg"
                    alt_path = project_dir / f"{cell_key}.{alt_ext}"
                    _atomic_write_text(target_path, repaired)
                    if alt_path.is_file():
                        try:
                            alt_path.unlink()
                        except OSError:
                            pass
                    written_bytes = target_path.stat().st_size

                    manifest.setdefault("briefs", {})
                    manifest.setdefault("revisions", {})
                    manifest.setdefault("cell_times_s", {})
                    manifest.setdefault("lineage_edges", [])
                    manifest.setdefault("topic", "Parallel Design Exploration")
                    if not has_project_art:
                        manifest["artifact_type"] = cell_art_type

                    prev_brief = dict(manifest["briefs"].get(cell_key) or {})
                    prev_brief["name"] = name
                    if args.get("accent"):
                        prev_brief["accent"] = str(args["accent"]).strip()
                    if args.get("lineage"):
                        prev_brief["lineage"] = str(args["lineage"]).strip()
                    elif not prev_brief.get("lineage"):
                        cm = grid_server.CELL_KEY_RE.match(cell_key)
                        if cm:
                            g_meta = (manifest.get("generations") or {}).get(cm.group(1))
                            if isinstance(g_meta, dict) and g_meta.get("kept_keys"):
                                prev_brief["lineage"] = f"inspired by {', '.join(g_meta['kept_keys'][:3])}"
                    if args.get("parent"):
                        parent = str(args["parent"]).strip().lstrip("@").upper()
                        prev_brief["parent"] = parent
                        manifest["lineage_edges"].append({"from": parent, "to": cell_key, "lineage": prev_brief.get("lineage") or f"from {parent}"})
                    manifest["briefs"][cell_key] = prev_brief
                    manifest["revisions"][cell_key] = int(manifest["revisions"].get(cell_key) or 0) + 1

                    prev_seq = int((srv._peek_worker_status(target_pid) or {}).get("seq") or 0)
                    worker_snap = srv.mark_worker_cell_done(cell_key, step="Ready", project_id=target_pid, broadcast=False)
                    if worker_snap.get("phase") == "done":
                        manifest["status"] = "ready"
                    _atomic_write_json(manifest_path, manifest)

                srv.touch_project_metadata_locked(
                    target_pid,
                    artifact_type=cell_art_type if not has_project_art else None,
                    bump_updated_at=True,
                )
            was_active = target_pid == srv.active_project_id
            worker_updated = int(worker_snap.get("seq") or 0) != prev_seq

        if was_active and worker_updated:
            srv._broadcast_workers(worker_snap)
        srv._broadcast_state()

        out = {
            "project_id": target_pid,
            "cell_key": cell_key,
            "path": str(target_path),
            "bytes": written_bytes,
            "live_url": srv.public_base_url,
            "preview_url": f"{srv.public_base_url}/sites/{cell_key}/?p={target_pid}",
            "worker_run": worker_snap,
        }
        return _tool_ok(f"Wrote {cell_key} ({name}) to {target_path.name} in project {target_pid} and refreshed live Studio Sheet.", out)

    def _handle_get_pending_replies(self, args: dict[str, Any]) -> dict[str, Any]:
        mark_read = bool(args.get("mark_read", True))
        replies = self._pending_replies(mark_read=mark_read)
        out = {"count": len(replies), "replies": replies}
        header = f"{len(replies)} pending web UI reply(ies)."
        if not replies:
            return _tool_ok(header, out)
        lines = [header]
        for idx, rep in enumerate(replies, start=1):
            plan = rep.get("plan") if isinstance(rep.get("plan"), dict) else {}
            mode = str(plan.get("mode") or "unknown")
            raw_tags = rep.get("tags") if isinstance(rep.get("tags"), list) else []
            tags = [str(t).strip() for t in raw_tags if str(t).strip()]
            meta = f"{mode}, tags: {', '.join(tags)}" if tags else mode
            body = str(rep.get("formatted") or rep.get("message") or "").strip()
            lines.append(f"{idx}. ({meta}): {body}")
        return _tool_ok("\n".join(lines), out)

    def _handle_wait_for_grid_feedback(self, args: dict[str, Any]) -> dict[str, Any]:
        self.ensure_server()
        timeout_s = max(1.0, min(120.0, float(args.get("timeout_seconds") or 30.0)))
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            pending = self._pending_replies(mark_read=True)
            if pending:
                latest = pending[-1]
                out = {"received": True, "reply": latest, "all_new_replies": pending}
                return _tool_ok(
                    f"Received feedback ({latest['plan']['mode']}): {latest.get('formatted') or latest.get('message')}",
                    out,
                )
            time.sleep(0.2)
        return _tool_ok("No new web UI feedback before timeout.", {"received": False, "reply": None})

    def _handle_reset_grid(self, args: dict[str, Any]) -> dict[str, Any]:
        srv = self.ensure_server()
        raw_pid_val = args.get("project_id")
        has_raw_pid = raw_pid_val is not None and raw_pid_val != ""
        topic = str(args.get("topic") or "").strip()
        count = args.get("count")

        with srv._project_lock:
            with grid_server.projects_file_lock(srv.workspace_root):
                self._sync_projects_locked(srv)
                if has_raw_pid:
                    if not grid_server.is_valid_project_id(raw_pid_val):
                        return _tool_err(f"Invalid project_id: {raw_pid_val!r}.")
                    target_pid = grid_server.resolve_project_id(srv.workspace_root, raw_pid_val)
                    project_dir = srv._resolve_project_dir_by_id(target_pid)
                    if project_dir is None:
                        return _tool_err(f"Unknown project_id: {raw_pid_val}.")
                else:
                    target_pid = srv.active_project_id
                    project_dir = srv.watch_dir

                preserve_names = {
                    ".grid_server.json",
                    ".grid_manifest.lock",
                    ".projects.lock",
                    "projects.json",
                    ".migration_in_progress.json",
                    "projects",
                }
                with grid_server.manifest_file_lock(project_dir):
                    for entry in list(project_dir.iterdir()):
                        if entry.name in preserve_names:
                            continue
                        if entry.is_dir():
                            shutil.rmtree(entry, ignore_errors=True)
                        else:
                            try:
                                entry.unlink()
                            except OSError:
                                pass
                    with self._reply_lock:
                        self._ack_reply_counts[target_pid] = 0

                    if count is not None:
                        clamped_cnt = max(1, min(16, int(count)))
                        if target_pid == srv.active_project_id:
                            srv.default_count = clamped_cnt
                    else:
                        clamped_cnt = srv.default_count
                    if topic or count is not None:
                        _atomic_write_json(
                            project_dir / "grid_manifest.json",
                            {
                                "topic": topic or "Parallel Design Exploration",
                                "count": clamped_cnt,
                                "status": "idle",
                                "kept_keys": [],
                            },
                        )

                srv.clear_project_staging(target_pid)
                srv.touch_project_metadata_locked(
                    target_pid,
                    topic=topic or None,
                    artifact_type="html",
                    bump_updated_at=True,
                )

            reset_snap = srv.apply_worker_event({"phase": "idle", "kept_keys": []}, project_id=target_pid, broadcast=False)
            was_active = target_pid == srv.active_project_id
            if was_active:
                srv.refresh_disk_fingerprint()

        if was_active:
            srv._broadcast_workers(reset_snap)
        srv._broadcast_state()
        state = self._full_state(project_id=target_pid)
        return _tool_ok(f"Reset project {target_pid} cleanly at {state['live_url']}.", state)

    def _handle_app_submit_reply(self, args: dict[str, Any]) -> dict[str, Any]:
        srv = self.ensure_server()
        msg = str(args.get("message") or "").strip()
        if not msg:
            return _tool_err("message must not be empty.")

        raw_pid_val = args.get("project_id")
        has_raw_pid = raw_pid_val is not None and raw_pid_val != ""
        payload: dict[str, Any] = {
            "scope": f"All {srv.default_count}",
            "message": msg,
            "tags": list(args.get("tags") or []),
            "dispatch_mode": "now",
        }
        raw_gen = args.get("gen")
        if raw_gen is not None and str(raw_gen).strip() != "":
            payload["gen"] = max(1, min(grid_server.MAX_GEN, int(raw_gen)))
        raw_parent = args.get("parent_gen")
        if raw_parent is not None and str(raw_parent).strip() != "":
            payload["parent_gen"] = max(1, min(grid_server.MAX_GEN, int(raw_parent)))

        blocked_plan: dict[str, Any] | None = None
        worker_snap: dict[str, Any] | None = None
        was_active = False
        with srv._project_lock:
            with grid_server.projects_file_lock(srv.workspace_root):
                self._sync_projects_locked(srv)
                if has_raw_pid:
                    try:
                        target_pid, project_dir = srv.switch_project_locked(raw_pid_val)
                    except (ValueError, KeyError) as exc:
                        return _tool_err(str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc))
                else:
                    target_pid = srv.active_project_id
                    project_dir = srv.watch_dir

                payload["scope"] = f"All {srv.default_count}"
                pre_state = srv._build_state_for_dir(
                    target_pid,
                    project_dir,
                    is_active=(target_pid == srv.active_project_id),
                    broadcast=False,
                )
                plan = grid_server.resolve_reply_plan(payload, pre_state, default_count=srv.default_count)
                if plan.get("mode") == "blocked":
                    blocked_plan = plan
                else:
                    dispatch_payload = dict(payload)
                    if "gen" not in dispatch_payload:
                        dispatch_payload["gen"] = int(pre_state.get("max_gen") or 1)
                    if plan["mode"] in ("keep_and_regenerate", "branch_all") and plan.get("parent_gen") is not None:
                        dispatch_payload.setdefault("parent_gen", plan.get("parent_gen"))
                    grid_server.dispatch_reply(project_dir, dispatch_payload, standalone=True)
                    target_gen = int(plan.get("target_gen") or 1)
                    plan_slots = list(plan.get("slots") or [])
                    worker_msg = ""
                    if plan["mode"] == "keep_and_regenerate" and plan["targets"]:
                        worker_msg = (
                            f"Gen {target_gen} · {len(plan['keep'])} kept · generating {len(plan['targets'])} "
                            f"new card{'s' if len(plan['targets']) != 1 else ''}"
                        )
                    elif plan["mode"] == "branch_all" and plan["targets"]:
                        pg = plan.get("parent_gen")
                        worker_msg = f"Gen {target_gen} from Gen {pg} · generating {len(plan['targets'])} cards"
                    manifest_path = project_dir / "grid_manifest.json"
                    with grid_server.manifest_file_lock(project_dir):
                        manifest = grid_server._read_manifest(project_dir)
                        manifest["kept_keys"] = list(plan["keep"])
                        if plan["mode"] == "keep_and_regenerate" and plan_slots:
                            base_count = max(1, min(16, int(manifest.get("count") or srv.default_count or len(plan_slots))))
                            grid_server.ensure_generation_record(
                                manifest,
                                gen_num=target_gen,
                                slots=plan_slots,
                                kept_keys=plan["keep"],
                                target_keys=plan["targets"],
                                parent_gen=plan.get("parent_gen"),
                                instruction=msg,
                                base_count=base_count,
                            )
                            manifest["status"] = "running" if plan["targets"] else "ready"
                        elif plan["mode"] in ("branch_all", "generate", "regenerate_all") and plan_slots:
                            manifest.setdefault("briefs", {})
                            for t_key in plan.get("targets") or []:
                                manifest["briefs"].setdefault(t_key, {})
                            grid_server.ensure_generation_record(
                                manifest,
                                gen_num=target_gen,
                                slots=plan_slots,
                                kept_keys=list(plan.get("keep") or []),
                                target_keys=list(plan.get("targets") or []),
                                parent_gen=plan.get("parent_gen"),
                                instruction=msg,
                                base_count=max(1, min(16, int(manifest.get("count") or srv.default_count or len(plan_slots)))),
                            )
                            manifest["status"] = "running" if plan["targets"] else "ready"
                        _atomic_write_json(manifest_path, manifest)
                        worker_snap = srv.stage_reply_workers(
                            targets=plan["targets"],
                            kept_keys=plan["keep"],
                            mode=plan["mode"],
                            message=worker_msg,
                            phase="working",
                            backend_label="Antigravity",
                            staged_handoff=True,
                            project_id=target_pid,
                            broadcast=False,
                        )
                    srv.touch_project_metadata_locked(target_pid, bump_updated_at=True)

            if blocked_plan is None:
                was_active = target_pid == srv.active_project_id

        if blocked_plan is not None:
            state = self._full_state(project_id=target_pid)
            state["plan"] = blocked_plan
            return _tool_ok(str(blocked_plan.get("notice") or "Generation limit reached."), state)

        if was_active and worker_snap is not None:
            srv._broadcast_workers(worker_snap)
        if was_active:
            srv.refresh_disk_fingerprint()
        srv._broadcast_state()
        state = self._full_state(project_id=target_pid)
        state["plan"] = plan
        return _tool_ok(f"Staged {plan['mode']} for {len(plan['targets'])} cards.", state)

    def _read_cell_preview_html(
        self,
        project_dir: pathlib.Path,
        key: str,
        name: str,
        preferred_type: str | None = None,
    ) -> tuple[str, str] | None:
        """Return (preview_kind, html_markup) for a ready cell key or None if missing."""
        kind, src_path = grid_server._locate_cell_source(project_dir, key, preferred_type=preferred_type)
        if kind == "missing" or src_path is None or not src_path.is_file():
            return None
        try:
            raw = src_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        title = f"{key} {name}".strip()
        if kind == "svg":
            repaired_svg, _ = grid_server.recover_markup(raw, kind="svg", title=title)
            return "svg", grid_server.wrap_svg_preview_html(repaired_svg, key, name)
        repaired_html, _ = grid_server.recover_markup(raw, kind="html", title=title)
        return "html", repaired_html

    def _collect_previews_snapshot(
        self,
        target_gen: int | None,
        known_tokens: dict[str, str],
        max_batch_bytes: int = 750_000,
        use_max_gen: bool = False,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        state = self._full_state(project_id=project_id)
        state_ver = int(state.get("state_version") or 0)
        active_pid = str(state.get("project_id") or project_id or "default")
        project_dir = pathlib.Path(state["watch_dir"])
        pref_type = state.get("artifact_type")

        gens = state.get("generations") or []
        gen_nums = {int(g.get("gen") or 1) for g in gens}
        eff_gen = target_gen
        if use_max_gen:
            eff_gen = int(state.get("max_gen") or 1)
        elif eff_gen is not None and gen_nums and eff_gen not in gen_nums:
            eff_gen = int(state.get("max_gen") or 1)

        present_ready: set[str] = set()
        candidates: list[dict[str, Any]] = []
        seen_candidates: set[str] = set()
        for g in gens:
            g_num = int(g.get("gen") or 1)
            for cell in g.get("cells") or []:
                ck = str(cell.get("key") or "").upper()
                if cell.get("status") != "ready" or not grid_server.CELL_KEY_RE.match(ck):
                    continue
                present_ready.add(ck)
                if (eff_gen is None or g_num == eff_gen) and ck not in seen_candidates:
                    seen_candidates.add(ck)
                    candidates.append(cell)

        removed = sorted(k for k in known_tokens.keys() if k not in present_ready)
        previews: dict[str, str] = {}
        preview_mtimes: dict[str, str] = {}
        preview_kinds: dict[str, str] = {}
        remaining_keys: list[str] = []
        total_bytes = 0
        budget_full = False

        for cell in candidates:
            ck = str(cell.get("key") or "").upper()
            mtime_ns = int(cell.get("mtime_ns") or 0)
            size_bytes = int(cell.get("size_bytes") or 0)
            revision = int(cell.get("revision") or 0)
            kind_hint = "svg" if str(cell.get("kind") or "").lower() == "svg" else "html"
            token = f"{active_pid}:{mtime_ns}:{size_bytes}:{revision}:{kind_hint}"
            if mtime_ns > 0 and known_tokens.get(ck) == token:
                continue
            if budget_full:
                remaining_keys.append(ck)
                continue
            rendered = self._read_cell_preview_html(
                project_dir,
                ck,
                str(cell.get("name") or ""),
                preferred_type=pref_type,
            )
            if rendered is None:
                continue
            p_kind, html_doc = rendered
            final_token = f"{active_pid}:{mtime_ns}:{size_bytes}:{revision}:{p_kind}"
            doc_bytes = len(html_doc.encode("utf-8"))
            if previews and total_bytes + doc_bytes > max_batch_bytes:
                budget_full = True
                remaining_keys.append(ck)
                continue
            previews[ck] = html_doc
            preview_mtimes[ck] = final_token
            preview_kinds[ck] = p_kind
            total_bytes += doc_bytes

        return {
            "project_id": active_pid,
            "state": state,
            "state_version": state_ver,
            "previews": previews,
            "preview_mtimes": preview_mtimes,
            "preview_kinds": preview_kinds,
            "removed": removed,
            "has_more": bool(remaining_keys),
            "remaining_keys": remaining_keys,
        }

    def _handle_app_get_previews(self, args: dict[str, Any]) -> dict[str, Any]:
        srv = self.ensure_server()
        srv.sync_projects_from_disk()
        raw_gen = args.get("gen")
        target_gen: int | None = None
        if raw_gen is not None and str(raw_gen).strip() != "":
            try:
                target_gen = max(1, min(grid_server.MAX_GEN, int(raw_gen)))
            except (TypeError, ValueError):
                target_gen = None

        raw_pid = str(args.get("project_id") or "").strip()
        req_pid = grid_server.resolve_project_id(srv.workspace_root, raw_pid) if raw_pid else ""
        pid_mismatch = bool(req_pid and req_pid != srv.active_project_id)

        raw_known = args.get("known_mtimes")
        known_tokens: dict[str, str] = {}
        if isinstance(raw_known, dict):
            for k, v in raw_known.items():
                ck = str(k).strip().upper()
                if not grid_server.CELL_KEY_RE.match(ck) or v is None:
                    continue
                known_tokens[ck] = str(v)

        wait_ms = 0
        raw_wait = args.get("wait_ms")
        if raw_wait is not None and str(raw_wait).strip() != "":
            try:
                wait_ms = max(0, min(5000, int(raw_wait)))
            except (TypeError, ValueError):
                wait_ms = 0

        since_ver: int | None = None
        raw_since = args.get("since_version")
        if raw_since is not None and str(raw_since).strip() != "":
            try:
                since_ver = max(0, int(raw_since))
            except (TypeError, ValueError):
                since_ver = None

        payload = self._collect_previews_snapshot(target_gen, known_tokens, use_max_gen=pid_mismatch)
        has_diff = bool(payload["previews"] or payload["removed"])
        has_ver_bump = since_ver is not None and payload["state_version"] > since_ver
        if wait_ms > 0 and not pid_mismatch and not has_diff and not has_ver_bump and not self._closed:
            srv.wait_for_state_change(payload["state_version"], timeout_s=wait_ms / 1000.0)
            if not self._closed:
                srv.sync_projects_from_disk()
                pid_mismatch_after = bool(req_pid and req_pid != srv.active_project_id)
                payload = self._collect_previews_snapshot(target_gen, known_tokens, use_max_gen=pid_mismatch_after)

        return _tool_ok(
            f"Synced {len(payload['previews'])} preview(s), {len(payload['removed'])} removed, {len(payload['remaining_keys'])} remaining.",
            payload,
        )

    def _handle_app_switch_project(self, args: dict[str, Any]) -> dict[str, Any]:
        srv = self.ensure_server()
        action = str(args.get("action") or "switch").strip().lower()
        raw_known = args.get("known_mtimes")
        known_tokens: dict[str, str] = {}
        if isinstance(raw_known, dict):
            for k, v in raw_known.items():
                ck = str(k).strip().upper()
                if not grid_server.CELL_KEY_RE.match(ck) or v is None:
                    continue
                known_tokens[ck] = str(v)

        with srv._project_lock:
            with grid_server.projects_file_lock(srv.workspace_root):
                self._sync_projects_locked(srv)
                if action in ("new", "create"):
                    topic = str(args.get("topic") or "").strip()
                    pid, _pdir, promoted_legacy, _created = srv.create_new_project_locked(
                        topic=topic,
                        allow_dedup=True,
                    )
                    self._carry_over_ack_reply_count(promoted_legacy)
                else:
                    raw_pid_val = args.get("project_id")
                    if raw_pid_val is None or raw_pid_val == "":
                        return _tool_err("project_id is required when action is 'switch'.")
                    try:
                        pid, _pdir = srv.switch_project_locked(raw_pid_val)
                    except (ValueError, KeyError) as exc:
                        return _tool_err(str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc))

        srv._broadcast_state()
        srv._broadcast_workers(srv.current_worker_status(broadcast=False))
        payload = self._collect_previews_snapshot(
            target_gen=None,
            known_tokens=known_tokens,
            use_max_gen=True,
            project_id=pid,
        )
        return _tool_ok(f"Switched active project to {pid}.", payload)

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(req, dict) or req.get("jsonrpc") != JSONRPC_VERSION:
            return _jsonrpc_error(req.get("id") if isinstance(req, dict) else None, ERR_INVALID_REQUEST, "Invalid JSON-RPC request")

        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        # Notifications have no id and expect no reply.
        if req_id is None:
            return None

        if method == "initialize":
            client_proto = params.get("protocolVersion")
            proto = client_proto if isinstance(client_proto, str) and client_proto.strip() else DEFAULT_PROTOCOL_VERSION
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

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": self._tool_definitions()})

        if method == "resources/list":
            return _jsonrpc_result(req_id, {"resources": self._resource_definitions()})

        if method == "resources/read":
            uri = str(params.get("uri") or "")
            if uri != MCP_APP_URI:
                return _jsonrpc_error(req_id, ERR_INVALID_PARAMS, f"Unknown resource URI: {uri}")
            return _jsonrpc_result(
                req_id,
                {
                    "contents": [
                        {
                            "uri": MCP_APP_URI,
                            "mimeType": MCP_APP_MIME_TYPE,
                            "text": render_mcp_app_html(),
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                },
            )

        if method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            handlers = {
                "open_design_grid": self._handle_open_design_grid,
                "get_grid_state": self._handle_get_grid_state,
                "stage_generation": self._handle_stage_generation,
                "stage_keep_and_regenerate": self._handle_stage_keep_and_regenerate,
                "write_design_cell": self._handle_write_design_cell,
                "get_pending_replies": self._handle_get_pending_replies,
                "wait_for_grid_feedback": self._handle_wait_for_grid_feedback,
                "reset_grid": self._handle_reset_grid,
                "app_submit_reply": self._handle_app_submit_reply,
                "app_get_previews": self._handle_app_get_previews,
                "app_switch_project": self._handle_app_switch_project,
            }
            handler = handlers.get(name)
            if handler is None:
                return _jsonrpc_error(req_id, ERR_METHOD_NOT_FOUND, f"Unknown tool: {name}")
            try:
                res = handler(args)
                return _jsonrpc_result(req_id, res)
            except Exception as exc:
                return _jsonrpc_result(req_id, _tool_err(str(exc)))

        return _jsonrpc_error(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        out_lock = threading.Lock()

        def write_resp(resp: dict[str, Any] | None) -> None:
            if resp is None:
                return
            line_out = json.dumps(resp, ensure_ascii=False) + "\n"
            with out_lock:
                out_stream.write(line_out)
                out_stream.flush()

        def dispatch_call(req_obj: dict[str, Any]) -> None:
            write_resp(self.handle_request(req_obj))

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)
        try:
            for raw_line in in_stream:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                except json.JSONDecodeError as exc:
                    write_resp(_jsonrpc_error(None, ERR_PARSE, f"Parse error: {exc}"))
                    continue
                if isinstance(req, dict) and req.get("method") == "tools/call":
                    pool.submit(dispatch_call, req)
                else:
                    write_resp(self.handle_request(req))
        finally:
            self.shutdown()
            pool.shutdown(wait=True)
        return 0


def main(argv: list[str] | None = None) -> int:
    default_host = os.environ.get("FLASH_GRID_HOST", "127.0.0.1").strip() or "127.0.0.1"
    default_port = int(os.environ.get("FLASH_GRID_PORT", "8970") or 8970)
    default_public_host = os.environ.get("FLASH_GRID_PUBLIC_HOST", "").strip()
    parser = argparse.ArgumentParser(description="Flash Design Grid stdio MCP server")
    parser.add_argument("--workspace", default="./workspace", help="Workspace directory for generated designs")
    parser.add_argument("--host", default=default_host, help="Bind host for local Studio Sheet server")
    parser.add_argument("--port", type=int, default=default_port, help="Preferred port for local Studio Sheet server")
    parser.add_argument("--public-host", default=default_public_host, help="Optional public hostname for displayed URLs")
    parser.add_argument("--count", type=int, default=16, help="Default grid slot count (1..16)")
    parser.add_argument("--live-runner", action="store_true", help="Enable live Gemini API runner inside embedded server")
    args = parser.parse_args(argv)

    srv = FlashDesignGridMcpServer(
        workspace_dir=pathlib.Path(args.workspace),
        host=args.host,
        port=args.port,
        default_count=args.count,
        enable_live_runner=args.live_runner,
        public_host=args.public_host,
    )
    return srv.serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
