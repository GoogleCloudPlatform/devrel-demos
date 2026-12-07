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
"""Native Antigravity lifecycle hook handlers for the Glowworm Newsroom subharness.

Zero-dependency Python 3.12+ stdlib module implementing the four Antigravity
plugin hook contracts (PreInvocation, PreToolUse, PostToolUse, Stop) over
camelCase protojson stdin/stdout.

Conversation-scoping safety invariant:
- Each Antigravity conversation activates the subharness independently via
  memory/.newsroom_conversations.json (auto-bound when that conversation calls
  `open_newsroom` or a Glowworm article CLI command, and unbound when it leaves
  the Newsroom).
- Unrelated Antigravity chats whose `conversationId` is not bound immediately
  pass through as a no-op, even while another chat has an active Newsroom
  session open.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from .analyzer import AnalysisResult, analyze_markdown
from .critic import (
    CriticError,
    CriticHistory,
    compute_draft_sha256,
    critic_history_path,
    load_critic_history,
)
from .cuts import (
    CutLedger,
    CutValidationError,
    evaluate_ledger,
    load_ledger,
    resolve_memory_dir,
    utc_now_iso,
)
from .newsroom import STATION_NAMES, VALID_VOICES, NewsroomError, _atomic_write_text, _load_session


HOOK_EVENTS: Tuple[str, ...] = (
    "pre-invocation",
    "pre-tool-use",
    "post-tool-use",
    "stop",
)

CONVERSATIONS_SCHEMA_VERSION = "1.0"
CONVERSATIONS_FILENAME = ".newsroom_conversations.json"
HOOK_STATE_DIRNAME = ".hook_state"

# Repository / plugin documentation paths excluded from draft-specific hooks.
_EXCLUDED_MD_FILENAMES = frozenset({
    "readme.md",
    "skill.md",
    "agents.md",
    "gemini.md",
    "claude.md",
    "changelog.md",
    "contributing.md",
    "license.md",
})

_EXCLUDED_PATH_PARTS = frozenset({
    "references",
    "agents",
    "skills",
    "rules",
    "tests",
    ".agents",
    ".agent",
    ".git",
    "node_modules",
})

# High-confidence privacy leak patterns blocked immediately in draft writes.
_HARD_FAIL_PRIVACY_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("INTERNAL_CORP_LINK", re.compile(r"https?://go/[A-Za-z0-9._/-]+", re.IGNORECASE)),
    ("API_KEY_LEAK", re.compile(r"\b(?:AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z]{20,})\b")),
)

# Mutating gdocs CLI subcommands that must target a "(glowworm)" working tab.
_GDOCS_MUTATE_RE = re.compile(
    r"\bgdocs\s+mutate\s+(?:batch|write|replace|delete|insert|update)\b",
    re.IGNORECASE,
)
_SHELL_ASSIGN_RE = re.compile(
    r"(?:^|[;\n&|]\s*)(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=('[^']*'|\"[^\"]*\"|[^\s;|&]+)"
)
_SHELL_VAR_REF_RE = re.compile(r"^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$")

# Newsroom activation / deactivation detectors for run_command and user prompts.
_GLOWWORM_LEAVE_CMD_RE = re.compile(r"\bglowworm\b[^\n;|&]*\bnewsroom\s+leave\b", re.IGNORECASE)
_GLOWWORM_ENTER_CMD_RE = re.compile(
    r"\bglowworm\b[^\n;|&]*\b(?:"
    r"newsroom\s+enter"
    r"|cuts\s+(?:init|ingest|add-batch|add|transport|brief|evaluate|resolve|supersede)"
    r"|intake\b"
    r"|critic\s+(?:packet|grade)"
    r"|lint\b[^\n;|&]*--cuts\b"
    r")",
    re.IGNORECASE,
)
_TEST_RUNNER_CMD_RE = re.compile(r"\b(?:unittest|pytest)\b", re.IGNORECASE)
_GLOWWORM_CRITIC_PACKET_CMD_RE = re.compile(r"\bglowworm\b[^\n;|&]*\bcritic\s+packet\b", re.IGNORECASE)
_GLOWWORM_CRITIC_GRADE_CMD_RE = re.compile(r"\bglowworm\b[^\n;|&]*\bcritic\s+grade\b", re.IGNORECASE)
_LEAVE_PROMPT_RE = re.compile(
    r"\b(?:leave|exit|step\s+out\s+of|close)\b(?:\s+the)?\s+(?:glowworm\s+)?newsroom\b",
    re.IGNORECASE,
)

# Re-inject PreInvocation systemMessage every N invocations within a turn.
_PRE_INVOCATION_REINJECT_INTERVAL = 8


def _conversations_file_path(memory_dir: Optional[Path] = None) -> Path:
    """Resolve and strictly contain memory_dir/.newsroom_conversations.json."""
    base_dir = resolve_memory_dir(memory_dir)
    target = base_dir / CONVERSATIONS_FILENAME
    if target.is_symlink():
        raise NewsroomError(
            "UNSAFE_CONVERSATIONS_PATH",
            "Refusing to read or write symlinked Newsroom conversations file.",
        )
    base_resolved = base_dir.resolve()
    target_resolved = target.resolve()
    if not target_resolved.is_relative_to(base_resolved) or target_resolved == base_resolved:
        raise NewsroomError(
            "UNSAFE_CONVERSATIONS_PATH",
            "Resolved Newsroom conversations path escapes memory directory.",
        )
    return target


def _load_conversations_registry(memory_dir: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    try:
        path = _conversations_file_path(memory_dir)
    except (NewsroomError, CutValidationError, OSError):
        return {}
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    convs = data.get("conversations")
    if not isinstance(convs, dict):
        return {}
    return {
        str(k): dict(v)
        for k, v in convs.items()
        if isinstance(k, str) and k.strip() and isinstance(v, dict)
    }


def _save_conversations_registry(
    conversations: Dict[str, Dict[str, Any]],
    memory_dir: Optional[Path] = None,
) -> None:
    try:
        path = _conversations_file_path(memory_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        _conversations_file_path(memory_dir)
        payload = {
            "schema_version": CONVERSATIONS_SCHEMA_VERSION,
            "updated_at": utc_now_iso(),
            "conversations": conversations,
        }
        serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        _atomic_write_text(path, serialized, prefix=".newsroom_conversations.", suffix=".tmp")
    except (NewsroomError, CutValidationError, OSError):
        pass


def bind_conversation(
    conversation_id: str,
    *,
    article_id: Optional[str] = None,
    clear_article: bool = False,
    voice: Optional[str] = None,
    memory_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Bind an Antigravity conversationId to the Glowworm Newsroom subharness."""
    cid = str(conversation_id or "").strip()
    if not cid:
        return {}
    convs = _load_conversations_registry(memory_dir=memory_dir)
    now = utc_now_iso()
    existing = dict(convs.get(cid) or {})
    if clear_article and article_id is None:
        resolved_article = None
    elif article_id is not None:
        resolved_article = article_id
    else:
        resolved_article = existing.get("article_id")
    entry: Dict[str, Any] = {
        "active": True,
        "article_id": resolved_article,
        "voice": voice if voice in VALID_VOICES else existing.get("voice"),
        "bound_at": existing.get("bound_at") or now,
        "updated_at": now,
    }
    convs[cid] = entry
    _save_conversations_registry(convs, memory_dir=memory_dir)
    return entry


def unbind_conversation(
    conversation_id: str,
    *,
    memory_dir: Optional[Path] = None,
) -> bool:
    """Remove an Antigravity conversationId from the active subharness registry."""
    cid = str(conversation_id or "").strip()
    if not cid:
        return False
    convs = _load_conversations_registry(memory_dir=memory_dir)
    if cid not in convs:
        return False
    del convs[cid]
    _save_conversations_registry(convs, memory_dir=memory_dir)
    return True


def _state_file_path(conversation_id: str, memory_dir: Optional[Path] = None) -> Path:
    """Return a symlink-safe per-conversation state path inside gitignored memory/.hook_state/."""
    base_dir = resolve_memory_dir(memory_dir)
    state_dir = base_dir / HOOK_STATE_DIRNAME
    key = hashlib.sha256(str(conversation_id or "default").encode("utf-8")).hexdigest()[:16]
    target = state_dir / f"conv_{key}.json"
    if state_dir.is_symlink() or target.is_symlink():
        raise NewsroomError(
            "UNSAFE_HOOK_STATE_PATH",
            "Refusing to read or write symlinked subharness hook state path.",
        )
    base_resolved = base_dir.resolve()
    target_resolved = target.resolve()
    if not target_resolved.is_relative_to(base_resolved) or target_resolved == base_resolved:
        raise NewsroomError(
            "UNSAFE_HOOK_STATE_PATH",
            "Resolved subharness hook state path escapes memory directory.",
        )
    return target


def _load_conv_state(conversation_id: str, memory_dir: Optional[Path] = None) -> Dict[str, Any]:
    try:
        path = _state_file_path(conversation_id, memory_dir)
    except (NewsroomError, CutValidationError, OSError):
        return {}
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _save_conv_state(
    conversation_id: str,
    state: Dict[str, Any],
    memory_dir: Optional[Path] = None,
) -> None:
    try:
        path = _state_file_path(conversation_id, memory_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Re-validate after mkdir in case of race/symlink
        _state_file_path(conversation_id, memory_dir)
        serialized = json.dumps(state, indent=2, ensure_ascii=False) + "\n"
        _atomic_write_text(path, serialized, prefix=".conv_state.", suffix=".tmp")
    except (NewsroomError, CutValidationError, OSError):
        pass


def _load_active_session(
    *,
    conversation_id: str = "",
    memory_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Return the active Newsroom session for this conversation, or None when inactive.

    When `conversation_id` is provided (all Antigravity hook invocations), the
    conversation MUST be explicitly bound in `memory/.newsroom_conversations.json`.
    This guarantees unrelated chats never inherit an active Newsroom session from
    another conversation.
    """
    cid = str(conversation_id or "").strip()

    try:
        global_session = _load_session(memory_dir=memory_dir)
    except (NewsroomError, CutValidationError, OSError):
        global_session = {}

    if cid:
        convs = _load_conversations_registry(memory_dir=memory_dir)
        binding = convs.get(cid)
        if not binding or not binding.get("active", False):
            return None

        # Never inherit another conversation's article_id or station from global_session.
        bound_article = binding.get("article_id")
        bound_voice = binding.get("voice") if binding.get("voice") in VALID_VOICES else "executive"
        station, publish_ready = _compute_live_station(
            bound_article,
            conversation_id=cid,
            memory_dir=memory_dir,
        )
        return {
            "active": True,
            "stepped_out": False,
            "article_id": bound_article,
            "voice": bound_voice,
            "station": station,
            "publish_ready": publish_ready,
        }

    # Fallback when invoked standalone without a conversationId.
    if not global_session:
        return None
    if not global_session.get("active", False) or global_session.get("stepped_out", False):
        return None
    return global_session


def _compute_live_station(
    article_id: Optional[str],
    *,
    conversation_id: str = "",
    memory_dir: Optional[Path] = None,
) -> Tuple[int, bool]:
    """Derive the live Newsroom station (0-5) and publish_ready flag for this article/conversation."""
    if not article_id:
        return 0, False

    try:
        hist_path = critic_history_path(str(article_id), memory_dir=memory_dir)
        if hist_path.exists():
            history = load_critic_history(str(article_id), memory_dir=memory_dir)
            if history.rounds:
                latest = history.rounds[-1]
                if latest.publish_ready:
                    return 5, True
                return 4, False
    except (CriticError, CutValidationError, OSError):
        pass

    conv_state = _load_conv_state(conversation_id, memory_dir=memory_dir) if conversation_id else {}
    if conv_state.get("last_trust_passed"):
        return 3, False
    if conv_state.get("tracked_draft_path"):
        return 2, False
    return 1, False


def _load_active_ledger(
    session: Dict[str, Any],
    memory_dir: Optional[Path] = None,
) -> Optional[CutLedger]:
    article_id = session.get("article_id")
    if not article_id:
        return None
    try:
        return load_ledger(str(article_id), memory_dir=memory_dir)
    except (CutValidationError, OSError):
        return None


def _is_draft_markdown_path(raw_path: Optional[str]) -> bool:
    """Return True if raw_path looks like an article draft Markdown file (not repo/plugin docs)."""
    if not raw_path or not isinstance(raw_path, str):
        return False
    p = Path(raw_path)
    if p.suffix.lower() != ".md":
        return False
    if p.name.lower() in _EXCLUDED_MD_FILENAMES:
        return False
    lower_parts = {part.lower() for part in p.parts}
    if lower_parts & _EXCLUDED_PATH_PARTS:
        return False
    return True


def _extract_written_text(tool_name: str, args: Dict[str, Any]) -> str:
    """Extract newly written Markdown text from write_file or edit_file args."""
    if tool_name == "write_file":
        content = args.get("Content")
        return content if isinstance(content, str) else ""
    if tool_name == "edit_file":
        chunks: List[str] = []
        rep = args.get("Replacement")
        if isinstance(rep, str):
            chunks.append(rep)
        edits = args.get("Edits")
        if isinstance(edits, list):
            for item in edits:
                if isinstance(item, dict) and isinstance(item.get("Replacement"), str):
                    chunks.append(item["Replacement"])
        return "\n".join(chunks)
    return ""


def _parse_flag_value(tokens: List[str], flags: Tuple[str, ...]) -> Optional[str]:
    for idx, tok in enumerate(tokens):
        for flag in flags:
            if tok == flag and idx + 1 < len(tokens):
                return tokens[idx + 1]
            if tok.startswith(flag + "="):
                return tok.split("=", 1)[1]
    return None


def _extract_cli_article_and_voice(command_line: str) -> Tuple[Optional[str], Optional[str]]:
    """Best-effort extraction of article_id and voice from a Glowworm CLI command."""
    try:
        tokens = shlex.split(command_line)
    except ValueError:
        tokens = command_line.split()

    article_id = _parse_flag_value(tokens, ("--article", "--cuts"))
    voice = _parse_flag_value(tokens, ("--voice",))
    if voice not in VALID_VOICES:
        voice = None

    if not article_id:
        for idx, tok in enumerate(tokens):
            if tok == "cuts" and idx + 2 < len(tokens) and tokens[idx + 1] in (
                "init",
                "ingest",
                "add-batch",
                "add",
                "transport",
                "brief",
                "evaluate",
                "resolve",
                "supersede",
            ):
                candidate = tokens[idx + 2]
                if not candidate.startswith("-"):
                    article_id = candidate
                    break

    return article_id, voice


def _find_recently_updated_ledger_article(
    memory_dir: Optional[Path] = None,
    *,
    max_age_seconds: float = 15.0,
) -> Optional[str]:
    """Return the article_id of the most recently modified *.cuts.json within max_age_seconds."""
    try:
        base_dir = resolve_memory_dir(memory_dir)
        if not base_dir.exists():
            return None
        now = time.time()
        newest_mtime = -1.0
        newest_article: Optional[str] = None
        for path in base_dir.glob("*.cuts.json"):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if (now - mtime) <= max_age_seconds and mtime > newest_mtime:
                newest_mtime = mtime
                newest_article = path.name[: -len(".cuts.json")]
        return newest_article
    except (CutValidationError, OSError):
        return None


def _detect_mcp_newsroom_activation(
    tool_name: str,
    args: Dict[str, Any],
) -> Tuple[bool, Optional[str], Optional[str], bool]:
    """Detect an `open_newsroom` MCP tool call and return (matched, article_id, voice, is_fresh)."""
    lower_name = tool_name.lower()
    inner_args: Dict[str, Any] = {}

    if "open_newsroom" in lower_name:
        inner_args = args
    elif lower_name in ("call_mcp_tool", "mcp_tool"):
        mcp_tool = str(args.get("ToolName") or args.get("toolName") or "").strip().lower()
        server_name = str(args.get("ServerName") or args.get("serverName") or "").strip().lower()
        if mcp_tool == "open_newsroom" or ("newsroom" in server_name and mcp_tool == "open_newsroom"):
            raw_inner = args.get("Arguments") or args.get("arguments")
            if isinstance(raw_inner, dict):
                inner_args = raw_inner
            elif isinstance(raw_inner, str):
                try:
                    parsed = json.loads(raw_inner)
                    if isinstance(parsed, dict):
                        inner_args = parsed
                except json.JSONDecodeError:
                    inner_args = {}
        else:
            return False, None, None, False
    else:
        return False, None, None, False

    article_id = inner_args.get("article_id")
    if not isinstance(article_id, str) or not article_id.strip():
        article_id = None
    voice = inner_args.get("voice")
    if not isinstance(voice, str) or voice not in VALID_VOICES:
        voice = None
    fresh_val = inner_args.get("fresh")
    is_fresh = bool(fresh_val) if isinstance(fresh_val, bool) else (article_id is None)
    return True, article_id, voice, is_fresh


def _maybe_update_conversation_binding_from_tool(
    conversation_id: str,
    tool_name: str,
    args: Dict[str, Any],
    *,
    memory_dir: Optional[Path] = None,
) -> bool:
    """Auto-bind or unbind conversation_id when Newsroom activation/leave tools run.

    Returns True if a binding state change occurred.
    """
    cid = str(conversation_id or "").strip()
    if not cid:
        return False

    is_open_newsroom, mcp_article, mcp_voice, is_fresh = _detect_mcp_newsroom_activation(tool_name, args)
    if is_open_newsroom:
        bind_conversation(
            cid,
            article_id=mcp_article,
            clear_article=(is_fresh and mcp_article is None),
            voice=mcp_voice,
            memory_dir=memory_dir,
        )
        return True

    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or "")
        if not cmd or "glowworm" not in cmd.lower() or _TEST_RUNNER_CMD_RE.search(cmd):
            return False
        if _GLOWWORM_LEAVE_CMD_RE.search(cmd):
            return unbind_conversation(cid, memory_dir=memory_dir)
        if _GLOWWORM_ENTER_CMD_RE.search(cmd):
            art_id, voice = _extract_cli_article_and_voice(cmd)
            if not art_id and re.search(r"\bintake\b", cmd, re.IGNORECASE):
                art_id = _find_recently_updated_ledger_article(memory_dir=memory_dir)
            bind_conversation(cid, article_id=art_id, voice=voice, memory_dir=memory_dir)
            return True

    return False


def _check_gdocs_command_safety(command_line: str) -> Optional[str]:
    """Return a denial reason if a gdocs mutate command targets a non-(glowworm) named tab."""
    if not command_line or not _GDOCS_MUTATE_RE.search(command_line):
        return None
    try:
        tokens = shlex.split(command_line)
    except ValueError:
        tokens = command_line.split()

    tab_value: Optional[str] = None
    for idx, tok in enumerate(tokens):
        if tok == "--tab" and idx + 1 < len(tokens):
            tab_value = tokens[idx + 1]
            break
        if tok.startswith("--tab="):
            tab_value = tok.split("=", 1)[1]
            break

    if tab_value is None:
        return None

    cleaned = tab_value.strip()
    var_match = _SHELL_VAR_REF_RE.match(cleaned)
    if var_match:
        var_name = var_match.group(1)
        inline_vars: Dict[str, str] = {}
        for assign in _SHELL_ASSIGN_RE.finditer(command_line):
            raw_val = assign.group(2).strip()
            if len(raw_val) >= 2 and raw_val[0] == raw_val[-1] and raw_val[0] in ("'", '"'):
                raw_val = raw_val[1:-1]
            inline_vars[assign.group(1)] = raw_val
        if var_name in inline_vars:
            cleaned = inline_vars[var_name].strip()
        else:
            return (
                f"Glowworm Subharness blocked gdocs mutate: target tab '{cleaned}' is an unresolved "
                "shell variable. Pass the literal tab ID (e.g. '--tab t.<id>') or literal tab title "
                "'<Tab Name> (glowworm)' so the hook can verify source-tab safety."
            )

    # Tab IDs (e.g., t.abc123) are resolved programmatically; enforce naming on human tab titles.
    if cleaned.startswith("t.") and " " not in cleaned:
        return None
    if "(glowworm)" not in cleaned.lower():
        return (
            f"Glowworm Subharness blocked gdocs mutate: target tab '{cleaned}' does not include "
            "'(glowworm)'. Always write revisions to '<Tab Name> (glowworm)' so the original "
            "source tab and reviewer comments remain untouched."
        )
    return None


def _check_prohibition_cuts(text: str, ledger: Optional[CutLedger]) -> Optional[str]:
    """Return a denial reason if text contains any active prohibition cut's forbidden_terms."""
    if not text or ledger is None:
        return None
    try:
        report = evaluate_ledger(ledger)
    except Exception:
        return None

    lower_text = text.lower()
    for ev in report.binding:
        if ev.leaf.kind != "prohibition":
            continue
        payload = ev.leaf.payload or {}
        forbidden_terms = payload.get("forbidden_terms") or []
        reason = str(payload.get("reason") or payload.get("claim_or_entity") or "prohibition cut").strip()
        for term in forbidden_terms:
            term_str = str(term).strip()
            if not term_str:
                continue
            if term_str.lower() in lower_text:
                return (
                    f"Glowworm Subharness blocked draft write: active Lifted Evidence Cut "
                    f"prohibition ({ev.leaf.id}) forbids term '{term_str}' ({reason}). "
                    "Remove the forbidden term or supersede the cut in the ledger first."
                )
    return None


def _check_privacy_leaks(text: str) -> Optional[str]:
    """Return a denial reason if draft text contains high-confidence internal links or API keys."""
    if not text:
        return None
    for code, pattern in _HARD_FAIL_PRIVACY_PATTERNS:
        m = pattern.search(text)
        if m:
            snippet = m.group(0)
            if code == "API_KEY_LEAK":
                snippet = snippet[:6] + "..."
            return (
                f"Glowworm Subharness blocked draft write ({code}): detected sensitive token or "
                f"internal link ('{snippet}') in draft prose. Remove it before saving."
            )
    return None


def _build_pin_message(session: Dict[str, Any], ledger: Optional[CutLedger]) -> str:
    """Build a compact PreInvocation systemMessage pinning active Newsroom & Cut constraints."""
    article_id = session.get("article_id") or "(unassigned)"
    voice = str(session.get("voice") or "executive")
    station = int(session.get("station") or 0)
    publish_ready = bool(session.get("publish_ready", False))
    station_name = STATION_NAMES.get(station, f"Station {station}")

    lines: List[str] = [
        f"[Glowworm Subharness Active] Article: `{article_id}` | Voice: `{voice}` | Station: `{station_name}`",
    ]
    if publish_ready:
        lines.append("Status: Publish-ready (Stage 1 Trust >= 87 and Stage 2 Blind Critic >= 87 cleared).")
    else:
        lines.append(
            "Publish bar: Stage 1 Trust Score >= 87 (B+) AND Stage 2 Two-Chair Blind Critic >= 87 (B+) "
            "(cross-family `swarm` per SKILL.md, or bundled `glowworm-technical-chair` + `glowworm-writing-chair`)."
        )

    if ledger is not None:
        try:
            rep = evaluate_ledger(ledger)
            prohibition_terms: List[str] = []
            anchors_preview: List[str] = []
            for ev in rep.binding:
                payload = ev.leaf.payload or {}
                if ev.leaf.kind == "prohibition":
                    for t in (payload.get("forbidden_terms") or [])[:3]:
                        t_str = str(t).strip()
                        if t_str and t_str not in prohibition_terms:
                            prohibition_terms.append(t_str)
                elif ev.leaf.kind == "voice_anchor" and len(anchors_preview) < 3:
                    txt = str(payload.get("text") or "").strip()
                    if txt:
                        anchors_preview.append(f'"{txt[:70]}"')

            if prohibition_terms:
                lines.append(
                    "Pinned prohibitions (DO NOT USE): "
                    + ", ".join(f"`{t}`" for t in prohibition_terms[:8])
                )
            if anchors_preview:
                lines.append("Protected voice anchors: " + "; ".join(anchors_preview))

            contested_n = len(rep.contested)
            stale_n = len(rep.stale)
            if contested_n or stale_n:
                lines.append(
                    f"Ledger blockers: {contested_n} contested, {stale_n} stale cut(s) — resolve before publishing."
                )
        except Exception:
            pass

    lines.append("Google Docs rule: always write edits to `<Tab Name> (glowworm)`, never overwrite the source tab.")
    return "\n".join(lines)


def handle_pre_invocation(
    payload: Dict[str, Any],
    *,
    memory_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Handle Antigravity PreInvocation hook: pin active Newsroom & Lifted Evidence Cut rules."""
    conversation_id = str(payload.get("conversationId") or "")
    last_user_input = str(payload.get("lastUserInput") or "")

    # Immediately unbind this conversation if the user explicitly asks to leave the Newsroom.
    if conversation_id and last_user_input and _LEAVE_PROMPT_RE.search(last_user_input):
        unbind_conversation(conversation_id, memory_dir=memory_dir)
        return {}

    session = _load_active_session(conversation_id=conversation_id, memory_dir=memory_dir)
    if session is None:
        return {}

    # Wait until an article is actually assigned before injecting article-specific pins.
    if not session.get("article_id"):
        return {}

    invocation_num = int(payload.get("invocationNum") or 0)
    ledger = _load_active_ledger(session, memory_dir=memory_dir)
    pin_msg = _build_pin_message(session, ledger)
    digest = hashlib.sha256(pin_msg.encode("utf-8")).hexdigest()[:12]

    conv_state = _load_conv_state(conversation_id, memory_dir=memory_dir)
    last_digest = conv_state.get("last_pin_digest")

    should_inject = (
        invocation_num <= 1
        or digest != last_digest
        or (invocation_num > 0 and invocation_num % _PRE_INVOCATION_REINJECT_INTERVAL == 0)
    )
    if not should_inject:
        return {}

    conv_state["last_pin_digest"] = digest
    conv_state["last_pin_invocation"] = invocation_num
    _save_conv_state(conversation_id, conv_state, memory_dir=memory_dir)

    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": pin_msg,
                }
            }
        ]
    }


def handle_pre_tool_use(
    payload: Dict[str, Any],
    *,
    memory_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Handle Antigravity PreToolUse hook: hard-block cut prohibitions, privacy leaks, and unsafe gdocs writes."""
    conversation_id = str(payload.get("conversationId") or "")
    session = _load_active_session(conversation_id=conversation_id, memory_dir=memory_dir)
    if session is None:
        return {"decision": "allow"}

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}

    tool_name = str(tool_call.get("name") or "").strip().lower()
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "allow"}

    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or "")
        denial = _check_gdocs_command_safety(cmd)
        if denial:
            return {"decision": "deny", "reason": denial}
        return {"decision": "allow"}

    if tool_name in ("write_file", "edit_file"):
        target_path = args.get("Path")
        if not _is_draft_markdown_path(target_path):
            return {"decision": "allow"}
        written = _extract_written_text(tool_name, args)
        privacy_denial = _check_privacy_leaks(written)
        if privacy_denial:
            return {"decision": "deny", "reason": privacy_denial}
        ledger = _load_active_ledger(session, memory_dir=memory_dir)
        cut_denial = _check_prohibition_cuts(written, ledger)
        if cut_denial:
            return {"decision": "deny", "reason": cut_denial}
        return {"decision": "allow"}

    return {"decision": "allow"}


def _format_post_tool_lint_summary(path: Path, result: AnalysisResult) -> str:
    ts = result.trust_score
    m = result.metrics
    status = "PASS" if (result.passed and ts.passed) else "FAIL"
    lines = [
        f"Saved {path.name}.",
        (
            f"[Glowworm Subharness Auto-Lint: {status}] "
            f"Trust Score: {ts.score}/100 ({ts.grade}, floor {ts.passing_score}/{ts.passing_grade}) | "
            f"Voice: {m.voice_profile} | Words: {m.total_words} | "
            f"Burstiness CV: {m.sentence_length_cv} | Issues: {len(result.issues)}"
        ),
    ]
    if status == "PASS":
        lines.append(
            "Stage 1 passed. Next: run Stage 2 Two-Chair Blind Critic "
            "(cross-family `swarm` per SKILL.md, or bundled `glowworm-technical-chair` & `glowworm-writing-chair`)."
        )
    else:
        errors = [i for i in result.issues if i.severity == "error"]
        shown = (errors or list(result.issues))[:5]
        for issue in shown:
            loc = f"line {issue.line}: " if issue.line else ""
            lines.append(f"  - [{issue.severity.upper()}] {issue.code}: {loc}{issue.message}")
        remaining = len(result.issues) - len(shown)
        if remaining > 0:
            lines.append(f"  ... (+{remaining} more issue(s); run `bin/glowworm lint {path}` for full report)")
    return "\n".join(lines)


def handle_post_tool_use(
    payload: Dict[str, Any],
    *,
    memory_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Handle Antigravity PostToolUse hook: bind/unbind conversations and auto-lint saved draft Markdown."""
    if payload.get("error"):
        return {}

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {}

    tool_name = str(tool_call.get("name") or "").strip().lower()
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {}

    conversation_id = str(payload.get("conversationId") or "")

    # Track in-flight Stage 2 critic dispatches so Stop hook yields instead of deadlocking workers.
    if tool_name == "swarm":
        action = str(args.get("action") or "").strip().lower()
        if action == "add" and conversation_id:
            conv_state = _load_conv_state(conversation_id, memory_dir=memory_dir)
            conv_state["critic_in_flight_sha256"] = conv_state.get("tracked_draft_sha256") or "__pending__"
            conv_state["critic_in_flight_at"] = time.time()
            _save_conv_state(conversation_id, conv_state, memory_dir=memory_dir)
        return {}

    if tool_name == "invoke_subagent":
        type_name = str(args.get("TypeName") or "").strip().lower()
        if "chair" in type_name or "critic" in type_name:
            if conversation_id:
                conv_state = _load_conv_state(conversation_id, memory_dir=memory_dir)
                conv_state["critic_in_flight_sha256"] = conv_state.get("tracked_draft_sha256") or "__pending__"
                conv_state["critic_in_flight_at"] = time.time()
                _save_conv_state(conversation_id, conv_state, memory_dir=memory_dir)
        return {}

    # Auto-bind or unbind this conversation when Newsroom lifecycle tools complete.
    if tool_name not in ("write_file", "edit_file"):
        _maybe_update_conversation_binding_from_tool(
            conversation_id,
            tool_name,
            args,
            memory_dir=memory_dir,
        )
        if tool_name == "run_command" and conversation_id:
            cmd = str(args.get("CommandLine") or "")
            if _GLOWWORM_CRITIC_PACKET_CMD_RE.search(cmd) and not _TEST_RUNNER_CMD_RE.search(cmd):
                conv_state = _load_conv_state(conversation_id, memory_dir=memory_dir)
                conv_state["critic_in_flight_sha256"] = conv_state.get("tracked_draft_sha256") or "__pending__"
                conv_state["critic_in_flight_at"] = time.time()
                _save_conv_state(conversation_id, conv_state, memory_dir=memory_dir)
            elif _GLOWWORM_CRITIC_GRADE_CMD_RE.search(cmd) and not _TEST_RUNNER_CMD_RE.search(cmd):
                conv_state = _load_conv_state(conversation_id, memory_dir=memory_dir)
                if "critic_in_flight_sha256" in conv_state:
                    conv_state.pop("critic_in_flight_sha256", None)
                    conv_state.pop("critic_in_flight_at", None)
                    _save_conv_state(conversation_id, conv_state, memory_dir=memory_dir)
        return {}

    session = _load_active_session(conversation_id=conversation_id, memory_dir=memory_dir)
    if session is None:
        return {}

    # Wait until an article is actually assigned before injecting article-specific pins.
    if not session.get("article_id"):
        return {}

    raw_path = args.get("Path")
    if not _is_draft_markdown_path(raw_path):
        return {}

    draft_path = Path(str(raw_path))
    if not draft_path.exists() or not draft_path.is_file():
        return {}

    try:
        text = draft_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}

    voice = str(session.get("voice") or "executive")
    ledger = _load_active_ledger(session, memory_dir=memory_dir)
    try:
        result = analyze_markdown(text, voice=voice, ledger=ledger)
    except Exception:
        return {}

    new_sha = compute_draft_sha256(text)
    conv_state = _load_conv_state(conversation_id, memory_dir=memory_dir)
    if conv_state.get("tracked_draft_sha256") != new_sha:
        conv_state.pop("critic_in_flight_sha256", None)
        conv_state.pop("critic_in_flight_at", None)
    conv_state["tracked_draft_path"] = str(draft_path.resolve())
    conv_state["tracked_draft_sha256"] = new_sha
    conv_state["last_trust_score"] = result.trust_score.score
    conv_state["last_trust_passed"] = bool(result.passed and result.trust_score.passed)
    _save_conv_state(conversation_id, conv_state, memory_dir=memory_dir)

    return {
        "overwriteResult": _format_post_tool_lint_summary(draft_path, result),
    }


def _check_critic_passed_for_sha(
    article_id: Optional[str],
    draft_sha256: str,
    *,
    memory_dir: Optional[Path] = None,
) -> Tuple[bool, bool, Optional[str]]:
    """Return (critic_passed_for_sha, escalated_to_human, latest_summary_note)."""
    if not article_id:
        return False, False, None
    try:
        hist_path = critic_history_path(article_id, memory_dir=memory_dir)
        if not hist_path.exists():
            return False, False, None
        history: CriticHistory = load_critic_history(article_id, memory_dir=memory_dir)
    except (CriticError, CutValidationError, OSError):
        return False, False, None

    if not history.rounds:
        return False, False, None

    latest = history.rounds[-1]
    if latest.escalate_to_human:
        return False, True, f"escalated to human after round {latest.iteration}"

    if latest.draft_sha256 == draft_sha256:
        ws = latest.writing_score or {}
        if latest.publish_ready or bool(ws.get("passed")):
            return True, False, None
        score = ws.get("score")
        grade = ws.get("grade")
        return False, False, f"latest critic round {latest.iteration} scored {score}/100 ({grade})"

    return False, False, f"critic history is for an older revision ({latest.draft_sha256[:8]})"


def handle_stop(
    payload: Dict[str, Any],
    *,
    memory_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Handle Antigravity Stop hook: enforce B+ Trust Score & Blind Critic bar on drafted revisions."""
    conversation_id = str(payload.get("conversationId") or "")
    session = _load_active_session(conversation_id=conversation_id, memory_dir=memory_dir)
    if session is None:
        return {"decision": "stop"}

    # Never interfere with error/cancel/budget terminations, active background tasks, or loop continuations.
    if str(payload.get("terminationReason") or "") != "NO_TOOL_CALL":
        return {"decision": "stop"}
    if bool(payload.get("continuationActive", False)):
        return {"decision": "stop"}
    if payload.get("fullyIdle") is False:
        return {"decision": "stop"}

    conv_state = _load_conv_state(conversation_id, memory_dir=memory_dir)
    tracked_path_str = conv_state.get("tracked_draft_path")
    if not tracked_path_str:
        # No draft was written/edited during this conversation (e.g., Q&A or status turn).
        return {"decision": "stop"}

    draft_path = Path(str(tracked_path_str))
    if not draft_path.exists() or not draft_path.is_file():
        return {"decision": "stop"}

    try:
        text = draft_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"decision": "stop"}

    voice = str(session.get("voice") or "executive")
    article_id = session.get("article_id")
    ledger = _load_active_ledger(session, memory_dir=memory_dir)

    try:
        result = analyze_markdown(text, voice=voice, ledger=ledger)
    except Exception:
        return {"decision": "stop"}

    ts = result.trust_score
    if not (result.passed and ts.passed):
        errors = [i for i in result.issues if i.severity == "error"]
        top_issues = (errors or list(result.issues))[:5]
        bullets = "\n".join(
            f"- [{i.severity.upper()}] {i.code}: {i.message}" for i in top_issues
        )
        return {
            "decision": "continue",
            "reason": (
                f"Glowworm Subharness Stop Gate: draft '{draft_path.name}' has not cleared "
                f"Stage 1 Trust Score ({ts.score}/100 {ts.grade}, floor {ts.passing_score}/{ts.passing_grade}). "
                f"Fix the failing issues before finishing:\n{bullets}"
            ),
        }

    draft_sha = compute_draft_sha256(text)
    critic_passed, escalated, note = _check_critic_passed_for_sha(
        article_id, draft_sha, memory_dir=memory_dir
    )
    if critic_passed or escalated:
        return {"decision": "stop"}

    # Yield cleanly when a Blind Critic swarm worker or subagent review is already in flight for this draft.
    in_flight_sha = conv_state.get("critic_in_flight_sha256")
    if in_flight_sha in (draft_sha, "__pending__"):
        return {"decision": "stop"}

    if article_id:
        detail = f" ({note})" if note else ""
        return {
            "decision": "continue",
            "reason": (
                f"Glowworm Subharness Stop Gate: draft '{draft_path.name}' passed Stage 1 "
                f"Trust Score ({ts.score}/100 {ts.grade}), but has not yet cleared Stage 2 "
                f"Blind Critic (>= 87/B+) for revision {draft_sha[:8]}{detail}. "
                "Run `bin/glowworm critic packet`, launch the Two-Chair Blind Critic "
                "(cross-family `swarm` per SKILL.md, or bundled `glowworm-technical-chair` & "
                "`glowworm-writing-chair`), and record the verdict via `bin/glowworm critic grade`."
            ),
        }

    return {"decision": "stop"}


def dispatch_hook(
    event: str,
    payload: Dict[str, Any],
    *,
    memory_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Route a normalized hook event name to its handler."""
    if event == "pre-invocation":
        return handle_pre_invocation(payload, memory_dir=memory_dir)
    if event == "pre-tool-use":
        return handle_pre_tool_use(payload, memory_dir=memory_dir)
    if event == "post-tool-use":
        return handle_post_tool_use(payload, memory_dir=memory_dir)
    if event == "stop":
        return handle_stop(payload, memory_dir=memory_dir)
    return {}


def register_hook_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register `glowworm hook <event>` on the main CLI parser."""
    hook_p = subparsers.add_parser(
        "hook",
        help="Run a native Antigravity plugin lifecycle hook (reads stdin JSON, writes stdout JSON).",
    )
    hook_p.add_argument(
        "event",
        choices=list(HOOK_EVENTS),
        help="Lifecycle hook event to execute.",
    )
    hook_p.add_argument(
        "--memory-dir",
        type=Path,
        default=None,
        help="Override ledger/session directory (defaults to GLOWWORM_MEMORY_DIR or <repo>/memory).",
    )


def handle_hook_command(args: argparse.Namespace) -> int:
    """CLI entrypoint for `glowworm hook <event>`: always emits valid JSON and exits 0."""
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except json.JSONDecodeError:
        payload = {}

    try:
        response = dispatch_hook(args.event, payload, memory_dir=args.memory_dir)
    except Exception:
        if args.event == "pre-tool-use":
            response = {"decision": "allow"}
        elif args.event == "stop":
            response = {"decision": "stop"}
        else:
            response = {}

    print(json.dumps(response, ensure_ascii=False))
    return 0
