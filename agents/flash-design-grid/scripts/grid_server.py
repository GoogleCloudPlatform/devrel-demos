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
"""Zero-dependency Studio Sheet HTTP + SSE server and snapshot exporter."""

from __future__ import annotations

import argparse
import base64
import contextlib
import datetime as dt
import hashlib
import html
import http.server
import json
import mimetypes
import os
import pathlib
import queue
import re
import secrets
import shutil
import socket
import stat
import tempfile
import threading
import time
import urllib.parse
from typing import Any, Iterator

try:
    import fcntl as _fcntl
except ImportError:  # Windows fallback
    _fcntl = None  # type: ignore[assignment]

try:
    import msvcrt as _msvcrt
except ImportError:  # POSIX fallback
    _msvcrt = None  # type: ignore[assignment]

ROOT_DIR = pathlib.Path(__file__).resolve().parents[1]


def _import_run_grid():
    try:
        from . import run_grid  # type: ignore
        return run_grid
    except ImportError:
        import run_grid  # type: ignore
        return run_grid


def get_config_value(name: str, default: str = "") -> str:
    """Resolve configuration value strictly from environment variables."""
    env_val = (os.environ.get(name) or "").strip()
    if env_val:
        return env_val
    return default


def get_api_key() -> str:
    """Resolve Gemini Developer API key strictly from environment variables."""
    return (
        (os.environ.get("GEMINI_API_KEY") or "").strip()
        or (os.environ.get("GOOGLE_API_KEY") or "").strip()
        or ""
    )


AUTO_SINGLE_PROMPT_SUFFIX = "Keep this and give me more like it"
AUTO_MULTI_PROMPT_SUFFIX = "Keep these and give me more like them"


def build_auto_prompt(keys: list[str] | tuple[str, ...]) -> str:
    clean = [str(k).strip().upper() for k in (keys or []) if str(k).strip()]
    if not clean:
        return ""
    prefix = " ".join(f"@{k}" for k in clean)
    suffix = AUTO_SINGLE_PROMPT_SUFFIX if len(clean) == 1 else AUTO_MULTI_PROMPT_SUFFIX
    return f"{prefix} {suffix}"


ALL_LETTERS = [chr(ord("A") + i) for i in range(16)]
MAX_GEN = 99
CELL_KEY_RE = re.compile(r"^([1-9]\d?)([A-P])$")
PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}\Z")
REPLY_TAG_TOKEN_RE = re.compile(
    r"""(?:^|(?<=[\s,(\[{\-"']))(@?)([1-9]\d?[A-P]|V(?:1[0-6]|[1-9]))\b""",
    re.IGNORECASE,
)
BARE_UNIT_AFTER_RE = re.compile(
    r"^\s*(?:hz|khz|mhz|ghz|bps|kbps|mbps|gbps|px|pt|em|rem|ms|fps|gb|mb|tb|kb|"
    r"network|fiber|ethernet|wifi|wi-fi|lte|cellular|ram|ssd|nvme|storage|"
    r"resolution|display|monitor|screen|video|uhd|hdr|oled|"
    r"model|render|rendering|effect|graphics|scene|animation|depth|glass|icons?|buttons?|badges?|art|illustration|shapes?|objects?|"
    r"amp|amps|volt|volts|watt|watts|ohm|grams?|oz|ml|mm|cm|km|mi|ft|in|lb|lbs|kg)\b",
    re.IGNORECASE,
)
BARE_UNIT_BEFORE_RE = re.compile(r"(?:\d\s*[/xX\u00d7\-+~]|[/\u00d7~])\s*$")
KEEP_INTENT_RE = re.compile(
    r"\b(?:"
    r"keep|keeps|keeping|kept|"
    r"more\s+like|"
    r"like\s+(?:it|them|this|these)|"
    r"preserve|preserving|lock|locking|retain|retaining|"
    r"regenerate\s+(?:the\s+)?(?:rest|others|remaining)|"
    r"replace\s+(?:the\s+)?(?:rest|others|remaining)|"
    r"redo\s+(?:the\s+)?(?:rest|others|remaining)|"
    r"inspired\s+by|similar\s+to|"
    r"favorites?|favourites?|keepers?"
    r")\b",
    re.IGNORECASE,
)
NEXT_GEN_RE = re.compile(
    r"\b(?:new\s+generation|next\s+gen(?:eration)?|new\s+branch)\b",
    re.IGNORECASE,
)
FROM_GEN_VERB_RE = re.compile(
    r"\b(?:branch(?:ing)?|fork(?:ing)?|start(?:ing)?|go\s+back|back\s+to|return\s+to|continue)\s+"
    r"(?:from\s+|off\s+|on\s+|to\s+)?gen(?:eration)?\s*#?([1-9]\d?)\b",
    re.IGNORECASE,
)
FROM_GEN_LEAD_RE = re.compile(
    r"^\s*(?:from|off|based\s+on)\s+gen(?:eration)?\s*#?([1-9]\d?)\b",
    re.IGNORECASE,
)


def parse_cell_key(raw_key: Any) -> tuple[int, str] | None:
    """Parse a cell key (`1A`..`99P`) into `(gen_int, letter)` or return None."""
    ck = str(raw_key or "").strip().lstrip("@").upper()
    m = CELL_KEY_RE.match(ck)
    if not m:
        return None
    gen_num = int(m.group(1))
    if not (1 <= gen_num <= MAX_GEN):
        return None
    return gen_num, m.group(2)


def extract_from_gen(message: str) -> int | None:
    """Extract cautious branch-source generation number from explicit verb or sentence-initial phrasing."""
    txt = str(message or "").strip()
    if not txt:
        return None
    m = FROM_GEN_VERB_RE.search(txt) or FROM_GEN_LEAD_RE.search(txt)
    if not m:
        return None
    num = int(m.group(1))
    return num if 1 <= num <= MAX_GEN else None


def derive_generation_tree(generations: list[dict[str, Any]]) -> dict[str, Any]:
    """Normalize `parent_gen` and derive tree metadata for numeric generations in creation order."""
    sorted_gens = sorted(
        (dict(g) for g in (generations or []) if isinstance(g, dict)),
        key=lambda item: int(item.get("gen") or 1),
    )
    if not sorted_gens:
        return {
            "generations": [],
            "by_num": {},
            "has_branches": False,
            "max_gen": 1,
            "gen_cap": MAX_GEN,
        }

    existing_nums = [int(g.get("gen") or 1) for g in sorted_gens]
    existing_set = set(existing_nums)
    by_num: dict[int, dict[str, Any]] = {}
    has_branches = False
    prev_num: int | None = None

    for g in sorted_gens:
        g_num = int(g.get("gen") or 1)
        raw_pg = g.get("parent_gen")
        norm_pg: int | None = None
        if raw_pg is not None and str(raw_pg).strip() != "":
            try:
                pg_int = int(raw_pg)
                if 1 <= pg_int < g_num and pg_int in existing_set:
                    norm_pg = pg_int
            except (TypeError, ValueError):
                norm_pg = None
        if norm_pg is None and prev_num is not None:
            norm_pg = prev_num

        jump = bool(norm_pg is not None and prev_num is not None and norm_pg != prev_num)
        if jump:
            has_branches = True

        g["gen"] = g_num
        g["parent_gen"] = norm_pg
        g["children"] = []
        g["jump"] = jump
        by_num[g_num] = g
        prev_num = g_num

    for g in sorted_gens:
        pg = g["parent_gen"]
        if pg is not None and pg in by_num:
            by_num[pg]["children"].append(g["gen"])

    max_gen = existing_nums[-1]
    for g in sorted_gens:
        g["children"] = sorted(g["children"])
        chain: list[int] = []
        seen_chain: set[int] = set()
        cur: dict[str, Any] | None = g
        while cur is not None and cur["gen"] not in seen_chain:
            seen_chain.add(cur["gen"])
            chain.append(cur["gen"])
            pg = cur.get("parent_gen")
            cur = by_num.get(pg) if pg is not None else None
        chain.reverse()
        g["path"] = chain
        g["depth"] = max(0, len(chain) - 1)
        g["is_newest"] = g["gen"] == max_gen
        g["is_childless"] = len(g["children"]) == 0

    return {
        "generations": sorted_gens,
        "by_num": by_num,
        "has_branches": has_branches,
        "max_gen": max_gen,
        "gen_cap": MAX_GEN,
    }

PRESET_DIMS: dict[str, tuple[int, int, int]] = {
    "1x1": (1, 1, 1),
    "2x1": (2, 1, 2),
    "3x1": (3, 1, 3),
    "2x2": (2, 2, 4),
    "3x2": (3, 2, 6),
    "2x3": (2, 3, 6),
    "4x2": (4, 2, 8),
    "8": (4, 2, 8),
    "3x3": (3, 3, 9),
    "4x3": (4, 3, 12),
    "4x4": (4, 4, 16),
}

DEFAULT_STYLE_NAMES = [
    "Obsidian Telemetry",
    "Kinetic Brutalist",
    "Swiss Editorial",
    "Orbital AI",
    "Minimalist Docs",
    "Isometric Product",
    "Luxury Atelier",
    "Neon DevTools",
    "Blueprint CAD",
    "Warm Magazine",
    "Broadsheet Ink",
    "Cobalt Split",
    "Terracotta Craft",
    "Aurora Violet",
    "Titanium Hardware",
    "Coastal Clean",
]

DEFAULT_BACKEND_LABEL = "Gemini API"
VALID_WORKER_PHASES = {"idle", "planning", "working", "waiting", "done", "error"}

DOCK_MODEL_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "label": "Gemini 3.8 Flash",
        "id": "gemini-3.8-flash",
        "short": "3.8 Flash",
        "default": True,
        "audio_capable": True,
    },
    {
        "label": "Gemini 4 Hydrogen",
        "id": "gemini-4-hydrogen",
        "short": "4 Hydrogen",
        "default": False,
        "audio_capable": True,
    },
    {
        "label": "Gemini 4 Neon",
        "id": "gemini-4-neon",
        "short": "4 Neon",
        "default": False,
        "audio_capable": True,
    },
    {
        "label": "Gemini 4 Carbon",
        "id": "gemini-4-carbon",
        "short": "4 Carbon",
        "default": False,
        "audio_capable": True,
    },
    {
        "label": "Gemini 2.5 Flash",
        "id": "gemini-2.5-flash",
        "short": "2.5 Flash",
        "default": False,
        "audio_capable": True,
    },
    {
        "label": "Gemini 3.5 Flash-Lite",
        "id": "gemini-3.5-flash-lite",
        "short": "3.5 Lite",
        "default": False,
        "audio_capable": True,
    },
)
SUPPORTED_DOCK_MODELS: tuple[str, ...] = tuple(m["label"] for m in DOCK_MODEL_CATALOG)
DEFAULT_DOCK_MODEL = "Gemini 3.8 Flash"
DEFAULT_MODEL_ID = "gemini-3.8-flash"
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
MAX_POST_BODY_BYTES = 16 * MAX_ATTACHMENT_BYTES + 16 * 1024 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SITES_CSP = "sandbox allow-scripts"


def resolve_dock_model_id(model_label_or_id: str) -> str:
    """Resolve display label or raw Gemini model ID to its API model identifier."""
    raw = str(model_label_or_id or "").strip()
    if not raw:
        return get_config_value("GEMINI_WORKER_MODEL", DEFAULT_MODEL_ID)
    low = raw.lower()
    for item in DOCK_MODEL_CATALOG:
        if low in (
            str(item["label"]).lower(),
            str(item["id"]).lower(),
            str(item["short"]).lower(),
        ):
            return str(item["id"])
    if low.startswith("gemini-") and not any(ch.isspace() for ch in low):
        return low
    return get_config_value("GEMINI_WORKER_MODEL", DEFAULT_MODEL_ID)


def is_audio_capable_model(model_label: str) -> bool:
    """Return True for multimodal Gemini models and False only for explicit non-audio labels."""
    s = str(model_label or "").strip().lower()
    if not s:
        return True
    if any(tok in s for tok in ("text-only", "text_only", "non-audio", "no-audio")):
        return False
    for item in DOCK_MODEL_CATALOG:
        if s in (str(item["label"]).lower(), str(item["id"]).lower(), str(item["short"]).lower()):
            return bool(item.get("audio_capable", True))
    return True


def short_model_label(model_label: str) -> str:
    """Return compact pill label for dock model display."""
    m = str(model_label or "").strip()
    if not m:
        return "3.8 Flash"
    low = m.lower()
    for item in DOCK_MODEL_CATALOG:
        if low in (str(item["label"]).lower(), str(item["id"]).lower(), str(item["short"]).lower()):
            return str(item["short"])
    return re.sub(r"\s*\([^)]*\)\s*$", "", m).strip() or m


def fetch_live_dock_models() -> list[dict[str, Any]]:
    """Return official public Gemini Developer API dock models."""
    return [dict(item) for item in DOCK_MODEL_CATALOG]


def _sanitize_copy(text: str) -> str:
    """Ensure visible UI strings stay clean and consistent."""
    return (
        str(text or "")
        .replace("\u2014", "-")
        .replace(";", ",")
        .replace("!", "")
        .replace("\u2605", "")
        .replace("\u2606", "")
    )


def default_worker_run_state(
    ready_count: int = 16,
    backend_label: str = DEFAULT_BACKEND_LABEL,
    kept_keys: list[str] | None = None,
) -> dict[str, Any]:
    """Return initial idle Planner + parallel Flash Worker telemetry snapshot."""
    clean_label = _sanitize_copy(backend_label or DEFAULT_BACKEND_LABEL)
    cnt = max(0, int(ready_count))
    unit_word = "variation" if cnt == 1 else "variations"
    idle_msg = "Empty · ready to start" if cnt == 0 else f"Idle · {clean_label} ({cnt} {unit_word} ready)"
    now_ms = int(time.time() * 1000)
    return {
        "seq": 0,
        "run_id": "",
        "phase": "idle",
        "mode": "",
        "backend_label": clean_label,
        "ready_count": cnt,
        "targets": [],
        "kept_keys": list(kept_keys or []),
        "runner_pid": None,
        "lease_ttl_ms": 20000,
        "lease_deadline_ms": 0,
        "queued_count": 0,
        "server_now_ms": now_ms,
        "orchestrator": {
            "label": clean_label,
            "status": "IDLE",
            "message": idle_msg,
            "started_ms": 0,
            "ended_ms": 0,
        },
        "workers": [],
        "last_run": None,
    }


def compute_grid_layout(
    count: int,
    preset: str | None = None,
    auto_fit: bool = False,
) -> dict[str, Any]:
    """Return deterministic grid dimensions for any design count 1..16."""
    clamped = max(1, min(16, int(count)))
    if preset and preset in PRESET_DIMS:
        cols, rows, p_count = PRESET_DIMS[preset]
        return {
            "count": p_count,
            "cols": cols,
            "rows": rows,
            "preset": preset,
            "auto_fit": bool(auto_fit or preset == "8"),
        }

    if clamped == 1:
        cols, rows, label = 1, 1, "1x1"
    elif clamped == 2:
        cols, rows, label = 2, 1, "2x1"
    elif clamped == 3:
        cols, rows, label = 3, 1, "3x1"
    elif clamped == 4:
        cols, rows, label = 2, 2, "2x2"
    elif clamped <= 6:
        cols, rows, label = 3, 2, "3x2"
    elif clamped <= 8:
        cols, rows, label = 4, 2, "8"
    elif clamped == 9:
        cols, rows, label = 3, 3, "3x3"
    elif clamped <= 12:
        cols, rows, label = 4, 3, "4x3"
    else:
        cols, rows, label = 4, 4, "4x4"

    return {
        "count": clamped,
        "cols": cols,
        "rows": rows,
        "preset": label,
        "auto_fit": bool(auto_fit),
    }


def _strip_code_fences(raw_text: str) -> tuple[str, bool]:
    text = raw_text.strip()
    changed = False
    if text.startswith("```"):
        lines = text.splitlines()
        if lines:
            lines = lines[1:]
            changed = True
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    if text.endswith("```"):
        text = text[:-3].rstrip()
        changed = True
    return text, changed


def recover_markup(
    raw_text: str,
    kind: str = "html",
    title: str = "Design Preview",
) -> tuple[str, bool]:
    """Cleanly strip accidental fences and repair partial/fragment HTML or SVG."""
    cleaned, recovered = _strip_code_fences(raw_text or "")
    safe_title = html.escape(title or "Design Preview")

    if kind == "svg":
        idx = cleaned.lower().find("<svg")
        if idx > 0:
            cleaned = cleaned[idx:]
            recovered = True
        elif idx < 0:
            wrapped_svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
                '<rect width="200" height="200" rx="24" fill="#161b22"/>'
                f'<text x="100" y="106" text-anchor="middle" fill="#e6edf3" font-family="sans-serif" font-size="14">{safe_title}</text>'
                "</svg>"
            )
            return wrapped_svg, True

        if "xmlns=" not in cleaned[:240].lower():
            cleaned = re.sub(
                r"<svg\b",
                '<svg xmlns="http://www.w3.org/2000/svg"',
                cleaned,
                count=1,
                flags=re.IGNORECASE,
            )
            recovered = True
        if "</svg>" not in cleaned.lower():
            cleaned = cleaned.rstrip() + "\n</svg>\n"
            recovered = True
        return cleaned, recovered

    low = cleaned.lower()
    idx_dt = low.find("<!doctype html>")
    idx_html = low.find("<html")
    if idx_dt > 0:
        cleaned = cleaned[idx_dt:]
        low = cleaned.lower()
        recovered = True
    elif idx_dt < 0 and idx_html > 0:
        cleaned = cleaned[idx_html:]
        low = cleaned.lower()
        recovered = True

    if "<!doctype html>" not in low and "<html" not in low:
        wrapped = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{safe_title}</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    min-height: 100vh;
    display: grid;
    place-items: center;
    padding: 24px;
    background: #0d1117;
    color: #e6edf3;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif;
  }}
</style>
</head>
<body>
{cleaned}
</body>
</html>
"""
        return wrapped, True

    if "<style" in low and "</style>" not in low:
        body_idx = low.find("<body")
        if body_idx >= 0:
            cleaned = cleaned[:body_idx] + "\n</style>\n" + cleaned[body_idx:]
        else:
            cleaned = cleaned + "\n</style>\n"
        low = cleaned.lower()
        recovered = True

    if "<!doctype html>" not in low:
        cleaned = "<!DOCTYPE html>\n" + cleaned
        low = cleaned.lower()
        recovered = True

    if "<body" not in low and "</head>" in low:
        head_end = low.find("</head>") + len("</head>")
        cleaned = cleaned[:head_end] + "\n<body>\n" + cleaned[head_end:]
        low = cleaned.lower()
        recovered = True

    if "</body>" not in low:
        cleaned = cleaned.rstrip() + "\n</body>"
        low = cleaned.lower()
        recovered = True

    if "</html>" not in low:
        cleaned = cleaned.rstrip() + "\n</html>\n"
        recovered = True

    return cleaned, recovered


def wrap_svg_preview_html(svg_markup: str, cell_id: str, name: str = "") -> str:
    """Wrap raw SVG artwork in a centered responsive HTML5 Studio Sheet preview frame."""
    repaired_svg, _ = recover_markup(svg_markup, kind="svg", title=name or cell_id)
    label = f"{cell_id} · {name}" if name else cell_id
    safe_label = html.escape(label)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{safe_label}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 100%;
    height: 100%;
    overflow: hidden;
    background: radial-gradient(circle at 50% 42%, #171e29 0%, #0d1117 100%);
    color: #e6edf3;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif;
  }}
  .svg-stage {{
    width: 100%;
    height: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 16px;
  }}
  .svg-stage svg {{
    max-width: 82%;
    max-height: 82%;
    width: auto;
    height: auto;
    display: block;
    filter: drop-shadow(0 10px 26px rgba(0, 0, 0, 0.38));
  }}
</style>
</head>
<body>
  <div class="svg-stage">{repaired_svg}</div>
</body>
</html>
"""


def choose_available_port(preferred_port: int, host: str = "127.0.0.1", max_scan: int = 64) -> int:
    """Return preferred_port if bindable, otherwise scan upward to find a free port."""
    bind_host = "127.0.0.1" if host in ("", "0.0.0.0") else host
    if preferred_port == 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind_host, 0))
            return int(sock.getsockname()[1])

    for offset in range(max_scan + 1):
        candidate = preferred_port + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((bind_host, candidate))
                return candidate
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((bind_host, 0))
        return int(sock.getsockname()[1])


_FILE_LOCKS_GUARD = threading.Lock()
_FILE_LOCKS: dict[str, threading.RLock] = {}
_FILE_LOCK_DEPTHS = threading.local()
_PROJECT_SUMMARY_CACHE_GUARD = threading.Lock()
_PROJECT_SUMMARY_CACHE: dict[tuple[str, int, int, int], dict[str, Any]] = {}


def _get_file_thread_lock(lock_path: pathlib.Path) -> threading.RLock:
    key = str(pathlib.Path(lock_path).resolve())
    with _FILE_LOCKS_GUARD:
        lock = _FILE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _FILE_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def _file_lock(lock_path: pathlib.Path) -> Iterator[None]:
    """Cross-platform process + thread lock using fcntl (POSIX) or msvcrt (Windows)."""
    resolved = pathlib.Path(lock_path).expanduser().resolve()
    key = str(resolved)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    tlock = _get_file_thread_lock(resolved)
    with tlock:
        depths: dict[str, int] | None = getattr(_FILE_LOCK_DEPTHS, "depths", None)
        if depths is None:
            depths = {}
            _FILE_LOCK_DEPTHS.depths = depths
        cur_depth = depths.get(key, 0)
        if cur_depth > 0:
            depths[key] = cur_depth + 1
            try:
                yield
            finally:
                nxt = depths.get(key, 1) - 1
                if nxt <= 0:
                    depths.pop(key, None)
                else:
                    depths[key] = nxt
            return
        if _fcntl is not None:
            fh = open(resolved, "a+b")
            try:
                _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX)
                depths[key] = 1
                try:
                    yield
                finally:
                    depths.pop(key, None)
            finally:
                try:
                    _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
                except OSError:
                    pass
                fh.close()
            return
        if _msvcrt is not None:
            fh = open(resolved, "a+b")
            locked = False
            try:
                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    fh.write(b"0")
                    fh.flush()
                deadline = time.monotonic() + 10.0
                while True:
                    fh.seek(0)
                    try:
                        _msvcrt.locking(fh.fileno(), _msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.01)
                depths[key] = 1
                try:
                    yield
                finally:
                    depths.pop(key, None)
            finally:
                if locked:
                    try:
                        fh.seek(0)
                        _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
                fh.close()
            return
        depths[key] = 1
        try:
            yield
        finally:
            depths.pop(key, None)


@contextlib.contextmanager
def projects_file_lock(workspace_root: pathlib.Path) -> Iterator[None]:
    """Serialize read-modify-write mutations to projects.json and lazy migration."""
    root = pathlib.Path(workspace_root).expanduser().resolve()
    with _file_lock(root / ".projects.lock"):
        yield


@contextlib.contextmanager
def manifest_file_lock(watch_dir: pathlib.Path) -> Iterator[None]:
    """Serialize read-modify-write mutations to grid_manifest.json across threads and processes."""
    resolved = pathlib.Path(watch_dir).expanduser().resolve()
    with _file_lock(resolved / ".grid_manifest.lock"):
        yield


def _replace_with_retry(src: pathlib.Path, dst: pathlib.Path) -> None:
    for attempt in range(3):
        try:
            src.replace(dst)
            return
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.005)


def _atomic_write_json(path: pathlib.Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    _replace_with_retry(tmp, path)


def _atomic_write_text(path: pathlib.Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(content, encoding="utf-8")
    _replace_with_retry(tmp, path)


def _atomic_write_bytes(path: pathlib.Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_bytes(raw)
    _replace_with_retry(tmp, path)


def is_valid_project_id(raw_id: Any) -> bool:
    if not isinstance(raw_id, str):
        return False
    return bool(PROJECT_ID_RE.match(raw_id))


def generate_project_id(topic: str = "", existing_ids: set[str] | None = None) -> str:
    """Generate a Windows-safe <=37-char project ID: p-<8hex_unix_sec>-<slug_max_20>-<4hex_rand>."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(topic or "").lower()).strip("-")[:20].rstrip("-") or "project"
    ts_hex = f"{int(time.time()) & 0xFFFFFFFF:08x}"
    taken = existing_ids or set()
    for _ in range(32):
        cand = f"p-{ts_hex}-{slug}-{secrets.token_hex(2)}"
        if cand not in taken:
            return cand
    return f"p-{ts_hex}-project-{secrets.token_hex(2)}"


def _read_projects_index(workspace_root: pathlib.Path) -> dict[str, Any] | None:
    pjson = pathlib.Path(workspace_root).expanduser().resolve() / "projects.json"
    if not pjson.is_file():
        return None
    try:
        data = json.loads(pjson.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("projects"), list):
            return data
    except Exception:
        return None
    return None


def resolve_project_id(workspace_root: pathlib.Path, raw_id: str | None) -> str:
    """Map legacy 'default' to legacy_default_id once projects.json exists."""
    pid = str(raw_id or "").strip()
    if pid == "default":
        idx = _read_projects_index(workspace_root)
        if idx is not None:
            legacy = str(idx.get("legacy_default_id") or "").strip()
            if legacy and PROJECT_ID_RE.match(legacy):
                return legacy
    return pid


def _needs_safe_staging_dir(path: pathlib.Path) -> bool:
    if os.environ.get("FLASH_GRID_STAGE_DIR", "").strip():
        return True
    resolved = pathlib.Path(path).expanduser().resolve()
    parts = resolved.parts
    if any(p.startswith(".") and p not in (".", "..") for p in parts):
        return True
    low_parts = [p.lower() for p in parts]
    for i in range(len(low_parts) - 1):
        if low_parts[i] == "library" and low_parts[i + 1] == "application support":
            return True
    if "appdata" in low_parts:
        temp_root = pathlib.Path(tempfile.gettempdir()).expanduser().resolve()
        if not resolved.is_relative_to(temp_root):
            return True
    return False


def _resolve_stage_user_root(fallback_cache: list[pathlib.Path] | None = None) -> pathlib.Path:
    if fallback_cache:
        return fallback_cache[0]
    if hasattr(os, "getuid"):
        uid_or_hash = str(os.getuid())
    else:
        uid_or_hash = hashlib.sha256((os.environ.get("USERNAME") or "user").encode("utf-8")).hexdigest()[:8]
    user_root = pathlib.Path(tempfile.gettempdir()) / f"fdg-stage-{uid_or_hash}"
    try:
        os.makedirs(user_root, mode=0o700, exist_ok=True)
        st = os.lstat(user_root)
        ok = (not stat.S_ISLNK(st.st_mode)) and stat.S_ISDIR(st.st_mode)
        if ok and hasattr(os, "getuid"):
            if st.st_uid != os.getuid():
                ok = False
            elif (st.st_mode & 0o077) != 0:
                os.chmod(user_root, 0o700)
        if ok:
            return user_root
    except OSError:
        pass
    fb = pathlib.Path(tempfile.mkdtemp(prefix=f"fdg-stage-{uid_or_hash}-"))
    if fallback_cache is not None:
        fallback_cache.append(fb)
    return fb


def resolve_stage_base(
    workspace_root: pathlib.Path,
    create: bool = True,
    fallback_cache: list[pathlib.Path] | None = None,
) -> pathlib.Path:
    ws_resolved = pathlib.Path(workspace_root).expanduser().resolve()
    ws_hash = hashlib.sha256(str(ws_resolved).encode("utf-8")).hexdigest()[:12]
    env_dir = os.environ.get("FLASH_GRID_STAGE_DIR", "").strip()
    if env_dir:
        stage_base = pathlib.Path(env_dir).expanduser().resolve() / ws_hash
    else:
        user_root = _resolve_stage_user_root(fallback_cache=fallback_cache)
        stage_base = user_root / ws_hash
    if create:
        os.makedirs(stage_base, mode=0o700, exist_ok=True)
    return stage_base


def resolve_staging_dir(
    workspace_root: pathlib.Path,
    project_id: str,
    create: bool = True,
    fallback_cache: list[pathlib.Path] | None = None,
) -> pathlib.Path:
    safe_pid = str(project_id or "default").strip()
    if not PROJECT_ID_RE.match(safe_pid):
        raise ValueError(f"Invalid project_id for staging: {project_id!r}")
    stage_base = resolve_stage_base(workspace_root, create=create, fallback_cache=fallback_cache)
    stage_dir = stage_base / safe_pid
    if create:
        os.makedirs(stage_dir, mode=0o700, exist_ok=True)
    return stage_dir


def build_generation_slots(
    next_gen: int,
    slot_count: int,
    keep_keys: list[str] | tuple[str, ...],
    source_slots: list[str] | None = None,
    explicit_target_letters: list[str] | set[str] | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Build ordered slot assignments for a derived non-destructive generation.

    Each kept key retains its original identifier (`1A`, `2D`, ...) in the slot matching
    its letter (`A`..`P`). Colliding letters (e.g. `1A` and `2A`) or keys outside
    `slot_count` overflow into the first open slot so no keeper is ever dropped or
    overwritten. Unlocked slots receive fresh keys `{next_gen}{letter}` (`2C`, `2D`, ...).
    When `explicit_target_letters` is given, only those slot letters become new targets
    and unmentioned non-kept slots carry forward their prior `source_slots` entries.
    """
    clamped_gen = max(1, min(MAX_GEN, int(next_gen or 1)))
    clean_keep: list[str] = []
    for raw_k in keep_keys or []:
        ck = str(raw_k or "").strip().lstrip("@").upper()
        if parse_cell_key(ck) and ck not in clean_keep:
            clean_keep.append(ck)

    n = max(1, min(16, max(int(slot_count or 1), len(clean_keep))))
    placed: list[str | None] = [None] * n
    overflow: list[str] = []
    for kk in clean_keep:
        parsed_kk = parse_cell_key(kk)
        if not parsed_kk:
            continue
        idx = ALL_LETTERS.index(parsed_kk[1])
        if idx < n and placed[idx] is None:
            placed[idx] = kk
        else:
            overflow.append(kk)

    for kk in overflow:
        for i in range(n):
            if placed[i] is None:
                placed[i] = kk
                break

    exp_letters: set[str] | None = None
    if explicit_target_letters:
        cleaned_letters = {
            str(ch).strip().upper()
            for ch in explicit_target_letters
            if str(ch).strip().upper() in ALL_LETTERS
        }
        if cleaned_letters:
            exp_letters = cleaned_letters

    src_list = list(source_slots or [])
    keep_set = set(clean_keep)
    slots_out: list[str] = []
    targets_out: list[str] = []
    for i in range(n):
        existing = placed[i]
        if existing is not None:
            slots_out.append(existing)
            continue
        letter = ALL_LETTERS[i]
        if exp_letters is not None and letter not in exp_letters:
            prior = str(src_list[i]).strip().upper() if i < len(src_list) else ""
            if prior and CELL_KEY_RE.match(prior) and prior not in slots_out and prior not in keep_set:
                slots_out.append(prior)
                continue
        new_key = f"{clamped_gen}{letter}"
        slots_out.append(new_key)
        if new_key not in keep_set:
            targets_out.append(new_key)

    return slots_out, targets_out, clean_keep


def ensure_generation_record(
    manifest: dict[str, Any],
    gen_num: int,
    slots: list[str],
    kept_keys: list[str] | None = None,
    target_keys: list[str] | None = None,
    parent_gen: int | None = None,
    instruction: str = "",
    base_count: int | None = None,
) -> dict[str, Any]:
    """Persist explicit per-generation slot mapping inside `manifest['generations']`."""
    gens_meta = manifest.get("generations")
    if not isinstance(gens_meta, dict):
        gens_meta = {}
        manifest["generations"] = gens_meta

    clamped_gen = max(1, min(MAX_GEN, int(gen_num or 1)))
    if clamped_gen > 1 and "1" not in gens_meta:
        g1_cnt = max(1, min(16, int(base_count or manifest.get("count") or len(slots) or 16)))
        g1_slots = [f"1{ALL_LETTERS[i]}" for i in range(g1_cnt)]
        gens_meta["1"] = {
            "gen": 1,
            "count": g1_cnt,
            "slots": g1_slots,
            "kept_keys": [],
            "target_keys": list(g1_slots),
            "parent_gen": None,
            "instruction": "",
        }

    clean_slots: list[str] = []
    for raw_k in slots or []:
        ck = str(raw_k or "").strip().lstrip("@").upper()
        if CELL_KEY_RE.match(ck) and ck not in clean_slots:
            clean_slots.append(ck)

    clean_kept: list[str] = []
    for raw_k in kept_keys or []:
        ck = str(raw_k or "").strip().lstrip("@").upper()
        if CELL_KEY_RE.match(ck) and ck not in clean_kept:
            clean_kept.append(ck)

    clean_targets: list[str] = []
    for raw_k in target_keys or []:
        ck = str(raw_k or "").strip().lstrip("@").upper()
        if CELL_KEY_RE.match(ck) and ck not in clean_targets:
            clean_targets.append(ck)

    entry = {
        "gen": clamped_gen,
        "count": len(clean_slots),
        "slots": clean_slots,
        "kept_keys": clean_kept,
        "target_keys": clean_targets,
        "parent_gen": int(parent_gen) if parent_gen and int(parent_gen) != clamped_gen else None,
        "instruction": _sanitize_copy(str(instruction or "").strip()),
    }
    gens_meta[str(clamped_gen)] = entry
    return entry


def _read_manifest(watch_dir: pathlib.Path) -> dict[str, Any]:
    manifest_path = watch_dir / "grid_manifest.json"
    if not manifest_path.is_file():
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _locate_cell_source(
    watch_dir: pathlib.Path,
    key: str,
    preferred_type: str | None = None,
) -> tuple[str, pathlib.Path | None]:
    """Return `(kind, path)` for a cell key (`1A`, `2B`, etc.) honoring preferred_type."""
    raw_pref = str(preferred_type or "").strip().lower()
    if raw_pref in ("svg", "logo", "logos"):
        pref = "svg"
    elif raw_pref == "html":
        pref = "html"
    else:
        pref = ""

    folder = watch_dir / key
    if folder.is_dir():
        if pref == "svg":
            if (folder / "logo.svg").is_file():
                return "svg", folder / "logo.svg"
            svg_files = sorted(p for p in folder.glob("*.svg") if not p.name.startswith("."))
            if svg_files:
                return "svg", svg_files[0]
        else:
            if (folder / "index.html").is_file():
                return "folder", folder / "index.html"
            if pref == "":
                if (folder / "logo.svg").is_file():
                    return "svg", folder / "logo.svg"
                svg_files = sorted(p for p in folder.glob("*.svg") if not p.name.startswith("."))
                if svg_files:
                    return "svg", svg_files[0]
            html_files = sorted(p for p in folder.glob("*.html") if not p.name.startswith("."))
            if html_files:
                return "folder", html_files[0]

    html_file = watch_dir / f"{key}.html"
    svg_file = watch_dir / f"{key}.svg"
    has_html = html_file.is_file()
    has_svg = svg_file.is_file()

    if has_html and has_svg:
        if pref == "svg":
            return "svg", svg_file
        if pref == "html":
            return "html", html_file
        try:
            if svg_file.stat().st_mtime_ns > html_file.stat().st_mtime_ns:
                return "svg", svg_file
        except OSError:
            pass
        return "html", html_file
    if has_html:
        return "html", html_file
    if has_svg:
        return "svg", svg_file

    if folder.is_dir():
        if (folder / "index.html").is_file():
            return "folder", folder / "index.html"
        html_files = sorted(p for p in folder.glob("*.html") if not p.name.startswith("."))
        if html_files:
            return "folder", html_files[0]
        if (folder / "logo.svg").is_file():
            return "svg", folder / "logo.svg"
        svg_files = sorted(p for p in folder.glob("*.svg") if not p.name.startswith("."))
        if svg_files:
            return "svg", svg_files[0]

    return "missing", None


def _count_existing_ready_cells(
    watch_dir: pathlib.Path,
    preferred_type: str | None = None,
) -> int:
    """Return true on-disk ready cell count across all generations."""
    if not watch_dir.is_dir():
        return 0
    pref = preferred_type if preferred_type is not None else _read_manifest(watch_dir).get("artifact_type")
    ready = 0
    seen: set[str] = set()
    for entry in watch_dir.iterdir():
        if entry.name.startswith("."):
            continue
        stem = entry.name if entry.is_dir() else entry.stem
        key = stem.upper()
        if not CELL_KEY_RE.match(key) or key in seen:
            continue
        kind, src = _locate_cell_source(watch_dir, key, preferred_type=pref)
        if kind != "missing" and src is not None and src.is_file():
            seen.add(key)
            ready += 1
    return ready


def is_project_populated(
    project_dir: pathlib.Path,
    worker_run: dict[str, Any] | None = None,
) -> bool:
    """Return True iff project_dir has cells, generations/briefs, or an active run."""
    if _count_existing_ready_cells(project_dir) > 0:
        return True
    manifest = _read_manifest(project_dir)
    if manifest.get("generations") or manifest.get("briefs"):
        return True
    if str(manifest.get("status") or "").lower() == "running":
        return True
    phase = str((worker_run or {}).get("phase") or "idle").lower()
    return phase in ("planning", "working")


def _is_legacy_project_entry(entry: pathlib.Path) -> bool:
    if entry.name in ("grid_manifest.json", "replies.jsonl", "attachments"):
        return True
    if entry.name.startswith(".") or entry.name == "projects":
        return False
    stem = entry.name if entry.is_dir() else entry.stem
    if parse_cell_key(stem) is None:
        return False
    return bool(entry.is_dir() or entry.suffix.lower() in (".html", ".htm", ".svg"))


def _infer_project_artifact_type(project_dir: pathlib.Path, manifest: dict[str, Any]) -> str:
    m_type = str(manifest.get("artifact_type") or "").strip().lower()
    if m_type in ("svg", "logo", "logos"):
        return "svg"
    svg_cnt = 0
    html_cnt = 0
    if project_dir.is_dir():
        for entry in project_dir.iterdir():
            if entry.name.startswith("."):
                continue
            stem = entry.name if entry.is_dir() else entry.stem
            if parse_cell_key(stem) is None:
                continue
            if entry.is_dir():
                if (entry / "index.html").is_file() or any(not p.name.startswith(".") for p in entry.glob("*.html")):
                    html_cnt += 1
                elif (entry / "logo.svg").is_file() or any(not p.name.startswith(".") for p in entry.glob("*.svg")):
                    svg_cnt += 1
            else:
                suf = entry.suffix.lower()
                if suf == ".svg":
                    svg_cnt += 1
                elif suf in (".html", ".htm"):
                    html_cnt += 1
    if svg_cnt > 0 and html_cnt == 0:
        return "svg"
    return "html"


def _dir_mtime_bounds_ms(project_dir: pathlib.Path) -> tuple[int, int]:
    now_ms = int(time.time() * 1000)
    mtimes: list[int] = []
    if project_dir.is_dir():
        for entry in project_dir.iterdir():
            if entry.name.startswith("."):
                continue
            try:
                mtimes.append(int(entry.stat().st_mtime_ns // 1_000_000))
            except OSError:
                continue
    if not mtimes:
        return now_ms, now_ms
    return min(mtimes), max(mtimes)


def _merge_or_move_entry(src: pathlib.Path, dst: pathlib.Path) -> None:
    if not dst.exists():
        try:
            os.replace(src, dst)
            return
        except OSError:
            shutil.move(str(src), str(dst))
            return
    if src.is_dir() and dst.is_dir():
        for child in list(src.iterdir()):
            _merge_or_move_entry(child, dst / child.name)
        try:
            src.rmdir()
        except OSError:
            pass
    elif src.is_file() and dst.is_file():
        try:
            if src.stat().st_size == dst.stat().st_size:
                src.unlink(missing_ok=True)
        except OSError:
            pass


def _promote_or_resume_migration_locked(workspace_root: pathlib.Path) -> dict[str, Any]:
    """Promote flat workspace to multi-project layout or resume interrupted migration (caller holds projects_file_lock)."""
    root = pathlib.Path(workspace_root).expanduser().resolve()
    pjson_path = root / "projects.json"
    marker_path = root / ".migration_in_progress.json"

    if pjson_path.is_file():
        marker_path.unlink(missing_ok=True)
        existing = _read_projects_index(root)
        if existing is not None:
            return existing

    legacy_id = ""
    if marker_path.is_file():
        try:
            mdata = json.loads(marker_path.read_text(encoding="utf-8"))
            cand = str((mdata or {}).get("legacy_id") or "").strip()
            if cand and PROJECT_ID_RE.match(cand):
                legacy_id = cand
        except Exception:
            legacy_id = ""

    if not legacy_id:
        legacy_manifest = _read_manifest(root)
        legacy_topic = str(legacy_manifest.get("topic") or "Previous Workspace").strip() or "Previous Workspace"
        legacy_id = generate_project_id(legacy_topic)
        _atomic_write_json(marker_path, {"legacy_id": legacy_id})

    dest_dir = root / "projects" / legacy_id
    dest_dir.mkdir(parents=True, exist_ok=True)

    for entry in list(root.iterdir()):
        if not _is_legacy_project_entry(entry):
            continue
        _merge_or_move_entry(entry, dest_dir / entry.name)

    dest_manifest = _read_manifest(dest_dir)
    topic = str(dest_manifest.get("topic") or "Previous Workspace").strip() or "Previous Workspace"
    art_type = _infer_project_artifact_type(dest_dir, dest_manifest)
    created_at, updated_at = _dir_mtime_bounds_ms(dest_dir)
    if updated_at < created_at:
        updated_at = created_at

    projects_data: dict[str, Any] = {
        "schema_version": 1,
        "active_project_id": legacy_id,
        "legacy_default_id": legacy_id,
        "projects": [
            {
                "id": legacy_id,
                "topic": topic,
                "artifact_type": art_type,
                "created_at": created_at,
                "updated_at": updated_at,
            }
        ],
    }
    _atomic_write_json(pjson_path, projects_data)
    marker_path.unlink(missing_ok=True)
    return projects_data


def _append_new_project_locked(
    workspace_root: pathlib.Path,
    data: dict[str, Any],
    topic: str,
    eff_count: int,
    clean_art: str,
) -> tuple[str, pathlib.Path]:
    """Create a fresh project directory, initialize its manifest, and activate it in projects.json."""
    existing_ids = {str(p.get("id") or "") for p in (data.get("projects") or []) if isinstance(p, dict)}
    final_topic = str(topic or "").strip() or "New Project"
    new_id = generate_project_id(final_topic, existing_ids=existing_ids)
    new_dir = workspace_root / "projects" / new_id
    new_dir.mkdir(parents=True, exist_ok=True)

    now_ms = int(time.time() * 1000)
    max_existing_ts = max(
        (int(p.get("updated_at") or 0) for p in (data.get("projects") or []) if isinstance(p, dict)),
        default=0,
    )
    new_ts = max(now_ms, max_existing_ts + 1)
    with manifest_file_lock(new_dir):
        _atomic_write_json(
            new_dir / "grid_manifest.json",
            {
                "topic": final_topic,
                "count": eff_count,
                "artifact_type": clean_art,
                "status": "idle",
                "kept_keys": [],
            },
        )
    data.setdefault("projects", []).append(
        {
            "id": new_id,
            "topic": final_topic,
            "artifact_type": clean_art,
            "created_at": new_ts,
            "updated_at": new_ts,
        }
    )
    data["active_project_id"] = new_id
    _atomic_write_json(workspace_root / "projects.json", data)
    return new_id, new_dir


def create_project_in_workspace(
    workspace_root: pathlib.Path,
    topic: str = "",
    count: int = 16,
    artifact_type: str = "html",
) -> tuple[str, pathlib.Path]:
    """Promote workspace_root if needed and create/activate a fresh blank project directory."""
    root = pathlib.Path(workspace_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    clean_art = "svg" if str(artifact_type or "html").strip().lower() in ("svg", "logo", "logos") else "html"
    eff_count = max(1, min(16, int(count or 16)))
    with projects_file_lock(root):
        data = _promote_or_resume_migration_locked(root)
        return _append_new_project_locked(root, data, topic=topic, eff_count=eff_count, clean_art=clean_art)


def resolve_active_project_dir(root_dir: pathlib.Path) -> pathlib.Path:
    """Resolve active project directory for standalone CLI tools and snapshot export."""
    root = pathlib.Path(root_dir).expanduser().resolve()
    if (root / ".migration_in_progress.json").is_file():
        with projects_file_lock(root):
            _promote_or_resume_migration_locked(root)
    idx = _read_projects_index(root)
    if idx is not None:
        active_id = str(idx.get("active_project_id") or "").strip()
        if active_id and PROJECT_ID_RE.match(active_id):
            cand = root / "projects" / active_id
            if cand.is_dir():
                return cand
        entries = [e for e in (idx.get("projects") or []) if isinstance(e, dict)]
        entries.sort(
            key=lambda e: (
                -int(e.get("updated_at") or 0),
                -int(e.get("created_at") or 0),
                str(e.get("id") or ""),
            )
        )
        for entry in entries:
            pid = str(entry.get("id") or "").strip()
            if pid and PROJECT_ID_RE.match(pid):
                cand = root / "projects" / pid
                if cand.is_dir():
                    return cand
    return root


def _summarize_project_dir(
    project_dir: pathlib.Path,
    entry: dict[str, Any],
    worker_run: dict[str, Any] | None = None,
    active: bool = False,
    default_count: int = 16,
    precomputed_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute cached project summary metadata overlaid with live worker status."""
    now_ms = int(time.time() * 1000)
    pdir = pathlib.Path(project_dir).expanduser().resolve()
    pid = str(entry.get("id") or "default")
    manifest_path = pdir / "grid_manifest.json"
    try:
        dir_mtime_ns = int(pdir.stat().st_mtime_ns) if pdir.is_dir() else 0
    except OSError:
        dir_mtime_ns = 0
    try:
        manifest_mtime_ns = int(manifest_path.stat().st_mtime_ns) if manifest_path.is_file() else 0
    except OSError:
        manifest_mtime_ns = 0
    manifest_mtime_ms = manifest_mtime_ns // 1_000_000 if manifest_mtime_ns > 0 else 0

    if precomputed_state is not None:
        gens = precomputed_state.get("generations") or []
        latest_g = gens[-1] if gens else {}
        base = {
            "topic": str(precomputed_state.get("topic") or entry.get("topic") or "Parallel Design Exploration"),
            "gen_count": max(1, len(gens)),
            "ready_count": int(latest_g.get("ready_count") or 0),
            "slot_count": max(1, min(16, int(latest_g.get("count") or default_count or 16))),
            "artifact_type": "svg" if str(precomputed_state.get("artifact_type") or entry.get("artifact_type") or "html").lower() == "svg" else "html",
            "manifest_status": str(precomputed_state.get("status") or "").strip().lower(),
        }
    else:
        cache_key = (str(pdir), dir_mtime_ns, manifest_mtime_ns, int(default_count))
        with _PROJECT_SUMMARY_CACHE_GUARD:
            cached = _PROJECT_SUMMARY_CACHE.get(cache_key)
        if cached is not None:
            base = cached
        else:
            manifest = _read_manifest(pdir)
            st = scan_workspace_state(pdir, default_count=default_count, project_id=pid)
            gens = st.get("generations") or []
            latest_g = gens[-1] if gens else {}
            m_topic = str(manifest.get("topic") or entry.get("topic") or "Parallel Design Exploration").strip() or "Parallel Design Exploration"
            m_art = str(manifest.get("artifact_type") or entry.get("artifact_type") or "html").strip().lower()
            base = {
                "topic": m_topic,
                "gen_count": max(1, len(gens)),
                "ready_count": int(latest_g.get("ready_count") or 0),
                "slot_count": max(1, min(16, int(latest_g.get("count") or default_count or 16))),
                "artifact_type": "svg" if m_art == "svg" else "html",
                "manifest_status": str(manifest.get("status") or "").strip().lower(),
            }
            with _PROJECT_SUMMARY_CACHE_GUARD:
                if len(_PROJECT_SUMMARY_CACHE) > 512:
                    _PROJECT_SUMMARY_CACHE.clear()
                _PROJECT_SUMMARY_CACHE[cache_key] = base

    w_phase = str((worker_run or {}).get("phase") or "idle").strip().lower()
    if w_phase in ("planning", "working"):
        proj_status = "running"
    elif w_phase == "done":
        proj_status = "ready" if int(base["ready_count"]) > 0 else "idle"
    else:
        m_status = str(base.get("manifest_status") or "").strip().lower()
        if m_status == "running":
            proj_status = "running"
        elif m_status:
            proj_status = m_status
        else:
            proj_status = "ready" if int(base["ready_count"]) > 0 else "idle"

    created_at = int(entry.get("created_at") or manifest_mtime_ms or now_ms)
    entry_updated = int(entry.get("updated_at") or created_at)
    updated_at = max(entry_updated, manifest_mtime_ms)

    return {
        "id": pid,
        "topic": str(base["topic"]),
        "gen_count": int(base["gen_count"]),
        "ready_count": int(base["ready_count"]),
        "slot_count": int(base["slot_count"]),
        "artifact_type": str(base["artifact_type"]),
        "status": proj_status,
        "active": bool(active),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _format_timing_badge(timing: dict[str, Any], status: str, ready_count: int, total_count: int) -> str:
    workers = int(timing.get("workers") or 8)
    p_s = timing.get("plan_s")
    f_s = timing.get("flash_build_s")
    t_s = timing.get("total_s")
    if p_s is not None and f_s is not None and t_s is not None:
        return (
            f"Gemini Plan: {float(p_s):.1f}s · "
            f"{workers}x Flash Build: {float(f_s):.1f}s · "
            f"Total: {float(t_s):.1f}s"
        )
    if t_s is not None and int(workers) == 1:
        return f"1x Flash Revision: {float(t_s):.1f}s · {ready_count}/{total_count} ready"
    if status == "running":
        return f"Live Build Running · {ready_count}/{total_count} ready"
    return f"Studio Sheet Ready · {ready_count}/{total_count} slots"


def scan_workspace_state(
    watch_dir: pathlib.Path,
    default_count: int = 16,
    public_base_url: str = "",
    cell_ports: dict[str, int] | None = None,
    project_id: str = "default",
) -> dict[str, Any]:
    """Inspect watch_dir and return structured multi-generation Studio Sheet state."""
    watch_dir.mkdir(parents=True, exist_ok=True)
    clean_pid = str(project_id or "default").strip() or "default"
    quote_pid = urllib.parse.quote(clean_pid, safe="")
    manifest = _read_manifest(watch_dir)
    briefs_map: dict[str, Any] = manifest.get("briefs") or {}
    errors_map: dict[str, str] = manifest.get("errors") or {}
    revisions_map: dict[str, int] = manifest.get("revisions") or {}
    cell_times_map: dict[str, float] = manifest.get("cell_times_s") or {}
    lineage_edges: list[dict[str, Any]] = list(manifest.get("lineage_edges") or [])
    kept_keys_raw = manifest.get("kept_keys") or []
    kept_keys = [
        str(k).strip().upper()
        for k in kept_keys_raw
        if CELL_KEY_RE.match(str(k).strip().upper())
    ]
    generations_meta_raw = manifest.get("generations")
    generations_meta: dict[str, dict[str, Any]] = (
        {
            str(k): v
            for k, v in generations_meta_raw.items()
            if isinstance(v, dict) and str(k).isdigit() and 1 <= int(str(k)) <= MAX_GEN
        }
        if isinstance(generations_meta_raw, dict)
        else {}
    )
    timing: dict[str, Any] = dict(manifest.get("timing") or {})
    run_status = str(manifest.get("status") or "idle")
    raw_artifact_type = str(manifest.get("artifact_type") or "").strip().lower()
    artifact_type = (
        raw_artifact_type
        if raw_artifact_type in ("html", "svg")
        else _infer_project_artifact_type(watch_dir, manifest)
    )
    topic = str(manifest.get("topic") or "Parallel Design Exploration")

    configured_count = int(manifest.get("count") or default_count or 16)
    configured_count = max(1, min(16, configured_count))

    discovered_by_gen: dict[int, set[str]] = {1: set()}
    for entry in watch_dir.iterdir():
        if entry.name.startswith("."):
            continue
        stem = entry.name if entry.is_dir() else entry.stem
        m = CELL_KEY_RE.match(stem.upper())
        if m:
            gen_num = int(m.group(1))
            letter = m.group(2)
            discovered_by_gen.setdefault(gen_num, set()).add(letter)

    for key in list(briefs_map.keys()) + list(errors_map.keys()):
        m = CELL_KEY_RE.match(str(key).upper())
        if m:
            discovered_by_gen.setdefault(int(m.group(1)), set()).add(m.group(2))

    for g_key, g_meta in generations_meta.items():
        g_num = int(g_key)
        discovered_by_gen.setdefault(g_num, set())
        for sk in g_meta.get("slots") or []:
            sm = CELL_KEY_RE.match(str(sk).strip().upper())
            if sm and int(sm.group(1)) == g_num:
                discovered_by_gen[g_num].add(sm.group(2))

    now_s = time.time()
    generations_out: list[dict[str, Any]] = []
    seen_edges = {(e.get("from"), e.get("to")) for e in lineage_edges if isinstance(e, dict)}
    has_explicit_gen_meta = bool(generations_meta)

    for gen_num in sorted(discovered_by_gen.keys()):
        found_letters = discovered_by_gen[gen_num]
        g_meta = generations_meta.get(str(gen_num))
        raw_slots = g_meta.get("slots") if isinstance(g_meta, dict) else None
        slot_keys: list[str] = []
        if isinstance(raw_slots, list) and raw_slots:
            for raw_sk in raw_slots:
                sk = str(raw_sk or "").strip().upper()
                if CELL_KEY_RE.match(sk) and sk not in slot_keys:
                    slot_keys.append(sk)
            # Include any on-disk cells for this generation whose letter is outside recorded slots.
            used_slots = len(slot_keys)
            for ch in sorted(found_letters):
                cand = f"{gen_num}{ch}"
                ch_idx = ALL_LETTERS.index(ch)
                if cand not in slot_keys and ch_idx >= used_slots:
                    slot_keys.append(cand)
            gen_kept_keys = [
                str(k).strip().upper()
                for k in (g_meta.get("kept_keys") or [])
                if CELL_KEY_RE.match(str(k).strip().upper())
            ]
            gen_target_keys = [
                str(k).strip().upper()
                for k in (g_meta.get("target_keys") or [])
                if CELL_KEY_RE.match(str(k).strip().upper())
            ]
            parent_gen = g_meta.get("parent_gen")
            gen_count = max(1, min(16, len(slot_keys)))
            slot_keys = slot_keys[:gen_count]
        else:
            max_letter_idx = max((ALL_LETTERS.index(ch) + 1 for ch in found_letters), default=0)
            gen_count = max(configured_count if gen_num == 1 else max_letter_idx, max_letter_idx)
            gen_count = max(1, min(16, gen_count))
            slot_keys = [f"{gen_num}{ALL_LETTERS[i]}" for i in range(gen_count)]
            gen_kept_keys = [] if has_explicit_gen_meta else [k for k in kept_keys if k in slot_keys]
            gen_target_keys = list(slot_keys)
            parent_gen = (gen_num - 1) if gen_num > 1 else None

        gen_kept_set = set(gen_kept_keys)
        layout = compute_grid_layout(
            gen_count,
            preset=manifest.get("preset") if gen_num == 1 else None,
            auto_fit=bool(manifest.get("auto_fit", False)),
        )

        cells_out: list[dict[str, Any]] = []
        for idx, key in enumerate(slot_keys):
            slot_letter = ALL_LETTERS[idx] if idx < len(ALL_LETTERS) else key[-1]
            km = CELL_KEY_RE.match(key)
            origin_gen = int(km.group(1)) if km else gen_num
            carried_over = origin_gen != gen_num
            is_kept_cell = key in gen_kept_set
            b_meta = briefs_map.get(key) or {}
            default_name = DEFAULT_STYLE_NAMES[idx % len(DEFAULT_STYLE_NAMES)]
            name = str(b_meta.get("name") or default_name)
            parent = b_meta.get("parent")
            if is_kept_cell and carried_over:
                lineage = f"Kept from Gen {origin_gen}"
            elif carried_over:
                lineage = f"Carried from Gen {origin_gen}"
            elif b_meta.get("lineage"):
                lineage = str(b_meta["lineage"])
            elif parent:
                lineage = f"from {parent}"
            elif gen_num == 1:
                lineage = "Gen 1 seed"
            elif gen_kept_keys:
                keep_hint = ", ".join(gen_kept_keys[:3])
                lineage = f"inspired by {keep_hint}"
            else:
                lineage = f"from {gen_num - 1}{slot_letter}"
            if parent and (parent, key) not in seen_edges:
                lineage_edges.append({"from": parent, "to": key, "lineage": lineage})
                seen_edges.add((parent, key))

            kind, src_path = _locate_cell_source(watch_dir, key, preferred_type=artifact_type)
            status = "pending"
            recovered = False
            mtime_ns = 0
            size_bytes = 0
            accent = str(b_meta.get("accent") or "")

            if src_path is not None and src_path.is_file():
                try:
                    st = src_path.stat()
                    mtime_ns = int(st.st_mtime_ns)
                    size_bytes = int(st.st_size)
                    raw_txt = src_path.read_text(encoding="utf-8", errors="replace")
                    low_txt = raw_txt.lower()
                    age_s = max(0.0, now_s - st.st_mtime)
                    is_complete = ("</svg>" in low_txt) if kind == "svg" else ("</html>" in low_txt)
                    if not b_meta.get("name") and kind in ("html", "svg"):
                        m_title = re.search(r"<title[^>]*>([^<]{2,96})</title>", raw_txt, re.IGNORECASE)
                        if m_title:
                            extracted_title = html.unescape(m_title.group(1)).strip()
                            extracted_title = re.sub(r"^[1-9]\d?[A-P]\s*[·:\-\|]\s*", "", extracted_title).strip()
                            if extracted_title:
                                name = extracted_title[:60]
                    if not accent and kind == "html":
                        m_acc = re.search(
                            r'<meta[^>]+name=["\']fdg-accent["\'][^>]+content=["\'](#[0-9a-f]{3,8})["\']',
                            raw_txt,
                            re.IGNORECASE,
                        )
                        if m_acc:
                            accent = m_acc.group(1)
                    if not is_complete and age_s < 0.25:
                        status = "streaming"
                    else:
                        _, recovered = recover_markup(
                            raw_txt,
                            kind="svg" if kind == "svg" else "html",
                            title=f"{key} {name}",
                        )
                        status = "ready"
                        if kind == "html" and "<!doctype html>" not in low_txt and "<html" not in low_txt:
                            kind = "component"
                except OSError:
                    status = "pending"
            elif key in errors_map:
                status = "error"

            preview_url = f"/sites/{key}/?p={quote_pid}"
            if mtime_ns:
                preview_url = f"/sites/{key}/?p={quote_pid}&v={mtime_ns}"

            open_url = f"/sites/{key}/?p={quote_pid}"
            cell_port = (cell_ports or {}).get(key)
            if cell_port and public_base_url:
                parsed_base = urllib.parse.urlsplit(public_base_url)
                host_only = parsed_base.hostname or "127.0.0.1"
                scheme = parsed_base.scheme or "http"
                open_url = f"{scheme}://{host_only}:{cell_port}/"
            elif public_base_url:
                open_url = public_base_url.rstrip("/") + f"/sites/{key}/?p={quote_pid}"

            cells_out.append(
                {
                    "key": key,
                    "gen": gen_num,
                    "origin_gen": origin_gen,
                    "letter": slot_letter,
                    "slot_letter": slot_letter,
                    "v_alias": f"v{idx + 1}",
                    "name": name,
                    "accent": accent,
                    "kind": kind if status == "ready" else artifact_type,
                    "status": status,
                    "kept": is_kept_cell,
                    "carried_over": carried_over,
                    "kept_from_gen": origin_gen if (is_kept_cell and carried_over) else None,
                    "recovered": recovered,
                    "parent": parent,
                    "lineage": lineage,
                    "revision": int(revisions_map.get(key) or 0),
                    "mtime_ns": mtime_ns,
                    "size_bytes": size_bytes,
                    "preview_url": preview_url,
                    "open_url": open_url,
                    "raw_svg_url": f"/sites/{key}/logo.svg?p={quote_pid}" if kind == "svg" else None,
                    "cell_port": cell_port,
                    "arrived_s": cell_times_map.get(key),
                    "error": errors_map.get(key),
                }
            )

        ready_in_gen = sum(1 for c in cells_out if c["status"] == "ready")
        own_ready_in_gen = sum(1 for c in cells_out if c["status"] == "ready" and c["origin_gen"] == gen_num)
        kept_in_gen_cnt = len(gen_kept_keys)
        new_in_gen_cnt = max(0, gen_count - kept_in_gen_cnt)
        default_summary = (
            f"{kept_in_gen_cnt} kept · {new_in_gen_cnt} new"
            if kept_in_gen_cnt > 0
            else (f"{gen_count} Variations" if gen_num == 1 else f"Derived Gen {gen_num}")
        )
        summary_label = str(manifest.get(f"gen_{gen_num}_summary") or default_summary)
        generations_out.append(
            {
                "gen": gen_num,
                "label": f"Gen {gen_num}",
                "summary": summary_label,
                "count": gen_count,
                "ready_count": ready_in_gen,
                "own_ready_count": own_ready_in_gen,
                "kept_count": kept_in_gen_cnt,
                "kept_keys": list(gen_kept_keys),
                "slots": list(slot_keys),
                "target_keys": list(gen_target_keys),
                "parent_gen": parent_gen,
                "layout": layout,
                "cells": cells_out,
            }
        )

    tree_info = derive_generation_tree(generations_out)
    generations_out = tree_info["generations"]
    for g_out in generations_out:
        g_num = int(g_out["gen"])
        g_parent = g_out.get("parent_gen")
        path_set = set(g_out.get("path") or [g_num])
        g_kept_keys = list(g_out.get("kept_keys") or [])
        for cell in g_out.get("cells") or []:
            origin_gen = int(cell.get("origin_gen") or g_num)
            origin_on_path = origin_gen in path_set
            cell["origin_on_path"] = origin_on_path
            if cell.get("kept") and cell.get("carried_over"):
                cell["lineage"] = (
                    f"Kept from Gen {origin_gen}"
                    if origin_on_path
                    else f"Kept from Gen {origin_gen} \u2197"
                )
            elif not cell.get("carried_over") and not cell.get("parent"):
                b_meta = briefs_map.get(cell.get("key") or "") or {}
                if not b_meta.get("lineage") and g_num > 1 and not g_kept_keys:
                    cell["lineage"] = f"from Gen {g_parent}" if g_parent is not None else "Gen 1 seed"

    latest_gen = generations_out[-1]
    existing_ready = _count_existing_ready_cells(watch_dir, preferred_type=artifact_type)
    badge_text = _format_timing_badge(timing, run_status, latest_gen["ready_count"], latest_gen["count"])
    timing_out = {
        "plan_s": timing.get("plan_s"),
        "flash_build_s": timing.get("flash_build_s"),
        "total_s": timing.get("total_s"),
        "workers": int(timing.get("workers") or 8),
        "t_first_brief_s": timing.get("t_first_brief_s"),
        "t_first_site_s": timing.get("t_first_site_s"),
        "badge_text": badge_text,
    }

    replies_list: list[dict[str, Any]] = []
    replies_path = watch_dir / "replies.jsonl"
    if replies_path.is_file():
        for raw_ln in replies_path.read_text(encoding="utf-8", errors="replace").splitlines()[-12:]:
            raw_ln = raw_ln.strip()
            if not raw_ln:
                continue
            try:
                replies_list.append(json.loads(raw_ln))
            except Exception:
                continue
    replies_list.reverse()

    return {
        "project_id": clean_pid,
        "server_now_ms": int(time.time() * 1000),
        "topic": topic,
        "status": run_status,
        "artifact_type": artifact_type,
        "watch_dir": str(watch_dir),
        "existing_ready_count": existing_ready,
        "kept_keys": kept_keys,
        "has_branches": tree_info["has_branches"],
        "max_gen": tree_info["max_gen"],
        "gen_cap": MAX_GEN,
        "parent_gen": latest_gen.get("parent_gen"),
        "path": list(latest_gen.get("path") or [latest_gen["gen"]]),
        "timing": timing_out,
        "generations": generations_out,
        "lineage_edges": lineage_edges,
        "recent_replies": replies_list,
    }


def _collect_existing_cell_keys(state: dict[str, Any] | None) -> set[str]:
    """Return all valid cell keys present across `state['generations']`."""
    keys: set[str] = set()
    if not isinstance(state, dict):
        return keys
    for g in state.get("generations") or []:
        if not isinstance(g, dict):
            continue
        g_num = int(g.get("gen") or 1)
        g_slots = g.get("slots") or []
        g_cells = g.get("cells") or []
        for sk in g_slots:
            parsed = parse_cell_key(sk)
            if parsed:
                keys.add(f"{parsed[0]}{parsed[1]}")
        for c in g_cells:
            if isinstance(c, dict):
                parsed = parse_cell_key(c.get("key"))
                if parsed:
                    keys.add(f"{parsed[0]}{parsed[1]}")
        if not g_slots and not g_cells:
            cnt = max(0, min(16, int(g.get("count") or 0)))
            for i in range(cnt):
                keys.add(f"{g_num}{ALL_LETTERS[i]}")
    return keys


def extract_reply_cell_tags(
    message: str,
    gen: int = 1,
    count: int = 16,
    state: dict[str, Any] | None = None,
) -> list[str]:
    """Extract ordered unique cell IDs (`@1A..@99P`, verified bare keys, or `@V1..@V16`)."""
    seen: list[str] = []
    clamped_gen = max(1, min(MAX_GEN, int(gen or 1)))
    clamped_count = max(1, min(16, int(count or 16)))
    raw_text = str(message or "")
    has_state_gens = isinstance(state, dict) and bool(state.get("generations"))
    existing_keys = _collect_existing_cell_keys(state) if has_state_gens else set()

    for match in REPLY_TAG_TOKEN_RE.finditer(raw_text):
        has_at = bool(match.group(1))
        raw_tok = match.group(2).upper()
        resolved = ""
        parsed = parse_cell_key(raw_tok)
        if parsed is not None:
            g_num, letter = parsed
            norm_key = f"{g_num}{letter}"
            if has_at:
                resolved = norm_key
            else:
                if has_state_gens:
                    exists = norm_key in existing_keys
                else:
                    exists = g_num <= clamped_gen and ALL_LETTERS.index(letter) < clamped_count
                if exists:
                    before_ctx = raw_text[: match.start(2)]
                    after_ctx = raw_text[match.end(2) :]
                    unit_blocked = bool(
                        BARE_UNIT_AFTER_RE.search(after_ctx)
                        or BARE_UNIT_BEFORE_RE.search(before_ctx)
                    )
                    if not unit_blocked:
                        resolved = norm_key
        elif raw_tok.startswith("V") and has_at and raw_tok[1:].isdigit():
            v_idx = int(raw_tok[1:])
            if 1 <= v_idx <= clamped_count:
                resolved = f"{clamped_gen}{ALL_LETTERS[v_idx - 1]}"
        if resolved and resolved not in seen:
            seen.append(resolved)
    return seen


def has_keep_intent(message: str) -> bool:
    """Return True when the user's message asks to keep/preserve tagged cards and regenerate the rest."""
    return bool(KEEP_INTENT_RE.search(str(message or "")))


def _has_active_workers_for_gen(state: dict[str, Any], gen_num: int) -> bool:
    """Return True when non-handoff workers are actively running on `gen_num`."""
    wr = state.get("worker_run") if isinstance(state, dict) else None
    if not isinstance(wr, dict):
        return False
    phase = str(wr.get("phase") or "idle").strip().lower()
    if phase not in ("planning", "working"):
        return False
    if bool(wr.get("staged_handoff")):
        return False
    workers = wr.get("workers") or []
    if isinstance(workers, list) and workers:
        for w in workers:
            if not isinstance(w, dict):
                continue
            st = str(w.get("status") or "").strip().upper()
            if st in ("DONE", "ERROR"):
                continue
            parsed = parse_cell_key(w.get("key"))
            if parsed and parsed[0] == gen_num:
                return True
        return False
    for tk in wr.get("targets") or []:
        parsed = parse_cell_key(tk)
        if parsed and parsed[0] == gen_num:
            return True
    return False


def resolve_reply_plan(
    payload: dict[str, Any],
    state: dict[str, Any],
    default_count: int = 16,
) -> dict[str, Any]:
    """Classify a user reply into generate, blocked, keep_and_regenerate, revise, regenerate_all, or branch_all."""
    scope = str(payload.get("scope") or "All 16").strip()
    message = str(payload.get("message") or payload.get("formatted") or "").strip()
    tree = derive_generation_tree(list(state.get("generations") or []))
    generations = tree["generations"]
    by_num = tree["by_num"]
    existing_nums = [int(g["gen"]) for g in generations]
    existing_set = set(existing_nums)
    max_existing_gen = tree["max_gen"]

    req_gen_raw = payload.get("gen")
    req_gen_provided = req_gen_raw is not None and str(req_gen_raw).strip() != ""
    if req_gen_provided:
        req_gen = max(1, min(MAX_GEN, int(req_gen_raw)))
        active_gen = req_gen if req_gen in existing_set else (existing_nums[-1] if existing_nums else req_gen)
    else:
        active_gen = max_existing_gen

    gen_obj = by_num.get(active_gen) or (generations[-1] if generations else None)
    if gen_obj is not None:
        active_gen = int(gen_obj["gen"])
    latest_gen_obj = by_num.get(max_existing_gen)

    gen1_count = int(generations[0].get("count") or default_count or 16) if generations else int(default_count or 16)
    requested_count = int(payload.get("count") or 0)
    if requested_count > 0:
        slot_count = max(1, min(16, requested_count))
    else:
        gen_count = int((gen_obj or {}).get("count") or 0)
        slot_count = max(1, min(16, max(gen_count, gen1_count, 1)))

    total_ready = int(state.get("existing_ready_count") or 0)
    if total_ready == 0 and generations:
        total_ready = sum(
            1
            for g in generations
            for c in (g.get("cells") or [])
            if c.get("status") == "ready"
        )

    # Mode 1: Workspace has 0 ready cells -> initial full generation.
    if total_ready == 0:
        targets = [f"1{ALL_LETTERS[i]}" for i in range(slot_count)]
        return {
            "mode": "generate",
            "keep": [],
            "targets": targets,
            "slots": list(targets),
            "target_gen": 1,
            "parent_gen": None,
            "instruction": message,
        }

    # Gather tagged cells across ALL generations (from explicit keep_keys, tags, scope, and message).
    explicit_keep = []
    for raw_k in payload.get("keep_keys") or []:
        parsed_k = parse_cell_key(raw_k)
        if parsed_k:
            norm = f"{parsed_k[0]}{parsed_k[1]}"
            if norm not in explicit_keep:
                explicit_keep.append(norm)

    tagged: list[str] = list(explicit_keep)
    for raw_t in payload.get("tags") or []:
        parsed_t = parse_cell_key(raw_t)
        if parsed_t:
            norm = f"{parsed_t[0]}{parsed_t[1]}"
            if norm not in tagged:
                tagged.append(norm)
    parsed_scope = parse_cell_key(scope)
    if parsed_scope:
        norm_scope = f"{parsed_scope[0]}{parsed_scope[1]}"
        if norm_scope not in tagged:
            tagged.append(norm_scope)
    for k in extract_reply_cell_tags(message, gen=active_gen, count=slot_count, state=state):
        if k not in tagged:
            tagged.append(k)
    if not tagged and not scope.lower().startswith("all"):
        for k in extract_reply_cell_tags(scope, gen=active_gen, count=slot_count, state=state):
            if k not in tagged:
                tagged.append(k)

    # Cautious branch-source phrasing and explicit next-gen intent (never overwrites an existing gen).
    from_gen_requested = extract_from_gen(message)
    from_gen_valid: int | None = None
    notice = ""
    if from_gen_requested is not None:
        if from_gen_requested in existing_set:
            from_gen_valid = from_gen_requested
        else:
            notice = f"Gen {from_gen_requested} does not exist. Using Gen {active_gen}."
    wants_next_gen = bool(NEXT_GEN_RE.search(message))

    explicit_parent_gen: int | None = None
    raw_parent = payload.get("parent_gen")
    if raw_parent is not None and str(raw_parent).strip() != "":
        try:
            pg_int = int(raw_parent)
            if pg_int in existing_set:
                explicit_parent_gen = pg_int
        except (TypeError, ValueError):
            explicit_parent_gen = None

    def _gen_has_own_ready(gen_dict: dict[str, Any] | None) -> bool:
        if not isinstance(gen_dict, dict):
            return False
        g_num = int(gen_dict.get("gen") or 1)
        if "own_ready_count" in gen_dict:
            return int(gen_dict.get("own_ready_count") or 0) > 0
        for cell in gen_dict.get("cells") or []:
            if cell.get("status") != "ready":
                continue
            parsed_c = parse_cell_key(cell.get("key"))
            if parsed_c and parsed_c[0] == g_num:
                return True
        return False

    def _slots_of(g_dict: dict[str, Any] | None) -> list[str]:
        if not isinstance(g_dict, dict):
            return []
        if isinstance(g_dict.get("slots"), list) and g_dict["slots"]:
            return [str(s).strip().upper() for s in g_dict["slots"] if str(s).strip()]
        return [str(c.get("key") or "").strip().upper() for c in (g_dict.get("cells") or []) if c.get("key")]

    def _resolve_base(keep_list: list[str]) -> int:
        # 1. Explicit parent_gen in payload (validated in existing_set)
        if explicit_parent_gen is not None:
            return explicit_parent_gen
        # 2. Cautious branch-source regex in prompt text
        if from_gen_valid is not None:
            return from_gen_valid
        # 3. Cross-tab @card parent inference (plus staged-handoff continuity when gen was omitted)
        if keep_list:
            if (
                not req_gen_provided
                and latest_gen_obj is not None
                and max_existing_gen > 1
                and not _gen_has_own_ready(latest_gen_obj)
                and not _has_active_workers_for_gen(state, max_existing_gen)
                and latest_gen_obj.get("parent_gen") in existing_set
            ):
                staged_slots = set(_slots_of(latest_gen_obj))
                parent_slots = set(_slots_of(by_num.get(int(latest_gen_obj["parent_gen"]))))
                if all(k in staged_slots or k in parent_slots for k in keep_list):
                    return int(latest_gen_obj["parent_gen"])
            active_slots_set = set(_slots_of(gen_obj))
            if all(k in active_slots_set for k in keep_list):
                return active_gen
            origins = {parse_cell_key(k)[0] for k in keep_list if parse_cell_key(k) is not None}
            if len(origins) == 1:
                only_origin = next(iter(origins))
                if only_origin in existing_set:
                    return only_origin
        # 4. Active gen on screen (fallback: max_existing_gen)
        return active_gen

    def _can_reuse_staged_gen(resolved_base: int) -> bool:
        return bool(
            max_existing_gen > 1
            and latest_gen_obj is not None
            and not _gen_has_own_ready(latest_gen_obj)
            and not _has_active_workers_for_gen(state, max_existing_gen)
            and latest_gen_obj.get("parent_gen") == resolved_base
        )

    def _blocked_plan() -> dict[str, Any]:
        return {
            "mode": "blocked",
            "reason": "gen_cap",
            "keep": [],
            "targets": [],
            "slots": [],
            "target_gen": None,
            "parent_gen": None,
            "instruction": message,
            "notice": f"Generation limit ({MAX_GEN}) reached. Reset the grid to continue.",
        }

    # Mode 2: Cards tagged + keep/branch/next-gen intent -> keep_and_regenerate
    explicit_keep_mode = str(payload.get("mode") or "").strip().lower() == "keep_and_regenerate"
    if tagged and (
        explicit_keep_mode
        or bool(explicit_keep)
        or has_keep_intent(message)
        or wants_next_gen
        or from_gen_requested is not None
    ):
        explicit_targets: list[str] = []
        if explicit_keep:
            keep = list(explicit_keep)
        else:
            split_m = re.search(
                r"\b(?:regenerate|replace|rewrite|restyle|redesign|recreate|revise|remake|refresh|update|redo|change|edit|modify)\b",
                message,
                flags=re.IGNORECASE,
            ) or re.search(r"\bfor\b", message, flags=re.IGNORECASE)
            if split_m is not None:
                before_tags = extract_reply_cell_tags(message[: split_m.start()], gen=active_gen, count=slot_count, state=state)
                after_tags = extract_reply_cell_tags(message[split_m.end() :], gen=active_gen, count=slot_count, state=state)
                if before_tags:
                    keep = list(before_tags)
                    keep_set_tmp = set(keep)
                    explicit_targets = [k for k in after_tags if k not in keep_set_tmp]
                else:
                    keep = list(tagged)
            else:
                keep = list(tagged)

        resolved_base = _resolve_base(keep)
        reusing_staged = _can_reuse_staged_gen(resolved_base)
        if reusing_staged:
            target_gen = max_existing_gen
        else:
            if max_existing_gen >= MAX_GEN:
                return _blocked_plan()
            target_gen = max_existing_gen + 1

        parent_gen = resolved_base
        source_obj = by_num.get(parent_gen) or gen_obj
        source_slots = _slots_of(source_obj)

        explicit_letters: list[str] | None = None
        if explicit_targets:
            explicit_letters = []
            for ek in explicit_targets:
                parsed_ek = parse_cell_key(ek)
                if parsed_ek and parsed_ek[1] not in explicit_letters:
                    explicit_letters.append(parsed_ek[1])

        slots, targets, clean_keep = build_generation_slots(
            next_gen=target_gen,
            slot_count=slot_count,
            keep_keys=keep,
            source_slots=source_slots,
            explicit_target_letters=explicit_letters,
        )
        out_plan: dict[str, Any] = {
            "mode": "keep_and_regenerate",
            "keep": clean_keep,
            "targets": targets,
            "slots": slots,
            "target_gen": target_gen,
            "parent_gen": parent_gen,
            "instruction": message,
        }
        if notice:
            out_plan["notice"] = notice
        return out_plan

    # Mode 3: Cards tagged WITHOUT keep intent -> targeted revise in place.
    if tagged:
        parsed_first = parse_cell_key(tagged[0])
        rev_gen = parsed_first[0] if parsed_first else active_gen
        out_rev: dict[str, Any] = {
            "mode": "revise",
            "keep": [],
            "targets": list(tagged),
            "slots": [],
            "target_gen": rev_gen,
            "parent_gen": None,
            "instruction": message,
        }
        if notice:
            out_rev["notice"] = notice
        return out_rev

    # Mode 4: No cell tags -> regenerate_all (newest childless in-place) OR branch_all (new gen M+1).
    resolved_base = _resolve_base([])
    base_obj = by_num.get(resolved_base)
    can_inplace = (
        resolved_base == max_existing_gen
        and base_obj is not None
        and not (base_obj.get("children") or [])
        and not wants_next_gen
        and from_gen_requested is None
        and explicit_parent_gen is None
    )
    if can_inplace and base_obj is not None:
        existing_slots = _slots_of(base_obj)
        existing_kept = [
            f"{p[0]}{p[1]}"
            for p in (parse_cell_key(k) for k in (base_obj.get("kept_keys") or []))
            if p is not None
        ]
        kept_set = set(existing_kept)
        if not existing_slots:
            existing_slots = [f"{max_existing_gen}{ALL_LETTERS[i]}" for i in range(slot_count)]
        elif len(existing_slots) < slot_count:
            for i in range(len(existing_slots), slot_count):
                cand = f"{max_existing_gen}{ALL_LETTERS[i]}"
                if cand not in existing_slots:
                    existing_slots.append(cand)
        own_targets = [
            sk
            for sk in existing_slots
            if (parse_cell_key(sk) or (0, ""))[0] == max_existing_gen and sk not in kept_set
        ]
        out_inplace: dict[str, Any] = {
            "mode": "regenerate_all",
            "keep": existing_kept,
            "targets": own_targets,
            "slots": list(existing_slots),
            "target_gen": max_existing_gen,
            "parent_gen": base_obj.get("parent_gen"),
            "instruction": message,
        }
        if notice:
            out_inplace["notice"] = notice
        return out_inplace

    # Branch to a new generation from resolved_base without overwriting existing gens!
    reusing_staged = _can_reuse_staged_gen(resolved_base)
    if reusing_staged:
        target_gen = max_existing_gen
    else:
        if max_existing_gen >= MAX_GEN:
            return _blocked_plan()
        target_gen = max_existing_gen + 1

    targets = [f"{target_gen}{ALL_LETTERS[i]}" for i in range(slot_count)]
    out_branch: dict[str, Any] = {
        "mode": "branch_all",
        "keep": [],
        "targets": targets,
        "slots": list(targets),
        "target_gen": target_gen,
        "parent_gen": resolved_base,
        "instruction": message,
    }
    if notice:
        out_branch["notice"] = notice
    return out_branch


def normalize_reply_dispatch_mode(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize Send (--now) vs Queue (--queue) dispatch mode from a reply payload."""
    raw_mode = str(payload.get("dispatch_mode") or payload.get("send_mode") or "").strip().lower()
    raw_flag = str(payload.get("cli_flag") or "").strip().lower()
    is_queue = (
        raw_mode == "queue"
        or raw_flag == "--queue"
        or bool(payload.get("queue") is True)
        or (payload.get("now") is False and raw_mode != "now")
    )
    if is_queue:
        return {
            "dispatch_mode": "queue",
            "now": False,
            "queue": True,
            "cli_flag": "--queue",
        }
    return {
        "dispatch_mode": "now",
        "now": True,
        "queue": False,
        "cli_flag": "--now",
    }


def _infer_attachment_kind(file_name: str, mime_type: str) -> str:
    low_mime = (mime_type or "").lower()
    low_name = (file_name or "").lower()
    if low_mime.startswith("audio/") or low_name.endswith((".wav", ".webm", ".mp3", ".m4a", ".ogg", ".aac", ".flac")):
        return "audio"
    if low_mime.startswith("image/") or low_name.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif")):
        return "image"
    return "file"


def save_reply_attachments(
    watch_dir: pathlib.Path,
    raw_attachments: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Decode and persist base64 image, audio, or file attachments safely under watch_dir/attachments."""
    if not raw_attachments or not isinstance(raw_attachments, list):
        return []
    att_dir = pathlib.Path(watch_dir).resolve() / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    saved_out: list[dict[str, Any]] = []
    ts_ms = int(time.time() * 1000)

    for idx, item in enumerate(raw_attachments[:16]):
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("name") or f"attachment_{idx + 1}").strip()
        base_only = pathlib.PurePath(raw_name.replace("\\", "/")).name
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", base_only).lstrip(".") or f"attachment_{idx + 1}"
        mime_type = str(item.get("mime_type") or item.get("mimeType") or "").split(";")[0].strip().lower()
        data_url = str(item.get("data_url") or item.get("dataUrl") or "").strip()
        data_b64 = str(item.get("data_b64") or item.get("dataB64") or "").strip()

        if data_url.startswith("data:") and ";base64," in data_url:
            header, b64_part = data_url.split(";base64,", 1)
            parsed_mime = header[len("data:") :].split(";")[0].strip().lower()
            if parsed_mime and not mime_type:
                mime_type = parsed_mime
            if not data_b64:
                data_b64 = b64_part.strip()

        if not mime_type:
            guessed, _ = mimetypes.guess_type(safe_name)
            mime_type = (guessed or "application/octet-stream").lower()

        raw_bytes = b""
        if data_b64:
            try:
                raw_bytes = base64.b64decode(data_b64, validate=False)
            except Exception:
                raw_bytes = b""
        if len(raw_bytes) > MAX_ATTACHMENT_BYTES:
            raw_bytes = raw_bytes[:MAX_ATTACHMENT_BYTES]

        kind = str(item.get("kind") or "").strip().lower()
        if kind not in ("image", "audio", "file"):
            kind = _infer_attachment_kind(safe_name, mime_type)

        dest_path = (att_dir / f"att_{ts_ms}_{idx + 1}_{safe_name}").resolve()
        if not dest_path.is_relative_to(att_dir):
            continue
        if raw_bytes:
            dest_path.write_bytes(raw_bytes)
        elif not dest_path.exists():
            dest_path.write_bytes(b"")

        dur_s = item.get("duration_s") or item.get("duration_sec")
        dur_label = _sanitize_copy(str(item.get("duration_label") or "")).strip()
        entry: dict[str, Any] = {
            "name": safe_name,
            "mime_type": mime_type,
            "kind": kind,
            "size": len(raw_bytes) if raw_bytes else int(item.get("size") or 0),
            "saved_path": str(dest_path),
        }
        if dur_s is not None:
            try:
                entry["duration_s"] = int(round(float(dur_s)))
            except Exception:
                pass
        if dur_label:
            entry["duration_label"] = dur_label
        saved_out.append(entry)

    return saved_out


def format_reply_message(payload: dict[str, Any]) -> str:
    """Format a cell or grid-wide reply cleanly for the main thread."""
    explicit = str(payload.get("formatted") or "").strip()
    if explicit:
        return explicit
    scope = str(payload.get("scope") or "All 16").strip()
    message = str(payload.get("message") or "").strip()
    name = str(payload.get("name") or "").strip()
    gen = int(payload.get("gen") or 1)
    raw_atts = payload.get("attachments") or payload.get("media") or []
    if not message and isinstance(raw_atts, list) and raw_atts:
        att_names = [
            _sanitize_copy(str((a.get("name") if isinstance(a, dict) else a) or "attachment")).strip()
            for a in raw_atts
            if a
        ]
        if att_names:
            message = f"[Attached: {', '.join(att_names)}]"

    if CELL_KEY_RE.match(scope.upper()):
        prefix = f"[{scope.upper()} · {name}]" if name else f"[{scope.upper()}]"
        return f"{prefix} {message}".strip()
    if scope.lower().startswith("all"):
        tagged = extract_reply_cell_tags(message, gen=gen, count=16)
        if len(tagged) == 1:
            prefix = f"[{tagged[0]} · {name}]" if name else f"[{tagged[0]}]"
            return f"{prefix} {message}".strip()
        if len(tagged) > 1:
            return f"[{', '.join(tagged)}] {message}".strip()
        return f"[{scope} · Gen {gen}] {message}".strip()
    return f"[{scope}] {message}".strip()


def dispatch_reply(
    watch_dir: pathlib.Path,
    payload: dict[str, Any],
    conversation_id: str = "",
    standalone: bool = False,
) -> dict[str, Any]:
    """Persist user reply to replies.jsonl cleanly for local queue or live runner execution."""
    watch_dir.mkdir(parents=True, exist_ok=True)
    raw_atts = payload.get("attachments") if isinstance(payload.get("attachments"), list) else (
        payload.get("media") if isinstance(payload.get("media"), list) else []
    )
    saved_attachments = save_reply_attachments(watch_dir, raw_atts)
    formatted = format_reply_message(payload)
    scope = str(payload.get("scope") or "All").strip()
    message = str(payload.get("message") or "").strip()
    if not message and not payload.get("formatted") and not saved_attachments:
        return {"ok": False, "error": "Reply message is empty"}

    mode_info = normalize_reply_dispatch_mode(payload)
    chosen_model = _sanitize_copy(str(payload.get("model") or DEFAULT_DOCK_MODEL)).strip() or DEFAULT_DOCK_MODEL

    manifest = _read_manifest(watch_dir)
    target_cid = ""
    if not standalone:
        target_cid = (
            conversation_id.strip()
            or str(manifest.get("conversation_id") or "").strip()
        )

    reply_id = f"rep-{int(time.time() * 1000)}-{os.getpid()}"
    raw_gen = payload.get("gen")
    resolved_gen: int | None = None
    if raw_gen is not None and str(raw_gen).strip() != "":
        try:
            resolved_gen = max(1, min(MAX_GEN, int(raw_gen)))
        except (TypeError, ValueError):
            resolved_gen = None
    raw_parent = payload.get("parent_gen")
    resolved_parent: int | None = None
    if raw_parent is not None and str(raw_parent).strip() != "":
        try:
            resolved_parent = max(1, min(MAX_GEN, int(raw_parent)))
        except (TypeError, ValueError):
            resolved_parent = None
    raw_tags = [
        f"{p[0]}{p[1]}"
        for p in (parse_cell_key(k) for k in (payload.get("tags") or []))
        if p is not None
    ]
    record: dict[str, Any] = {
        "id": reply_id,
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "scope": scope,
        "gen": resolved_gen,
        "name": str(payload.get("name") or ""),
        "message": message,
        "formatted": formatted,
        "model": chosen_model,
        "dispatch_mode": mode_info["dispatch_mode"],
        "now": mode_info["now"],
        "queue": mode_info["queue"],
        "cli_flag": mode_info["cli_flag"],
        "attachments": saved_attachments,
        "dispatched": False,
        "mode": "queued",
        "conversation_id": target_cid or None,
    }
    if resolved_parent is not None:
        record["parent_gen"] = resolved_parent
    if raw_tags:
        record["tags"] = raw_tags
    queued_path = watch_dir / "replies.jsonl"
    with queued_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "id": reply_id,
        "dispatched": False,
        "mode": "queued",
        "model": chosen_model,
        "dispatch_mode": mode_info["dispatch_mode"],
        "now": mode_info["now"],
        "queue": mode_info["queue"],
        "cli_flag": mode_info["cli_flag"],
        "attachments": saved_attachments,
        "conversation_id": target_cid or None,
        "formatted": formatted,
        "queued_path": str(queued_path),
    }


def render_cell_response(watch_dir: pathlib.Path, key: str, subpath: str) -> tuple[int, str, bytes]:
    """Serve cell HTML, wrapped/raw SVG, or multi-file subfolder assets safely."""
    clean_sub = urllib.parse.unquote(subpath or "").lstrip("/")
    manifest = _read_manifest(watch_dir)
    kind, src_path = _locate_cell_source(watch_dir, key, preferred_type=manifest.get("artifact_type"))
    if kind == "missing" or src_path is None:
        msg = f"Cell {html.escape(key)} is not generated yet"
        return 404, "text/plain; charset=utf-8", msg.encode("utf-8")

    cell_name = str(((manifest.get("briefs") or {}).get(key) or {}).get("name") or "")

    if kind == "folder":
        folder_root = (watch_dir / key).resolve()
        rel_target = clean_sub if clean_sub else "index.html"
        candidate = (folder_root / rel_target).resolve()
        if (
            not candidate.is_relative_to(folder_root)
            or not candidate.is_file()
            or any(part.startswith(".") for part in candidate.relative_to(folder_root).parts)
        ):
            return 404, "text/plain; charset=utf-8", b"Asset not found"
        if candidate.suffix.lower() in (".html", ".htm"):
            raw_html = candidate.read_text(encoding="utf-8", errors="replace")
            repaired, _ = recover_markup(raw_html, kind="html", title=f"{key} {cell_name}".strip())
            return 200, "text/html; charset=utf-8", repaired.encode("utf-8")
        mime, _ = mimetypes.guess_type(str(candidate))
        return 200, (mime or "application/octet-stream"), candidate.read_bytes()

    if kind == "svg":
        raw_svg = src_path.read_text(encoding="utf-8", errors="replace")
        repaired_svg, _ = recover_markup(raw_svg, kind="svg", title=f"{key} {cell_name}".strip())
        if clean_sub in ("logo.svg", "raw.svg", f"{key}.svg"):
            return 200, "image/svg+xml; charset=utf-8", repaired_svg.encode("utf-8")
        wrapped = wrap_svg_preview_html(repaired_svg, key, cell_name)
        return 200, "text/html; charset=utf-8", wrapped.encode("utf-8")

    raw_html = src_path.read_text(encoding="utf-8", errors="replace")
    repaired_html, _ = recover_markup(raw_html, kind="html", title=f"{key} {cell_name}".strip())
    return 200, "text/html; charset=utf-8", repaired_html.encode("utf-8")


class _QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _parse_host_header(raw: str) -> tuple[str, int | None] | None:
    """Parse an HTTP Host header into (lowercase_hostname, port) or return None."""
    val = str(raw or "").strip()
    if not val or val.endswith(":"):
        return None
    if any(ch.isspace() or ch in "/\\?#@," for ch in val):
        return None
    try:
        parsed = urllib.parse.urlsplit(f"//{val}")
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not hostname or parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path or parsed.query or parsed.fragment:
        return None
    if ":" in hostname and not val.startswith("["):
        return None
    if port is not None and port < 1:
        return None
    return hostname.lower(), port


def _parse_public_host(raw: str) -> tuple[str, str, int | None] | None:
    """Extract optional scheme, lowercase hostname, and optional port from --public-host."""
    val = str(raw or "").strip()
    if not val:
        return None
    has_scheme = "://" in val
    try:
        parsed = urllib.parse.urlsplit(val if has_scheme else f"//{val}")
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not hostname:
        return None
    scheme = parsed.scheme.lower() if has_scheme else ""
    if scheme and scheme not in ("http", "https"):
        return None
    if port is not None and port < 1:
        return None
    return scheme, hostname.lower(), port


def _validate_request_host_and_origin(
    headers: Any,
    *,
    server_port: int,
    public_host: str = "",
) -> str | None:
    """Validate Host and optional Origin headers against loopback and configured public_host."""
    pub = _parse_public_host(public_host)
    pub_scheme, pub_host, pub_port = pub if pub is not None else ("", "", None)
    allowed_hosts = set(_LOOPBACK_HOSTS)
    if pub_host:
        allowed_hosts.add(pub_host)

    host_values = headers.get_all("Host") if hasattr(headers, "get_all") else None
    if not host_values or len(host_values) != 1:
        return "Invalid or missing Host header"
    parsed_host = _parse_host_header(host_values[0])
    if parsed_host is None or parsed_host[0] not in allowed_hosts:
        return "Forbidden Host header"

    origin_values = headers.get_all("Origin") if hasattr(headers, "get_all") else None
    if origin_values is None:
        return None
    if len(origin_values) != 1:
        return "Forbidden Origin header"
    raw_origin = str(origin_values[0] or "").strip()
    if not raw_origin or raw_origin.lower() == "null":
        return "Forbidden Origin header"
    if any(ch.isspace() or ch in "?#\\" for ch in raw_origin):
        return "Forbidden Origin header"
    try:
        parsed_origin = urllib.parse.urlsplit(raw_origin)
        origin_host = parsed_origin.hostname
        origin_port = parsed_origin.port
    except ValueError:
        return "Forbidden Origin header"
    origin_scheme = parsed_origin.scheme.lower()
    if (
        origin_scheme not in ("http", "https")
        or not origin_host
        or parsed_origin.username is not None
        or parsed_origin.password is not None
        or parsed_origin.path
        or parsed_origin.query
        or parsed_origin.fragment
        or parsed_origin.netloc.endswith(":")
    ):
        return "Forbidden Origin header"
    if origin_port is not None and origin_port < 1:
        return "Forbidden Origin header"
    origin_host = origin_host.lower()
    effective_port = origin_port if origin_port is not None else (443 if origin_scheme == "https" else 80)

    if origin_host in _LOOPBACK_HOSTS:
        if origin_scheme == "http" and effective_port == server_port:
            return None
        if pub_host == origin_host and pub_port is not None and effective_port == pub_port:
            if not pub_scheme or origin_scheme == pub_scheme:
                return None
        return "Forbidden Origin header"

    if pub_host and origin_host == pub_host:
        if pub_scheme and origin_scheme != pub_scheme:
            return "Forbidden Origin header"
        if pub_port is not None:
            if effective_port == pub_port:
                return None
        elif origin_port is None or origin_port == server_port:
            return None
    return "Forbidden Origin header"


def _make_cell_port_handler(watch_dir: pathlib.Path, cell_key: str, public_host: str = ""):
    class CellPortHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            err = _validate_request_host_and_origin(
                self.headers,
                server_port=int(self.server.server_address[1]),
                public_host=public_host,
            )
            if err is not None:
                body = json.dumps({"ok": False, "error": err}).encode("utf-8")
                self.send_response(403)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            parsed = urllib.parse.urlsplit(self.path)
            status, ctype, body = render_cell_response(watch_dir, cell_key, parsed.path)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    return CellPortHandler


class StudioSheetServer:
    """Live Studio Sheet server with mtime/inode disk watcher, SSE push, and reply bridge."""

    def __init__(
        self,
        watch_dir: pathlib.Path,
        host: str = "127.0.0.1",
        port: int = 8970,
        default_count: int = 16,
        conversation_id: str = "",
        standalone: bool = False,
        enable_cell_ports: bool = False,
        cell_port_base: int | None = None,
        public_host: str = "",
        poll_interval: float = 0.04,
        enable_live_runner: bool = False,
        backend: Any = None,
    ) -> None:
        self.workspace_root = pathlib.Path(watch_dir).expanduser().resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        self.watch_dir = self.workspace_root
        self.active_project_id = "default"
        self._legacy_default_id = ""
        self._project_lock = threading.RLock()
        self._last_projects_sig: tuple[int, int] | None = None
        self._fallback_stage_root_cache: list[pathlib.Path] = []
        self._ingested_stage_lock = threading.Lock()
        self._ingested_stage_sigs: dict[tuple[str, str], tuple[int, int, int]] = {}
        self.web_dir = pathlib.Path(__file__).resolve().parents[1] / "web"
        self.host = host
        self.requested_port = int(port)
        self.port = 0
        self.default_count = max(1, min(16, int(default_count)))
        self.conversation_id = conversation_id
        self.standalone = standalone
        self.enable_cell_ports = enable_cell_ports
        self.cell_port_base = cell_port_base
        if public_host:
            self.public_host = public_host
        elif host in ("", "127.0.0.1", "localhost", "0.0.0.0"):
            self.public_host = "127.0.0.1"
        else:
            self.public_host = socket.gethostname() or "127.0.0.1"
        self.poll_interval = poll_interval
        self.enable_live_runner = bool(enable_live_runner)
        self._backend = backend

        self.cell_ports: dict[str, int] = {}
        self._cell_servers: list[_QuietThreadingHTTPServer] = []
        self._httpd: _QuietThreadingHTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self._watcher_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._sse_lock = threading.Lock()
        self._sse_clients: list[queue.Queue[tuple[str, str]]] = []
        self._state_cond = threading.Condition()
        self._state_version = 0
        self._fingerprint_lock = threading.Lock()
        self._last_fingerprint = ""
        self._worker_lock = threading.Lock()
        self._worker_seq = 0
        self._run_seq = 0
        self._worker_runs_by_project: dict[str, dict[str, Any]] = {}
        self._staged_target_baselines: dict[str, dict[str, tuple[int, int]]] = {}
        self._pending_manifest_reconcile: set[str] = set()
        self._live_runner_lock = threading.Lock()
        self._live_queue_lock = threading.Lock()
        self._live_queue_cond = threading.Condition(self._live_queue_lock)
        self._live_now_queue: list[dict[str, Any]] = []
        self._live_fifo_queue: list[dict[str, Any]] = []
        self._live_runner_busy = False
        self._live_dispatcher_thread: threading.Thread | None = None
        self._init_project_state()
        self._worker_runs_by_project[self.active_project_id] = default_worker_run_state(
            self._count_ready_slots(self.active_project_id)
        )

    def _projects_json_sig(self) -> tuple[int, int] | None:
        pjson = self.workspace_root / "projects.json"
        if not pjson.is_file():
            return None
        try:
            st = pjson.stat()
            return (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return None

    def _init_project_state(self) -> None:
        with self._project_lock:
            with projects_file_lock(self.workspace_root):
                self.sync_projects_from_disk_locked()

    def sync_projects_from_disk_locked(self) -> tuple[bool, str | None]:
        """Resume any crash marker, reload projects.json unconditionally, and rekey 'default' memory state.

        Caller must hold _project_lock and projects_file_lock(self.workspace_root).
        """
        if (self.workspace_root / ".migration_in_progress.json").is_file():
            _promote_or_resume_migration_locked(self.workspace_root)
        changed = self._apply_projects_index_from_disk_locked()
        if self._legacy_default_id:
            self._rekey_default_memory_state(self._legacy_default_id)
            return changed, self._legacy_default_id
        return changed, None

    def _apply_projects_index_from_disk_locked(self) -> bool:
        pjson = self.workspace_root / "projects.json"
        if not pjson.is_file():
            changed = self.active_project_id != "default" or self.watch_dir != self.workspace_root
            self.active_project_id = "default"
            self._legacy_default_id = ""
            self.watch_dir = self.workspace_root
            self._last_projects_sig = None
            return changed

        sig = self._projects_json_sig()
        idx = _read_projects_index(self.workspace_root)
        if idx is None:
            return False
        legacy = str(idx.get("legacy_default_id") or "").strip()
        if legacy and PROJECT_ID_RE.match(legacy):
            self._legacy_default_id = legacy
            self._rekey_default_memory_state(legacy)
        active_id = str(idx.get("active_project_id") or "").strip()
        target_dir: pathlib.Path | None = None
        if active_id and PROJECT_ID_RE.match(active_id):
            cand = self.workspace_root / "projects" / active_id
            if cand.is_dir():
                target_dir = cand
        if target_dir is None:
            entries = [e for e in (idx.get("projects") or []) if isinstance(e, dict)]
            entries.sort(
                key=lambda e: (
                    -int(e.get("updated_at") or 0),
                    -int(e.get("created_at") or 0),
                    str(e.get("id") or ""),
                )
            )
            for entry in entries:
                pid = str(entry.get("id") or "").strip()
                if pid and PROJECT_ID_RE.match(pid):
                    cand = self.workspace_root / "projects" / pid
                    if cand.is_dir():
                        active_id = pid
                        target_dir = cand
                        break
        if target_dir is None:
            active_id = "default"
            target_dir = self.workspace_root
        changed = (active_id != self.active_project_id) or (target_dir != self.watch_dir)
        self.active_project_id = active_id
        self.watch_dir = target_dir
        self._last_projects_sig = sig
        if changed:
            self.refresh_disk_fingerprint()
        return changed

    def sync_projects_from_disk(self) -> bool:
        """Detect out-of-band projects.json changes or crash markers and repoint active project."""
        if (self.workspace_root / ".migration_in_progress.json").is_file():
            with self._project_lock:
                with projects_file_lock(self.workspace_root):
                    changed, _legacy = self.sync_projects_from_disk_locked()
                    return changed
        sig = self._projects_json_sig()
        if sig == self._last_projects_sig:
            return False
        with self._project_lock:
            return self._apply_projects_index_from_disk_locked()

    def is_multi_project(self) -> bool:
        return (self.workspace_root / "projects.json").is_file()

    def _resolve_project_id_and_dir(self, project_id: str | None) -> tuple[str | None, pathlib.Path | None]:
        if project_id is None or project_id == "":
            return self.active_project_id, self.watch_dir
        if not is_valid_project_id(project_id):
            return None, None
        raw_pid = str(project_id).strip()
        idx = _read_projects_index(self.workspace_root)
        if idx is None:
            if raw_pid == "default" and not self.is_multi_project():
                return "default", self.workspace_root
            return raw_pid, None
        pid = raw_pid
        if pid == "default":
            legacy = str(idx.get("legacy_default_id") or "").strip()
            if legacy and PROJECT_ID_RE.match(legacy):
                pid = legacy
        known_ids = {str(e.get("id") or "") for e in (idx.get("projects") or []) if isinstance(e, dict)}
        if pid not in known_ids:
            return pid, None
        cand = self.workspace_root / "projects" / pid
        return (pid, cand) if cand.is_dir() else (pid, None)

    def _resolve_project_dir_by_id(self, project_id: str | None) -> pathlib.Path | None:
        if project_id is None or project_id == "":
            return self.watch_dir
        return self._resolve_project_id_and_dir(project_id)[1]

    def get_stage_base(self, create: bool = True) -> pathlib.Path:
        return resolve_stage_base(
            self.workspace_root,
            create=create,
            fallback_cache=self._fallback_stage_root_cache,
        )

    def get_project_staging_dir(self, project_id: str | None = None, create: bool = True) -> pathlib.Path:
        pid = resolve_project_id(self.workspace_root, project_id or self.active_project_id)
        return resolve_staging_dir(
            self.workspace_root,
            pid,
            create=create,
            fallback_cache=self._fallback_stage_root_cache,
        )

    def clear_staged_targets(self, project_id: str, targets: list[str]) -> None:
        if not _needs_safe_staging_dir(self.workspace_root):
            return
        stage_base = self.get_stage_base(create=False)
        if not stage_base.is_dir():
            return
        resolved_pid = resolve_project_id(self.workspace_root, project_id)
        candidate_pids = [resolved_pid]
        if self._legacy_default_id and resolved_pid == self._legacy_default_id:
            candidate_pids.append("default")
        clean_targets = [str(k).strip().upper() for k in targets if parse_cell_key(k)]
        for sub_name in candidate_pids:
            sdir = stage_base / sub_name
            if not sdir.is_dir():
                continue
            for tk in clean_targets:
                for ext in ("html", "svg"):
                    fp = sdir / f"{tk}.{ext}"
                    try:
                        if fp.is_file() or fp.is_symlink():
                            fp.unlink(missing_ok=True)
                    except OSError:
                        pass
                    with self._ingested_stage_lock:
                        self._ingested_stage_sigs.pop((resolved_pid, f"{tk}.{ext}"), None)
                        self._ingested_stage_sigs.pop((sub_name, f"{tk}.{ext}"), None)

    def clear_project_staging(self, project_id: str) -> None:
        if not _needs_safe_staging_dir(self.workspace_root):
            return
        stage_base = self.get_stage_base(create=False)
        resolved_pid = resolve_project_id(self.workspace_root, project_id)
        if stage_base.is_dir():
            shutil.rmtree(stage_base / resolved_pid, ignore_errors=True)
            if self._legacy_default_id and resolved_pid == self._legacy_default_id:
                shutil.rmtree(stage_base / "default", ignore_errors=True)
        with self._ingested_stage_lock:
            for k in [k for k in self._ingested_stage_sigs if k[0] in (resolved_pid, project_id)]:
                self._ingested_stage_sigs.pop(k, None)

    def _rekey_default_memory_state(self, legacy_id: str) -> None:
        with self._worker_lock:
            if "default" in self._worker_runs_by_project:
                default_wr = self._worker_runs_by_project.pop("default")
                existing_wr = self._worker_runs_by_project.get(legacy_id)
                if existing_wr is None or (int(existing_wr.get("seq") or 0) == 0 and int(default_wr.get("seq") or 0) > 0):
                    self._worker_runs_by_project[legacy_id] = default_wr
            if "default" in self._staged_target_baselines:
                default_base = self._staged_target_baselines.pop("default")
                self._staged_target_baselines.setdefault(legacy_id, default_base)
            if "default" in self._pending_manifest_reconcile:
                self._pending_manifest_reconcile.discard("default")
                self._pending_manifest_reconcile.add(legacy_id)
        with self._ingested_stage_lock:
            rekeyed: dict[tuple[str, str], tuple[int, int, int]] = {}
            for (pid, fname), sig in list(self._ingested_stage_sigs.items()):
                rekeyed[(legacy_id if pid == "default" else pid, fname)] = sig
            self._ingested_stage_sigs = rekeyed

    def ensure_promoted_locked(self) -> tuple[dict[str, Any], str | None]:
        """Promote flat workspace to multi-project mode (caller holds _project_lock + projects_file_lock)."""
        if self.is_multi_project():
            (self.workspace_root / ".migration_in_progress.json").unlink(missing_ok=True)
            existing = _read_projects_index(self.workspace_root)
            if existing is not None:
                legacy = str(existing.get("legacy_default_id") or "").strip()
                if legacy and is_valid_project_id(legacy):
                    self._legacy_default_id = legacy
                    self._rekey_default_memory_state(legacy)
                return existing, None
        data = _promote_or_resume_migration_locked(self.workspace_root)
        legacy_id = str(data.get("legacy_default_id") or "")
        if legacy_id:
            self._legacy_default_id = legacy_id
            self._rekey_default_memory_state(legacy_id)
            self.active_project_id = legacy_id
            self.watch_dir = self.workspace_root / "projects" / legacy_id
        self._last_projects_sig = self._projects_json_sig()
        return data, legacy_id or None

    def _peek_worker_status(self, project_id: str) -> dict[str, Any] | None:
        with self._worker_lock:
            wr = self._worker_runs_by_project.get(project_id)
            return dict(wr) if isinstance(wr, dict) else None

    def _prune_orphan_empty_drafts_locked(self, data: dict[str, Any], keep_ids: set[str]) -> bool:
        kept: list[dict[str, Any]] = []
        pruned_any = False
        legacy_id = str(data.get("legacy_default_id") or "")
        for entry in data.get("projects") or []:
            if not isinstance(entry, dict):
                continue
            pid = str(entry.get("id") or "")
            if not pid or pid in keep_ids or pid == legacy_id:
                kept.append(entry)
                continue
            pdir = self.workspace_root / "projects" / pid
            wr = self._peek_worker_status(pid)
            if not is_project_populated(pdir, wr):
                pruned_any = True
                shutil.rmtree(pdir, ignore_errors=True)
                self.clear_project_staging(pid)
                with self._worker_lock:
                    self._worker_runs_by_project.pop(pid, None)
                    self._staged_target_baselines.pop(pid, None)
                    self._pending_manifest_reconcile.discard(pid)
            else:
                kept.append(entry)
        if pruned_any:
            data["projects"] = kept
        return pruned_any

    def create_new_project_locked(
        self,
        topic: str = "",
        count: int | None = None,
        artifact_type: str | None = None,
        allow_dedup: bool = True,
    ) -> tuple[str, pathlib.Path, str | None, bool]:
        """Create and activate a new blank project (caller holds _project_lock + projects_file_lock)."""
        _changed, synced_legacy = self.sync_projects_from_disk_locked()
        clean_topic = str(topic or "").strip()
        raw_art = str(artifact_type).strip().lower() if artifact_type is not None else ""
        has_explicit_art = bool(raw_art)
        clean_art = "svg" if raw_art == "svg" else "html"
        clamped_count = max(1, min(16, int(count))) if count is not None else None

        active_wr = self._peek_worker_status(self.active_project_id)
        if allow_dedup and not is_project_populated(self.watch_dir, active_wr):
            if clean_topic or clamped_count is not None or has_explicit_art:
                with manifest_file_lock(self.watch_dir):
                    manifest = _read_manifest(self.watch_dir)
                    if clean_topic:
                        manifest["topic"] = clean_topic
                    if clamped_count is not None:
                        manifest["count"] = clamped_count
                        self.default_count = clamped_count
                    if has_explicit_art:
                        manifest["artifact_type"] = clean_art
                    manifest.setdefault("status", "idle")
                    manifest.setdefault("kept_keys", [])
                    _atomic_write_json(self.watch_dir / "grid_manifest.json", manifest)
                if self.is_multi_project():
                    self.touch_project_metadata_locked(
                        self.active_project_id,
                        topic=clean_topic or None,
                        artifact_type=clean_art if has_explicit_art else None,
                        bump_updated_at=False,
                    )
            return self.active_project_id, self.watch_dir, synced_legacy, False

        data, promoted_legacy_id = self.ensure_promoted_locked()
        self._prune_orphan_empty_drafts_locked(data, keep_ids={self.active_project_id})

        eff_count = clamped_count if clamped_count is not None else self.default_count
        if clamped_count is not None:
            self.default_count = clamped_count
        new_id, new_dir = _append_new_project_locked(
            self.workspace_root,
            data,
            topic=clean_topic or "New Project",
            eff_count=eff_count,
            clean_art=clean_art,
        )
        self._last_projects_sig = self._projects_json_sig()
        self.active_project_id = new_id
        self.watch_dir = new_dir
        with self._worker_lock:
            self._worker_runs_by_project.setdefault(
                new_id,
                default_worker_run_state(0),
            )
        self.refresh_disk_fingerprint()
        return new_id, new_dir, promoted_legacy_id or synced_legacy, True

    def switch_project_locked(self, raw_project_id: str) -> tuple[str, pathlib.Path]:
        """Validate, resolve alias, and switch active project WITHOUT bumping updated_at."""
        self.sync_projects_from_disk_locked()
        if not is_valid_project_id(raw_project_id):
            raise ValueError(f"Invalid project_id: {raw_project_id!r}")
        pid = resolve_project_id(self.workspace_root, raw_project_id)
        if not self.is_multi_project():
            if pid == "default":
                return "default", self.workspace_root
            raise KeyError(f"Unknown project_id: {raw_project_id}")

        data = _read_projects_index(self.workspace_root)
        if data is None:
            raise KeyError(f"Unknown project_id: {raw_project_id}")
        known = {str(p.get("id") or "") for p in (data.get("projects") or []) if isinstance(p, dict)}
        target_dir = self.workspace_root / "projects" / pid
        if pid not in known or not target_dir.is_dir():
            raise KeyError(f"Unknown project_id: {raw_project_id}")

        if data.get("active_project_id") != pid:
            data["active_project_id"] = pid
            _atomic_write_json(self.workspace_root / "projects.json", data)
            self._last_projects_sig = self._projects_json_sig()
        changed = (self.active_project_id != pid) or (self.watch_dir != target_dir)
        self.active_project_id = pid
        self.watch_dir = target_dir
        if changed:
            self.refresh_disk_fingerprint()
        return pid, target_dir

    def touch_project_metadata_locked(
        self,
        project_id: str,
        topic: str | None = None,
        artifact_type: str | None = None,
        bump_updated_at: bool = True,
    ) -> None:
        """Update projects.json metadata on content mutations (caller holds _project_lock + projects_file_lock)."""
        if not self.is_multi_project():
            return
        data = _read_projects_index(self.workspace_root)
        if data is None:
            return
        pid = resolve_project_id(self.workspace_root, project_id)
        now_ms = int(time.time() * 1000)
        changed = False
        for entry in data.get("projects") or []:
            if not isinstance(entry, dict) or entry.get("id") != pid:
                continue
            if topic is not None and str(topic).strip():
                if entry.get("topic") != str(topic).strip():
                    entry["topic"] = str(topic).strip()
                    changed = True
            if artifact_type is not None:
                clean_art = "svg" if str(artifact_type).strip().lower() == "svg" else "html"
                if entry.get("artifact_type") != clean_art:
                    entry["artifact_type"] = clean_art
                    changed = True
            if bump_updated_at:
                prev_upd = int(entry.get("updated_at") or 0)
                entry["updated_at"] = max(now_ms, prev_upd)
                changed = True
            break
        if changed:
            _atomic_write_json(self.workspace_root / "projects.json", data)
            self._last_projects_sig = self._projects_json_sig()

    def list_projects_summary(self, active_state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Return newest-first project summary list for state['projects'] and GET /api/projects."""
        if not self.is_multi_project():
            created_at, updated_at = _dir_mtime_bounds_ms(self.workspace_root)
            manifest = _read_manifest(self.workspace_root)
            entry = {
                "id": "default",
                "topic": str(manifest.get("topic") or "Parallel Design Exploration"),
                "artifact_type": str(manifest.get("artifact_type") or "html"),
                "created_at": created_at,
                "updated_at": updated_at,
            }
            return [
                _summarize_project_dir(
                    self.workspace_root,
                    entry,
                    worker_run=self._peek_worker_status("default"),
                    active=True,
                    default_count=self.default_count,
                    precomputed_state=active_state,
                )
            ]

        idx = _read_projects_index(self.workspace_root)
        if idx is None:
            return []
        active_state_pid = str(active_state.get("project_id") or "") if isinstance(active_state, dict) else ""
        active_pid = active_state_pid or self.active_project_id
        out: list[dict[str, Any]] = []
        for entry in idx.get("projects") or []:
            if not isinstance(entry, dict):
                continue
            pid = str(entry.get("id") or "").strip()
            if not pid or not PROJECT_ID_RE.match(pid):
                continue
            pdir = self.workspace_root / "projects" / pid
            if not pdir.is_dir():
                continue
            is_act = pid == active_pid
            out.append(
                _summarize_project_dir(
                    pdir,
                    entry,
                    worker_run=self._peek_worker_status(pid),
                    active=is_act,
                    default_count=self.default_count,
                    precomputed_state=active_state if is_act else None,
                )
            )
        out.sort(key=lambda item: (-int(item["updated_at"]), -int(item["created_at"]), str(item["id"])))
        return out

    def _recover_staged_files_on_start(self) -> None:
        """Ingest any newer staged files left over from a prior crash on server startup."""
        if not _needs_safe_staging_dir(self.workspace_root):
            return
        stage_base = self.get_stage_base(create=False)
        if not stage_base.is_dir():
            return
        for sub in list(stage_base.iterdir()):
            try:
                sub_st = os.lstat(sub)
            except OSError:
                continue
            if stat.S_ISLNK(sub_st.st_mode) or not stat.S_ISDIR(sub_st.st_mode):
                continue
            raw_pid = sub.name
            if not PROJECT_ID_RE.match(raw_pid):
                continue
            migrating = (self.workspace_root / ".migration_in_progress.json").is_file()
            hint_pid = resolve_project_id(self.workspace_root, raw_pid)
            hint_dir = self._resolve_project_dir_by_id(hint_pid)
            if not migrating and (hint_dir is None or not hint_dir.is_dir()):
                continue
            for fp in list(sub.iterdir()):
                try:
                    st = os.lstat(fp)
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
                    continue
                ext_dot = fp.suffix.lower()
                if ext_dot not in (".html", ".svg"):
                    continue
                parsed = parse_cell_key(fp.stem)
                if parsed is None:
                    continue
                norm_key = f"{parsed[0]}{parsed[1]}"
                ext = ext_dot.lstrip(".")
                sig = (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))
                with self._ingested_stage_lock:
                    if self._ingested_stage_sigs.get((hint_pid, fp.name)) == sig:
                        continue
                need_read = migrating or hint_dir is None
                if not need_read and hint_dir is not None:
                    hint_dest = hint_dir / f"{norm_key}.{ext}"
                    if not hint_dest.is_file():
                        need_read = True
                    else:
                        try:
                            need_read = st.st_mtime_ns > hint_dest.stat().st_mtime_ns
                        except OSError:
                            need_read = True
                raw_bytes: bytes | None = None
                if need_read:
                    try:
                        raw_bytes = fp.read_bytes()
                    except OSError:
                        continue
                with self._project_lock:
                    with projects_file_lock(self.workspace_root):
                        self.sync_projects_from_disk_locked()
                        resolved_pid = resolve_project_id(self.workspace_root, raw_pid)
                        project_dir = self._resolve_project_dir_by_id(resolved_pid)
                        if project_dir is None or not project_dir.is_dir():
                            continue
                        with self._ingested_stage_lock:
                            if self._ingested_stage_sigs.get((resolved_pid, fp.name)) == sig:
                                continue
                        try:
                            pre_st = os.lstat(fp)
                        except OSError:
                            continue
                        if stat.S_ISLNK(pre_st.st_mode) or not stat.S_ISREG(pre_st.st_mode):
                            continue
                        if (int(pre_st.st_ino), int(pre_st.st_mtime_ns), int(pre_st.st_size)) != sig:
                            continue
                        dest = project_dir / f"{norm_key}.{ext}"
                        should_ingest = not dest.is_file()
                        if not should_ingest:
                            try:
                                should_ingest = st.st_mtime_ns > dest.stat().st_mtime_ns
                            except OSError:
                                should_ingest = True
                        if should_ingest:
                            try:
                                if raw_bytes is None:
                                    raw_bytes = fp.read_bytes()
                                _atomic_write_bytes(dest, raw_bytes)
                                alt_ext = "html" if ext == "svg" else "svg"
                                alt_path = project_dir / f"{norm_key}.{alt_ext}"
                                if alt_path.is_file():
                                    alt_path.unlink(missing_ok=True)
                            except OSError:
                                continue
                        try:
                            st2 = os.lstat(fp)
                            sig2 = (int(st2.st_ino), int(st2.st_mtime_ns), int(st2.st_size))
                            if sig2 == sig:
                                with self._ingested_stage_lock:
                                    self._ingested_stage_sigs[(resolved_pid, fp.name)] = sig
                        except OSError:
                            pass

    def _ingest_staged_files(self) -> list[tuple[str, str]]:
        """Scan all per-project staging dirs and atomically copy newly finished cards into canonical dirs."""
        if not _needs_safe_staging_dir(self.workspace_root):
            return []
        stage_base = self.get_stage_base(create=False)
        if not stage_base.is_dir():
            return []
        ingested: list[tuple[str, str]] = []
        now_s = time.time()
        for sub in list(stage_base.iterdir()):
            try:
                sub_st = os.lstat(sub)
            except OSError:
                continue
            if stat.S_ISLNK(sub_st.st_mode) or not stat.S_ISDIR(sub_st.st_mode):
                continue
            raw_pid = sub.name
            if not PROJECT_ID_RE.match(raw_pid):
                continue
            migrating = (self.workspace_root / ".migration_in_progress.json").is_file()
            hint_pid = resolve_project_id(self.workspace_root, raw_pid)
            hint_dir = self._resolve_project_dir_by_id(hint_pid)
            if not migrating and (hint_dir is None or not hint_dir.is_dir()):
                continue
            for fp in list(sub.iterdir()):
                try:
                    st = os.lstat(fp)
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
                    continue
                ext_dot = fp.suffix.lower()
                if ext_dot not in (".html", ".svg"):
                    continue
                parsed = parse_cell_key(fp.stem)
                if parsed is None:
                    continue
                norm_key = f"{parsed[0]}{parsed[1]}"
                ext = ext_dot.lstrip(".")
                sig = (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))
                with self._ingested_stage_lock:
                    if self._ingested_stage_sigs.get((hint_pid, fp.name)) == sig:
                        continue
                try:
                    raw_bytes = fp.read_bytes()
                except OSError:
                    continue
                low = raw_bytes.decode("utf-8", errors="replace").lower()
                is_complete = ("</svg>" in low) if ext == "svg" else ("</html>" in low)
                if not is_complete and (now_s - st.st_mtime) < 0.25:
                    continue
                ingested_pid: str | None = None
                with self._project_lock:
                    with projects_file_lock(self.workspace_root):
                        self.sync_projects_from_disk_locked()
                        resolved_pid = resolve_project_id(self.workspace_root, raw_pid)
                        project_dir = self._resolve_project_dir_by_id(resolved_pid)
                        if project_dir is None or not project_dir.is_dir():
                            continue
                        with self._ingested_stage_lock:
                            if self._ingested_stage_sigs.get((resolved_pid, fp.name)) == sig:
                                continue
                        try:
                            pre_st = os.lstat(fp)
                        except OSError:
                            continue
                        if stat.S_ISLNK(pre_st.st_mode) or not stat.S_ISREG(pre_st.st_mode):
                            continue
                        if (int(pre_st.st_ino), int(pre_st.st_mtime_ns), int(pre_st.st_size)) != sig:
                            continue
                        dest = project_dir / f"{norm_key}.{ext}"
                        try:
                            _atomic_write_bytes(dest, raw_bytes)
                            alt_ext = "html" if ext == "svg" else "svg"
                            alt_path = project_dir / f"{norm_key}.{alt_ext}"
                            if alt_path.is_file():
                                alt_path.unlink(missing_ok=True)
                        except OSError:
                            continue
                        try:
                            st2 = os.lstat(fp)
                            sig2 = (int(st2.st_ino), int(st2.st_mtime_ns), int(st2.st_size))
                            if sig2 == sig:
                                with self._ingested_stage_lock:
                                    self._ingested_stage_sigs[(resolved_pid, fp.name)] = sig
                        except OSError:
                            pass
                        ingested_pid = resolved_pid
                if ingested_pid is not None:
                    ingested.append((ingested_pid, norm_key))
        return ingested

    @property
    def public_base_url(self) -> str:
        host_str = "127.0.0.1" if self.host == "127.0.0.1" else self.public_host
        return f"http://{host_str}:{self.port}"

    def _count_ready_slots(self, project_id: str | None = None) -> int:
        pdir = self._resolve_project_dir_by_id(project_id) if project_id else self.watch_dir
        if pdir is None:
            pdir = self.watch_dir
        manifest = _read_manifest(pdir)
        return _count_existing_ready_cells(pdir, preferred_type=manifest.get("artifact_type"))

    def _resolve_worker_pid(self, project_id: str | None = None) -> str:
        if project_id is None or project_id == "":
            return self.active_project_id
        if not is_valid_project_id(project_id):
            raise ValueError("Invalid project_id")
        resolved = resolve_project_id(self.workspace_root, project_id)
        if self._resolve_project_dir_by_id(resolved) is None:
            raise KeyError("Unknown project")
        return resolved

    def _reconcile_expired_manifest(self, project_id: str) -> None:
        """Clear stale manifest status='running' after a worker lease expires (call outside _worker_lock)."""
        mig_marker = self.workspace_root / ".migration_in_progress.json"
        for _ in range(5):
            if mig_marker.is_file():
                time.sleep(0.005)
                continue
            resolved_pid, pdir = self._resolve_project_id_and_dir(project_id)
            if resolved_pid is None:
                with self._worker_lock:
                    self._pending_manifest_reconcile.discard(project_id)
                return
            if pdir is None or not pdir.is_dir():
                if resolve_project_id(self.workspace_root, project_id) == project_id and not mig_marker.is_file():
                    with self._worker_lock:
                        self._pending_manifest_reconcile.discard(project_id)
                    return
                time.sleep(0.005)
                continue
            manifest_path = pdir / "grid_manifest.json"
            if not manifest_path.is_file():
                cur_pid, cur_dir = self._resolve_project_id_and_dir(project_id)
                if mig_marker.is_file() or cur_pid != resolved_pid or cur_dir != pdir:
                    time.sleep(0.005)
                    continue
                with self._worker_lock:
                    self._pending_manifest_reconcile.discard(project_id)
                    self._pending_manifest_reconcile.discard(resolved_pid)
                return
            retry = False
            with manifest_file_lock(pdir):
                cur_pid, cur_dir = self._resolve_project_id_and_dir(project_id)
                if mig_marker.is_file() or cur_pid != resolved_pid or cur_dir != pdir:
                    retry = True
                else:
                    with self._worker_lock:
                        cur_wr = self._worker_runs_by_project.get(resolved_pid)
                        if cur_wr is None and resolved_pid != project_id:
                            cur_wr = self._worker_runs_by_project.get(project_id)
                        cur_phase = str((cur_wr or {}).get("phase") or "idle")
                        if cur_phase in ("planning", "working"):
                            self._pending_manifest_reconcile.discard(project_id)
                            self._pending_manifest_reconcile.discard(resolved_pid)
                            return
                    if not manifest_path.is_file():
                        post_pid, post_dir = self._resolve_project_id_and_dir(project_id)
                        if mig_marker.is_file() or post_pid != resolved_pid or post_dir != pdir:
                            retry = True
                    else:
                        manifest = _read_manifest(pdir)
                        if manifest and str(manifest.get("status") or "").strip().lower() == "running":
                            ready_cnt = _count_existing_ready_cells(pdir, preferred_type=manifest.get("artifact_type"))
                            manifest["status"] = "ready" if ready_cnt > 0 else "idle"
                            post_pid, post_dir = self._resolve_project_id_and_dir(project_id)
                            if mig_marker.is_file() or post_pid != resolved_pid or post_dir != pdir:
                                retry = True
                            else:
                                _atomic_write_json(manifest_path, manifest)
                        else:
                            post_pid, post_dir = self._resolve_project_id_and_dir(project_id)
                            if mig_marker.is_file() or post_pid != resolved_pid or post_dir != pdir:
                                retry = True
                    if not retry:
                        with self._worker_lock:
                            self._pending_manifest_reconcile.discard(project_id)
                            self._pending_manifest_reconcile.discard(resolved_pid)
                        return
            if retry:
                time.sleep(0.005)
                continue
            return

    def _get_worker_run_locked(self, pid: str) -> dict[str, Any]:
        wr = self._worker_runs_by_project.get(pid)
        if wr is None:
            wr = default_worker_run_state(self._count_ready_slots(pid))
            self._worker_runs_by_project[pid] = wr
        return wr

    def _check_worker_lease_locked(self, pid: str, now_ms: int) -> str | None:
        wr = self._get_worker_run_locked(pid)
        phase = str(wr.get("phase") or "idle")
        if phase not in ("planning", "working"):
            return None
        deadline = int(wr.get("lease_deadline_ms") or 0)
        expired = bool(deadline > 0 and now_ms >= deadline)
        rpid = wr.get("runner_pid")
        pid_grace = int(wr.get("_pid_grace_ms") or 0)
        if not expired and isinstance(rpid, int) and rpid > 0 and now_ms >= pid_grace:
            try:
                os.kill(rpid, 0)
            except ProcessLookupError:
                expired = True
            except OSError:
                pass
        if not expired:
            return None

        self._worker_seq += 1
        self._pending_manifest_reconcile.add(pid)
        if wr.get("_awaiting_runner"):
            fresh = default_worker_run_state(
                self._count_ready_slots(pid),
                wr.get("backend_label") or DEFAULT_BACKEND_LABEL,
                kept_keys=list(wr.get("kept_keys") or []),
            )
            fresh["seq"] = self._worker_seq
            fresh["last_run"] = wr.get("last_run")
            fresh["server_now_ms"] = now_ms
            self._worker_runs_by_project[pid] = fresh
            return pid

        wr["seq"] = self._worker_seq
        wr["phase"] = "error"
        wr["lease_deadline_ms"] = 0
        updated_workers: list[dict[str, Any]] = []
        for w in wr.get("workers") or []:
            wc = dict(w)
            if str(wc.get("status") or "").upper() in ("QUEUED", "STREAMING", "WORKING", ""):
                wc["status"] = "ERROR"
                wc["step"] = "Interrupted"
                wc["ended_ms"] = now_ms
            updated_workers.append(wc)
        wr["workers"] = updated_workers
        orch = dict(wr.get("orchestrator") or {})
        orch["status"] = "ERROR"
        orch["ended_ms"] = now_ms
        orch["message"] = "Runner interrupted · worker lease expired"
        wr["orchestrator"] = orch
        wr["server_now_ms"] = now_ms
        wr["last_run"] = {
            "run_id": wr.get("run_id") or "",
            "phase": "error",
            "targets": list(wr.get("targets") or []),
            "kept_keys": list(wr.get("kept_keys") or []),
            "orchestrator": dict(orch),
            "workers": [dict(x) for x in updated_workers],
        }
        return pid

    def _snapshot_worker_locked(self, pid: str, now_ms: int) -> dict[str, Any]:
        wr = self._get_worker_run_locked(pid)
        if wr.get("phase") == "idle":
            cnt = self._count_ready_slots(pid)
            lbl = _sanitize_copy(wr.get("backend_label") or DEFAULT_BACKEND_LABEL)
            unit_word = "variation" if cnt == 1 else "variations"
            wr["ready_count"] = cnt
            orch = dict(wr.get("orchestrator") or {})
            orch["label"] = lbl
            orch["status"] = "IDLE"
            orch["message"] = (
                "Empty · ready to start"
                if cnt == 0
                else f"Idle · {lbl} ({cnt} {unit_word} ready)"
            )
            wr["orchestrator"] = orch
        snap = {k: v for k, v in wr.items() if not k.startswith("_")}
        snap["project_id"] = pid
        snap["orchestrator"] = dict(wr.get("orchestrator") or {})
        snap["workers"] = [dict(w) for w in (wr.get("workers") or [])]
        snap["targets"] = list(wr.get("targets") or [])
        snap["kept_keys"] = list(wr.get("kept_keys") or [])
        snap["server_now_ms"] = now_ms
        return snap

    def current_worker_status(self, project_id: str | None = None, broadcast: bool = True) -> dict[str, Any]:
        target_pid = self._resolve_worker_pid(project_id)
        now_ms = int(time.time() * 1000)
        with self._worker_lock:
            expired_pid = self._check_worker_lease_locked(target_pid, now_ms)
            needs_reconcile = bool(expired_pid) or (target_pid in self._pending_manifest_reconcile)
            snap = self._snapshot_worker_locked(target_pid, now_ms)
        if needs_reconcile:
            self._reconcile_expired_manifest(target_pid)
        if broadcast and expired_pid and target_pid == self.active_project_id:
            self._broadcast_workers(snap)
        return snap

    def _apply_worker_event_locked(
        self,
        target_pid: str,
        payload: dict[str, Any],
        now_ms: int,
    ) -> dict[str, Any]:
        raw_phase = str(payload.get("phase") or "idle").strip().lower()
        phase = raw_phase if raw_phase in VALID_WORKER_PHASES else "idle"

        self._worker_seq += 1
        prev = self._get_worker_run_locked(target_pid)
        orch_in = payload.get("orchestrator") if isinstance(payload.get("orchestrator"), dict) else {}
        backend_label = _sanitize_copy(
            payload.get("backend_label")
            or orch_in.get("label")
            or prev.get("backend_label")
            or DEFAULT_BACKEND_LABEL
        )
        ready_cnt = self._count_ready_slots(target_pid)

        if phase == "idle":
            kept_in = payload.get("kept_keys")
            fresh = default_worker_run_state(
                ready_cnt,
                backend_label,
                kept_keys=list(kept_in) if isinstance(kept_in, list) else [],
            )
            fresh["seq"] = self._worker_seq
            fresh["last_run"] = prev.get("last_run")
            fresh["server_now_ms"] = now_ms
            self._worker_runs_by_project[target_pid] = fresh
            return self._snapshot_worker_locked(target_pid, now_ms)

        prev_phase = str(prev.get("phase") or "idle")
        prev_run_id = str(prev.get("run_id") or "")
        explicit_run_id = _sanitize_copy(payload.get("run_id") or "")
        if phase in ("planning", "working"):
            self._pending_manifest_reconcile.discard(target_pid)
            if explicit_run_id:
                if explicit_run_id == prev_run_id and prev_phase in ("done", "error"):
                    self._run_seq += 1
                    run_id = f"{explicit_run_id}-{self._run_seq}"
                else:
                    if explicit_run_id != prev_run_id:
                        self._run_seq += 1
                    run_id = explicit_run_id
            elif prev_run_id and prev_phase in ("planning", "working", "waiting"):
                run_id = prev_run_id
            else:
                self._run_seq += 1
                run_id = f"run-{now_ms}-{self._run_seq}"
        elif explicit_run_id:
            run_id = explicit_run_id
        elif prev_run_id:
            run_id = prev_run_id
        else:
            self._run_seq += 1
            run_id = f"run-{now_ms}-{self._run_seq}"
        same_run = bool(run_id and run_id == prev_run_id)
        raw_targets = payload.get("targets") if isinstance(payload.get("targets"), list) else (prev.get("targets") if same_run else [])
        targets: list[str] = []
        for item in raw_targets or []:
            tk = str(item or "").strip().upper()
            if tk and tk not in targets:
                targets.append(tk)

        if isinstance(payload.get("kept_keys"), list):
            kept_keys: list[str] = []
            for item in payload.get("kept_keys") or []:
                kk = str(item or "").strip().upper()
                if CELL_KEY_RE.match(kk) and kk not in kept_keys:
                    kept_keys.append(kk)
        elif same_run:
            kept_keys = list(prev.get("kept_keys") or [])
        else:
            kept_keys = []

        kept_set = set(kept_keys)
        targets = [t for t in targets if t not in kept_set]

        prev_orch = prev.get("orchestrator") if isinstance(prev.get("orchestrator"), dict) else {}
        started_ms = int(
            orch_in.get("started_ms")
            or (prev_orch.get("started_ms") if same_run else 0)
            or now_ms
        )
        ended_ms = int(
            orch_in.get("ended_ms")
            or (now_ms if phase in ("done", "error") else 0)
        )

        workers_out: list[dict[str, Any]] = []
        if isinstance(payload.get("workers"), list):
            for w_item in payload["workers"]:
                if not isinstance(w_item, dict):
                    continue
                wk = str(w_item.get("key") or "").strip().upper()
                if not wk or wk in kept_set:
                    continue
                workers_out.append(
                    {
                        "key": wk,
                        "name": _sanitize_copy(w_item.get("name") or ""),
                        "status": _sanitize_copy(str(w_item.get("status") or "QUEUED").upper()),
                        "step": _sanitize_copy(w_item.get("step") or ""),
                        "started_ms": int(w_item.get("started_ms") or started_ms),
                        "ended_ms": int(w_item.get("ended_ms") or 0),
                    }
                )
        elif same_run:
            workers_out = [dict(w) for w in (prev.get("workers") or []) if w.get("key") not in kept_set]

        tag_preview = ", ".join(f"@{k}" for k in targets[:4])
        if len(targets) > 4:
            tag_preview += f" +{len(targets) - 4}"
        target_noun = f"{len(targets)} card" if len(targets) == 1 else f"{len(targets)} cards"
        target_clause = f"{target_noun} ({tag_preview})" if tag_preview else target_noun

        explicit_msg = _sanitize_copy(orch_in.get("message") or "").strip()
        if explicit_msg:
            orch_msg = explicit_msg
        elif phase == "planning":
            orch_msg = f"Gemini Planner: planning updates for {tag_preview or 'grid'}"
        elif phase == "working":
            orch_msg = f"Updating {target_clause}"
        elif phase == "done":
            dur_s = max(0.1, (ended_ms - started_ms) / 1000.0)
            orch_msg = f"Done · Updated {target_clause} in {dur_s:.1f}s"
        elif phase == "error":
            orch_msg = "Runner interrupted · inspect worker status"
        else:
            orch_msg = f"Waiting · {backend_label}"

        status_map = {
            "planning": "WORKING",
            "working": "WORKING",
            "waiting": "WAITING",
            "done": "DONE",
            "error": "ERROR",
        }
        orch_status = _sanitize_copy(str(orch_in.get("status") or status_map.get(phase, "WORKING")).upper())

        awaiting_runner = bool(payload.get("awaiting_runner"))
        default_ttl = 120000 if awaiting_runner else 30000
        lease_ttl_ms = max(40, int(payload.get("lease_ttl_ms") or (prev.get("lease_ttl_ms") if same_run else default_ttl) or default_ttl))
        raw_pid = payload.get("runner_pid") if "runner_pid" in payload else (prev.get("runner_pid") if same_run else None)
        runner_pid = int(raw_pid) if isinstance(raw_pid, int) and raw_pid > 0 else None
        with self._live_queue_lock:
            q_cnt = len(self._live_now_queue) + len(self._live_fifo_queue)
        if "queued_count" in payload:
            q_cnt = max(0, int(payload.get("queued_count") or 0))

        orch_obj = {
            "label": backend_label,
            "status": orch_status,
            "message": orch_msg,
            "started_ms": started_ms,
            "ended_ms": ended_ms,
        }
        next_state: dict[str, Any] = {
            "seq": self._worker_seq,
            "run_id": run_id,
            "phase": phase,
            "mode": str(payload.get("mode") or (prev.get("mode") if same_run else "") or ""),
            "backend_label": backend_label,
            "ready_count": ready_cnt,
            "targets": targets,
            "kept_keys": kept_keys,
            "runner_pid": runner_pid if phase in ("planning", "working") else None,
            "lease_ttl_ms": lease_ttl_ms,
            "lease_deadline_ms": (now_ms + lease_ttl_ms) if phase in ("planning", "working") else 0,
            "_pid_grace_ms": (now_ms + min(lease_ttl_ms, 900)) if runner_pid else 0,
            "_awaiting_runner": awaiting_runner if phase in ("planning", "working") else False,
            "staged_handoff": bool(payload.get("staged_handoff")) if phase in ("planning", "working") else False,
            "queued_count": q_cnt,
            "server_now_ms": now_ms,
            "orchestrator": orch_obj,
            "workers": workers_out,
            "last_run": prev.get("last_run"),
        }
        if phase in ("done", "error"):
            next_state["last_run"] = {
                "run_id": run_id,
                "phase": phase,
                "targets": list(targets),
                "kept_keys": list(kept_keys),
                "orchestrator": dict(orch_obj),
                "workers": [dict(w) for w in workers_out],
            }
        self._worker_runs_by_project[target_pid] = next_state
        return self._snapshot_worker_locked(target_pid, now_ms)

    def apply_worker_event(
        self,
        payload: dict[str, Any],
        project_id: str | None = None,
        broadcast: bool = True,
    ) -> dict[str, Any]:
        target_pid = self._resolve_worker_pid(project_id or payload.get("project_id"))
        now_ms = int(time.time() * 1000)
        with self._worker_lock:
            snap = self._apply_worker_event_locked(target_pid, payload, now_ms)
        if broadcast and target_pid == self.active_project_id:
            self._broadcast_workers(snap)
        return snap

    def mark_worker_cell_done(
        self,
        cell_key: str,
        step: str = "Ready",
        project_id: str | None = None,
        broadcast: bool = True,
        expected_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Mark a single staged worker DONE and transition to phase=done once all targets finish."""
        target_pid = self._resolve_worker_pid(project_id)
        ck = str(cell_key or "").strip().upper()
        now_ms = int(time.time() * 1000)
        should_broadcast = False
        with self._worker_lock:
            wr = self._get_worker_run_locked(target_pid)
            if expected_run_id is not None and str(wr.get("run_id") or "") != str(expected_run_id):
                snap = self._snapshot_worker_locked(target_pid, now_ms)
                snap["matched"] = False
                return snap
            workers = [dict(w) for w in (wr.get("workers") or [])]
            if not workers:
                return self._snapshot_worker_locked(target_pid, now_ms)
            updated = False
            for w in workers:
                if w.get("key") == ck:
                    w["status"] = "DONE"
                    w["step"] = _sanitize_copy(step or "Ready")
                    w["ended_ms"] = now_ms
                    updated = True
            if not updated:
                return self._snapshot_worker_locked(target_pid, now_ms)
            all_done = all(str(w.get("status") or "").upper() in ("DONE", "ERROR") for w in workers)
            phase = "done" if all_done else str(wr.get("phase") or "working")
            orch = dict(wr.get("orchestrator") or {})
            if all_done:
                started_ms = int(orch.get("started_ms") or now_ms)
                dur_s = max(0.1, (now_ms - started_ms) / 1000.0)
                orch["status"] = "DONE"
                orch["ended_ms"] = now_ms
                orch["message"] = f"Done · Updated {len(workers)} card{'s' if len(workers) != 1 else ''} in {dur_s:.1f}s"
            payload = {
                "run_id": wr.get("run_id") or f"run-{now_ms}",
                "phase": phase,
                "mode": wr.get("mode") or "",
                "backend_label": wr.get("backend_label") or DEFAULT_BACKEND_LABEL,
                "targets": list(wr.get("targets") or []),
                "kept_keys": list(wr.get("kept_keys") or []),
                "orchestrator": orch,
                "workers": workers,
                "awaiting_runner": not all_done and bool(wr.get("_awaiting_runner")),
            }
            snap = self._apply_worker_event_locked(target_pid, payload, now_ms)
            should_broadcast = broadcast and target_pid == self.active_project_id
        if should_broadcast:
            self._broadcast_workers(snap)
        return snap

    def _build_state_for_dir(
        self,
        pid: str,
        target_dir: pathlib.Path,
        *,
        is_active: bool,
        broadcast: bool = True,
        captured_state_version: int | None = None,
    ) -> dict[str, Any]:
        worker_snap = self.current_worker_status(project_id=pid, broadcast=broadcast)
        st = scan_workspace_state(
            target_dir,
            default_count=self.default_count,
            public_base_url=self.public_base_url,
            cell_ports=self.cell_ports,
            project_id=pid,
        )
        st["project_id"] = pid
        st["state_version"] = self.state_version if captured_state_version is None else captured_state_version
        st["server_now_ms"] = int(time.time() * 1000)
        st["worker_run"] = worker_snap
        st["projects"] = self.list_projects_summary(active_state=st if is_active else None)
        return st

    def current_state(self, project_id: str | None = None) -> dict[str, Any]:
        self.sync_projects_from_disk()
        with self._project_lock:
            if project_id is not None:
                if not is_valid_project_id(project_id):
                    raise ValueError(f"Invalid project_id: {project_id!r}")
                pid, target_dir = self._resolve_project_id_and_dir(project_id)
                if pid is None or target_dir is None:
                    raise KeyError(f"Unknown project_id: {project_id}")
            else:
                pid = self.active_project_id
                target_dir = self.watch_dir
            is_active = pid == self.active_project_id
            captured_version = self.state_version
        return self._build_state_for_dir(
            pid,
            target_dir,
            is_active=is_active,
            broadcast=True,
            captured_state_version=captured_version,
        )

    def _compute_disk_fingerprint(self, target_dir: pathlib.Path | None = None) -> str:
        scan_dir = target_dir if target_dir is not None else self.watch_dir
        parts: list[str] = []
        try:
            for entry in sorted(scan_dir.iterdir(), key=lambda p: p.name):
                if entry.name.startswith("."):
                    continue
                try:
                    st = entry.stat()
                    parts.append(f"{entry.name}:{st.st_ino}:{st.st_mtime_ns}:{st.st_size}")
                    if entry.is_dir():
                        for sub in sorted(entry.iterdir(), key=lambda p: p.name):
                            if sub.name.startswith("."):
                                continue
                            sst = sub.stat()
                            parts.append(f"{entry.name}/{sub.name}:{sst.st_ino}:{sst.st_mtime_ns}:{sst.st_size}")
                except OSError:
                    continue
        except OSError:
            pass
        return "|".join(parts)

    @property
    def state_version(self) -> int:
        with self._state_cond:
            return self._state_version

    def notify_state_change(self) -> int:
        with self._state_cond:
            self._state_version += 1
            ver = self._state_version
            self._state_cond.notify_all()
            return ver

    def wait_for_state_change(self, since_version: int, timeout_s: float) -> int:
        if timeout_s <= 0:
            return self.state_version
        deadline = time.monotonic() + float(timeout_s)
        with self._state_cond:
            while self._state_version <= since_version and not self._stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._state_cond.wait(timeout=remaining)
            return self._state_version

    def refresh_disk_fingerprint(self) -> None:
        with self._fingerprint_lock:
            self._last_fingerprint = self._compute_disk_fingerprint()

    def _broadcast_state(self) -> None:
        self.notify_state_change()
        state = self.current_state()
        if state.get("project_id") != self.active_project_id:
            return
        payload = json.dumps(state, ensure_ascii=False)
        with self._sse_lock:
            dead: list[queue.Queue[tuple[str, str]]] = []
            for client_q in self._sse_clients:
                try:
                    client_q.put_nowait(("state", payload))
                except queue.Full:
                    dead.append(client_q)
            for dq in dead:
                if dq in self._sse_clients:
                    self._sse_clients.remove(dq)

    def _broadcast_workers(self, snap: dict[str, Any]) -> None:
        self.notify_state_change()
        payload = json.dumps(snap, ensure_ascii=False)
        with self._sse_lock:
            dead: list[queue.Queue[tuple[str, str]]] = []
            for client_q in self._sse_clients:
                try:
                    replaced = False
                    with client_q.mutex:
                        for idx, item in enumerate(client_q.queue):
                            if item[0] == "workers":
                                client_q.queue[idx] = ("workers", payload)
                                replaced = True
                                break
                    if not replaced:
                        client_q.put_nowait(("workers", payload))
                except queue.Full:
                    dead.append(client_q)
            for dq in dead:
                if dq in self._sse_clients:
                    self._sse_clients.remove(dq)

    def _mark_manifest_ready(
        self,
        project_dir: pathlib.Path,
        project_id: str | None = None,
        expected_run_id: str | None = None,
    ) -> None:
        if project_id is None:
            manifest_path = project_dir / "grid_manifest.json"
            if not manifest_path.is_file():
                return
            with manifest_file_lock(project_dir):
                manifest = _read_manifest(project_dir)
                if manifest and manifest.get("status") != "ready":
                    manifest["status"] = "ready"
                    _atomic_write_json(manifest_path, manifest)
            return
        mig_marker = self.workspace_root / ".migration_in_progress.json"
        for _ in range(5):
            if mig_marker.is_file():
                time.sleep(0.005)
                continue
            resolved_pid, pdir = self._resolve_project_id_and_dir(project_id)
            if resolved_pid is None:
                return
            if pdir is None or not pdir.is_dir():
                if resolve_project_id(self.workspace_root, project_id) == project_id and not mig_marker.is_file():
                    return
                time.sleep(0.005)
                continue
            manifest_path = pdir / "grid_manifest.json"
            if not manifest_path.is_file():
                cur_pid, cur_dir = self._resolve_project_id_and_dir(project_id)
                if mig_marker.is_file() or cur_pid != resolved_pid or cur_dir != pdir:
                    time.sleep(0.005)
                    continue
                return
            retry = False
            with manifest_file_lock(pdir):
                cur_pid, cur_dir = self._resolve_project_id_and_dir(project_id)
                if mig_marker.is_file() or cur_pid != resolved_pid or cur_dir != pdir:
                    retry = True
                else:
                    with self._worker_lock:
                        cur_wr = self._worker_runs_by_project.get(resolved_pid)
                        if cur_wr is None and resolved_pid != project_id:
                            cur_wr = self._worker_runs_by_project.get(project_id)
                        has_wr = isinstance(cur_wr, dict)
                        cur_phase = str(cur_wr.get("phase") or "") if has_wr else ""
                        cur_run_id = str(cur_wr.get("run_id") or "") if has_wr else ""
                    if not has_wr:
                        post_pid, post_dir = self._resolve_project_id_and_dir(project_id)
                        if mig_marker.is_file() or post_pid != resolved_pid or post_dir != pdir:
                            retry = True
                        else:
                            return
                    elif cur_phase != "done":
                        return
                    elif expected_run_id is not None and cur_run_id != expected_run_id:
                        return
                    elif not manifest_path.is_file():
                        post_pid, post_dir = self._resolve_project_id_and_dir(project_id)
                        if mig_marker.is_file() or post_pid != resolved_pid or post_dir != pdir:
                            retry = True
                        else:
                            return
                    else:
                        manifest = _read_manifest(pdir)
                        post_pid, post_dir = self._resolve_project_id_and_dir(project_id)
                        if mig_marker.is_file() or post_pid != resolved_pid or post_dir != pdir:
                            retry = True
                        else:
                            if manifest and manifest.get("status") != "ready":
                                manifest["status"] = "ready"
                                _atomic_write_json(manifest_path, manifest)
                            return
            if retry:
                time.sleep(0.005)
                continue
            return

    def _complete_worker_cells(
        self,
        pid: str,
        cell_keys: list[str],
        expected_run_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Mark completed worker cells done silently and mark manifest ready before caller broadcasts."""
        if not cell_keys:
            return None, False
        prev_wr = self._peek_worker_status(pid)
        prev_seq = int((prev_wr or {}).get("seq") or 0)
        last_snap: dict[str, Any] | None = None
        for ck in cell_keys:
            snap = self.mark_worker_cell_done(
                ck,
                step="Ready",
                project_id=pid,
                broadcast=False,
                expected_run_id=expected_run_id,
            )
            if snap.get("matched") is False:
                return None, False
            last_snap = snap
        if last_snap is None:
            return None, False
        if last_snap.get("phase") == "done":
            ready_run_id = expected_run_id if expected_run_id is not None else str(last_snap.get("run_id") or "")
            pdir = self._resolve_project_dir_by_id(pid)
            if pdir is not None:
                self._mark_manifest_ready(pdir, project_id=pid, expected_run_id=ready_run_id)
        updated = int(last_snap.get("seq") or 0) != prev_seq
        return last_snap, updated

    def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            projects_changed = self.sync_projects_from_disk()
            with self._worker_lock:
                pre_ingest_run_ids = {
                    pid: str(run.get("run_id") or "")
                    for pid, run in self._worker_runs_by_project.items()
                    if isinstance(run, dict) and run.get("run_id")
                }
            ingested = self._ingest_staged_files()
            inactive_changed = False
            active_worker_changed = False
            active_worker_snap: dict[str, Any] | None = None

            ingested_by_pid: dict[str, list[str]] = {}
            for pid, ck in ingested:
                ingested_by_pid.setdefault(pid, []).append(ck)
            for pid, keys in ingested_by_pid.items():
                expected_rid = pre_ingest_run_ids.get(pid)
                if expected_rid is None and pid == self._legacy_default_id:
                    expected_rid = pre_ingest_run_ids.get("default")
                if expected_rid is None:
                    if pid != self.active_project_id:
                        inactive_changed = True
                    continue
                try:
                    snap, updated = self._complete_worker_cells(pid, keys, expected_run_id=expected_rid)
                except (ValueError, KeyError):
                    continue
                if updated:
                    if pid == self.active_project_id and snap is not None:
                        active_worker_snap = snap
                        active_worker_changed = True
                    else:
                        inactive_changed = True

            with self._project_lock:
                active_pid = self.active_project_id
                active_dir = self.watch_dir
            fp = self._compute_disk_fingerprint(active_dir)
            changed = False
            with self._fingerprint_lock:
                if fp != self._last_fingerprint:
                    self._last_fingerprint = fp
                    changed = True
            if changed:
                active_manifest = _read_manifest(active_dir)
                pref_type = active_manifest.get("artifact_type")
                if (
                    _count_existing_ready_cells(active_dir, preferred_type=pref_type) == 0
                    and active_manifest == {}
                ):
                    reset_snap: dict[str, Any] | None = None
                    with self._live_queue_lock:
                        live_busy = self._live_runner_busy
                    with self._worker_lock:
                        wr = self._get_worker_run_locked(active_pid)
                        cur_phase = str(wr.get("phase") or "idle")
                        if cur_phase != "idle" and (not live_busy or cur_phase in ("done", "error", "waiting")):
                            self._worker_seq += 1
                            fresh = default_worker_run_state(
                                self._count_ready_slots(active_pid),
                                wr.get("backend_label") or DEFAULT_BACKEND_LABEL,
                            )
                            fresh["seq"] = self._worker_seq
                            fresh["last_run"] = None
                            self._worker_runs_by_project[active_pid] = fresh
                            reset_snap = self._snapshot_worker_locked(active_pid, int(time.time() * 1000))
                    if reset_snap is not None:
                        self._broadcast_workers(reset_snap)

            # Scan all active-run projects unconditionally so direct writes in inactive
            # (non-staged) project dirs or files racing with refresh_disk_fingerprint() complete.
            pending_runs: list[tuple[str, str, list[str], dict[str, tuple[int, int]]]] = []
            with self._worker_lock:
                for pid, wr in list(self._worker_runs_by_project.items()):
                    if not isinstance(wr, dict):
                        continue
                    cur_phase = str(wr.get("phase") or "idle")
                    if not wr.get("_awaiting_runner") or cur_phase not in ("working", "waiting", "planning"):
                        continue
                    pending_keys = [
                        str(w.get("key") or "").upper()
                        for w in (wr.get("workers") or [])
                        if str(w.get("key") or "").strip()
                        and str(w.get("status") or "").upper() not in ("DONE", "ERROR")
                    ]
                    if pending_keys:
                        pending_runs.append(
                            (
                                pid,
                                str(wr.get("run_id") or ""),
                                pending_keys,
                                dict(self._staged_target_baselines.get(pid) or {}),
                            )
                        )

            for pid, run_id, pending_keys, baseline_map in pending_runs:
                pdir = self._resolve_project_dir_by_id(pid)
                if pdir is None or not pdir.is_dir():
                    continue
                pref_type = _read_manifest(pdir).get("artifact_type")
                completed_keys: list[str] = []
                for wk in pending_keys:
                    base = baseline_map.get(wk)
                    kind, src_p = _locate_cell_source(pdir, wk, preferred_type=pref_type)
                    if kind != "missing" and src_p is not None and src_p.is_file():
                        try:
                            fstat = src_p.stat()
                            sig = (int(fstat.st_mtime_ns), int(fstat.st_size))
                            if fstat.st_size > 0 and (base is None or sig != base):
                                completed_keys.append(wk)
                        except OSError:
                            pass
                if not completed_keys:
                    continue
                try:
                    snap, updated = self._complete_worker_cells(pid, completed_keys, expected_run_id=run_id)
                except (ValueError, KeyError):
                    continue
                if updated:
                    if pid == self.active_project_id and snap is not None:
                        active_worker_snap = snap
                        active_worker_changed = True
                    else:
                        inactive_changed = True

            now_ms = int(time.time() * 1000)
            expired_pids: list[str] = []
            expired_active_snap: dict[str, Any] | None = None
            with self._worker_lock:
                for pid in list(self._worker_runs_by_project.keys()):
                    exp_pid = self._check_worker_lease_locked(pid, now_ms)
                    if exp_pid:
                        expired_pids.append(exp_pid)
                        if exp_pid == self.active_project_id:
                            expired_active_snap = self._snapshot_worker_locked(exp_pid, now_ms)
                        else:
                            inactive_changed = True
            for exp_pid in expired_pids:
                self._reconcile_expired_manifest(exp_pid)

            if projects_changed:
                self._broadcast_state()
                self._broadcast_workers(self.current_worker_status(broadcast=False))
            else:
                final_worker_snap = expired_active_snap if expired_active_snap is not None else active_worker_snap
                if final_worker_snap is not None:
                    self._broadcast_workers(final_worker_snap)
                if changed or inactive_changed or active_worker_changed or expired_active_snap is not None:
                    self._broadcast_state()

            self._stop_event.wait(self.poll_interval)

    def resolve_reply_plan(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Resolve a reply payload against the current workspace and worker state."""
        st = self.current_state()
        return resolve_reply_plan(payload, st, default_count=self.default_count)

    def resolve_reply_targets(self, payload: dict[str, Any]) -> list[str]:
        """Return ordered target cell IDs for a reply payload."""
        return list(self.resolve_reply_plan(payload)["targets"])

    def stage_reply_workers(
        self,
        targets: list[str],
        kept_keys: list[str] | None = None,
        mode: str = "",
        message: str = "",
        phase: str = "working",
        backend_label: str = DEFAULT_BACKEND_LABEL,
        staged_handoff: bool = False,
        project_id: str | None = None,
        broadcast: bool = True,
    ) -> dict[str, Any] | None:
        """Stage targeted worker spinners and kept badges immediately."""
        target_pid = self._resolve_worker_pid(project_id)
        target_dir = self._resolve_project_dir_by_id(target_pid) or self.watch_dir
        clean_keep = [k for k in (kept_keys or []) if CELL_KEY_RE.match(str(k).upper())]
        keep_set = set(clean_keep)
        clean_targets = [t for t in (targets or []) if t not in keep_set]
        if not clean_targets:
            return None
        pref_type = _read_manifest(target_dir).get("artifact_type")
        baseline: dict[str, tuple[int, int]] = {}
        for tk in clean_targets:
            kind, src_p = _locate_cell_source(target_dir, tk, preferred_type=pref_type)
            if kind != "missing" and src_p is not None and src_p.is_file():
                try:
                    fst = src_p.stat()
                    baseline[tk] = (int(fst.st_mtime_ns), int(fst.st_size))
                except OSError:
                    pass
        with self._worker_lock:
            self._staged_target_baselines[target_pid] = baseline
            self._run_seq += 1
            reply_run_seq = self._run_seq
        now_ms = int(time.time() * 1000)
        tag_str = ", ".join(f"@{k}" for k in clean_targets[:4])
        if len(clean_targets) > 4:
            tag_str += f" +{len(clean_targets) - 4}"
        target_noun = "1 card" if len(clean_targets) == 1 else f"{len(clean_targets)} cards"
        if not message:
            if clean_keep:
                keep_str = ", ".join(f"@{k}" for k in clean_keep[:3])
                message = f"Keeping {keep_str} · regenerating {target_noun}"
            else:
                message = f"Regenerating {target_noun} ({tag_str})"
        return self.apply_worker_event(
            {
                "run_id": f"reply-{now_ms}-{reply_run_seq}",
                "phase": phase,
                "mode": mode,
                "backend_label": backend_label,
                "awaiting_runner": True,
                "staged_handoff": bool(staged_handoff),
                "lease_ttl_ms": 120000,
                "targets": clean_targets,
                "kept_keys": clean_keep,
                "orchestrator": {
                    "label": backend_label,
                    "status": "WAITING" if phase == "waiting" else "WORKING",
                    "message": message,
                    "started_ms": now_ms,
                },
                "workers": [
                    {
                        "key": k,
                        "status": "QUEUED",
                        "step": "Regenerating..." if mode in ("keep_and_regenerate", "regenerate_all") else "Queued",
                    }
                    for k in clean_targets
                ],
            },
            project_id=target_pid,
            broadcast=broadcast,
        )

    def _set_queued_count(self, count: int, project_id: str | None = None) -> None:
        target_pid = self._resolve_worker_pid(project_id)
        now_ms = int(time.time() * 1000)
        with self._worker_lock:
            self._worker_seq += 1
            wr = self._get_worker_run_locked(target_pid)
            wr["seq"] = self._worker_seq
            wr["queued_count"] = max(0, int(count))
            snap = self._snapshot_worker_locked(target_pid, now_ms)
        if target_pid == self.active_project_id:
            self._broadcast_workers(snap)

    def _ensure_live_dispatcher_locked(self) -> None:
        if self._live_dispatcher_thread is not None and self._live_dispatcher_thread.is_alive():
            return
        self._live_dispatcher_thread = threading.Thread(target=self._live_dispatcher_loop, daemon=True)
        self._live_dispatcher_thread.start()

    def _execute_live_job_locked(self, job: dict[str, Any], rem_queued: int) -> None:
        run_id = job["run_id"]
        job_pid = str(job.get("project_id") or self.active_project_id)
        job_dir = pathlib.Path(job.get("project_dir") or self.watch_dir)
        init_ev = dict(job["initial_event"])
        init_ev["queued_count"] = rem_queued
        try:
            self.apply_worker_event(init_ev, project_id=job_pid)
        finally:
            job["started_event"].set()

        try:
            run_grid_mod = _import_run_grid()
            chosen_model = str(job.get("model") or "").strip()
            worker_id = resolve_dock_model_id(chosen_model) if chosen_model else ""
            kind = job["kind"]
            if kind in ("generate", "regenerate_all", "branch_all"):
                run_grid_mod.run_design_grid(
                    topic=job["topic"],
                    out_dir=job_dir,
                    count=len(job.get("slots") or job["targets"]),
                    gen=int(job.get("target_gen") or 1),
                    worker_model=worker_id,
                    run_id=run_id,
                    backend=self._backend,
                    parent_gen=job.get("parent_gen"),
                    slots=job.get("slots") or None,
                    kept_keys=job.get("keep_keys") or None,
                    targets=job.get("targets") or None,
                )
            elif kind == "keep_and_regenerate":
                run_grid_mod.regenerate_around_keepers(
                    out_dir=job_dir,
                    keep_keys=job["keep_keys"],
                    target_keys=job["targets"],
                    instruction=job["instruction"],
                    worker_model=worker_id,
                    model_override=chosen_model,
                    attachments=job.get("attachments") or [],
                    run_id=run_id,
                    backend=self._backend,
                    target_gen=job.get("target_gen"),
                    slots=job.get("slots"),
                    parent_gen=job.get("parent_gen"),
                )
            else:
                run_grid_mod.revise_cells_batch(
                    out_dir=job_dir,
                    cell_keys=job["targets"],
                    instruction=job["instruction"],
                    run_id=run_id,
                    worker_model=worker_id,
                    model_override=chosen_model,
                    attachments=job.get("attachments") or [],
                    backend=self._backend,
                )
        except Exception as exc:
            err_note = _sanitize_copy(str(exc))[:96]
            self.apply_worker_event(
                {
                    "run_id": run_id,
                    "phase": "error",
                    "targets": job["targets"],
                    "kept_keys": job.get("keep_keys") or [],
                    "orchestrator": {
                        "label": DEFAULT_BACKEND_LABEL,
                        "status": "ERROR",
                        "message": f"Runner interrupted · {err_note or 'run failed'}",
                    },
                },
                project_id=job_pid,
            )

    def _live_dispatcher_loop(self) -> None:
        while not self._stop_event.is_set():
            job: dict[str, Any] | None = None
            rem_queued = 0
            with self._live_queue_lock:
                while (
                    not self._stop_event.is_set()
                    and not self._live_now_queue
                    and not self._live_fifo_queue
                ):
                    self._live_runner_busy = False
                    self._live_queue_cond.wait(timeout=0.5)
                if self._stop_event.is_set():
                    self._live_runner_busy = False
                    break
                if self._live_now_queue:
                    job = self._live_now_queue.pop(0)
                elif self._live_fifo_queue:
                    job = self._live_fifo_queue.pop(0)
                self._live_runner_busy = True
                rem_queued = len(self._live_now_queue) + len(self._live_fifo_queue)

            if job is None:
                continue

            with self._live_runner_lock:
                self._execute_live_job_locked(job, rem_queued)

    def _enqueue_live_job(self, job: dict[str, Any]) -> None:
        with self._live_queue_lock:
            self._ensure_live_dispatcher_locked()
            was_idle = (
                (not self._live_runner_busy)
                and (not self._live_now_queue)
                and (not self._live_fifo_queue)
            )
            if job.get("dispatch_mode") == "queue":
                self._live_fifo_queue.append(job)
            else:
                self._live_now_queue.append(job)
            q_cnt = len(self._live_now_queue) + len(self._live_fifo_queue)
            self._live_queue_cond.notify_all()

        if not was_idle:
            self._set_queued_count(q_cnt, project_id=job.get("project_id"))
            return
        job["started_event"].wait(timeout=1.0)

    def launch_live_generation_thread(
        self,
        topic: str,
        targets: list[str] | None = None,
        target_gen: int = 1,
        model: str = "",
        dispatch_mode: str = "now",
        kind: str = "generate",
        parent_gen: int | None = None,
        slots: list[str] | None = None,
        keep_keys: list[str] | None = None,
        project_id: str | None = None,
    ) -> None:
        """Enqueue serialized live grid generation, branch, or full regeneration."""
        clean_topic = str(topic or "").strip()
        if not clean_topic:
            return
        if targets is not None and len(targets) == 0:
            return
        target_pid = self._resolve_worker_pid(project_id)
        target_dir = self._resolve_project_dir_by_id(target_pid) or self.watch_dir
        clean_targets = list(targets if targets is not None else [f"{target_gen}{ALL_LETTERS[i]}" for i in range(self.default_count)])
        clean_keep = [k for k in (keep_keys or []) if parse_cell_key(k)]
        now_ms = int(time.time() * 1000)
        run_id = f"live-gen-{now_ms}"
        mode = "queue" if dispatch_mode == "queue" else "now"
        step_lbl = "Regenerating..." if kind in ("regenerate_all", "branch_all") else "Queued"
        job = {
            "kind": kind,
            "run_id": run_id,
            "project_id": target_pid,
            "project_dir": str(target_dir),
            "topic": clean_topic,
            "targets": clean_targets,
            "target_gen": target_gen,
            "parent_gen": parent_gen,
            "slots": list(slots or []),
            "keep_keys": clean_keep,
            "model": str(model or ""),
            "dispatch_mode": mode,
            "started_event": threading.Event(),
            "initial_event": {
                "run_id": run_id,
                "phase": "planning",
                "mode": kind,
                "runner_pid": os.getpid(),
                "lease_ttl_ms": 60000,
                "targets": clean_targets,
                "kept_keys": clean_keep,
                "orchestrator": {
                    "label": getattr(self._backend, "backend_label", DEFAULT_BACKEND_LABEL),
                    "status": "WORKING",
                    "message": f"Gemini Planner: planning {len(clean_targets)} variations",
                    "started_ms": now_ms,
                },
                "workers": [{"key": k, "status": "QUEUED", "step": step_lbl} for k in clean_targets],
            },
        }
        self._enqueue_live_job(job)

    def launch_live_keep_and_regenerate_thread(
        self,
        keep_keys: list[str],
        targets: list[str],
        instruction: str,
        model: str = "",
        attachments: list[dict[str, Any]] | None = None,
        dispatch_mode: str = "now",
        target_gen: int | None = None,
        slots: list[str] | None = None,
        parent_gen: int | None = None,
        project_id: str | None = None,
    ) -> None:
        """Enqueue serialized live regeneration around kept cards."""
        clean_keep = [k for k in keep_keys if CELL_KEY_RE.match(k)]
        keep_set = set(clean_keep)
        clean_targets = [t for t in targets if t not in keep_set]
        if not clean_targets or not instruction.strip():
            return
        target_pid = self._resolve_worker_pid(project_id)
        target_dir = self._resolve_project_dir_by_id(target_pid) or self.watch_dir
        now_ms = int(time.time() * 1000)
        run_id = f"live-keep-{now_ms}"
        keep_str = ", ".join(f"@{k}" for k in clean_keep[:4])
        mode = "queue" if dispatch_mode == "queue" else "now"
        gen_tag = f"Gen {target_gen} · " if target_gen else ""
        job = {
            "kind": "keep_and_regenerate",
            "run_id": run_id,
            "project_id": target_pid,
            "project_dir": str(target_dir),
            "keep_keys": clean_keep,
            "targets": clean_targets,
            "target_gen": target_gen,
            "slots": list(slots or []),
            "parent_gen": parent_gen,
            "instruction": instruction,
            "model": str(model or ""),
            "attachments": list(attachments or []),
            "dispatch_mode": mode,
            "started_event": threading.Event(),
            "initial_event": {
                "run_id": run_id,
                "phase": "planning",
                "mode": "keep_and_regenerate",
                "runner_pid": os.getpid(),
                "lease_ttl_ms": 60000,
                "targets": clean_targets,
                "kept_keys": clean_keep,
                "orchestrator": {
                    "label": getattr(self._backend, "backend_label", DEFAULT_BACKEND_LABEL),
                    "status": "WORKING",
                    "message": f"{gen_tag}Keeping {keep_str} · planning {len(clean_targets)} new variations",
                    "started_ms": now_ms,
                },
                "workers": [{"key": k, "status": "QUEUED", "step": "Regenerating..."} for k in clean_targets],
            },
        }
        self._enqueue_live_job(job)

    def launch_live_revision_thread(
        self,
        targets: list[str],
        instruction: str,
        model: str = "",
        attachments: list[dict[str, Any]] | None = None,
        dispatch_mode: str = "now",
        project_id: str | None = None,
    ) -> None:
        """Enqueue serialized live batch revision thread for targeted cells."""
        if not targets or not instruction.strip():
            return
        target_pid = self._resolve_worker_pid(project_id)
        target_dir = self._resolve_project_dir_by_id(target_pid) or self.watch_dir
        now_ms = int(time.time() * 1000)
        run_id = f"live-{now_ms}"
        tag_str = ", ".join(f"@{k}" for k in targets[:4])
        if len(targets) > 4:
            tag_str += f" +{len(targets) - 4}"
        mode = "queue" if dispatch_mode == "queue" else "now"
        job = {
            "kind": "revise",
            "run_id": run_id,
            "project_id": target_pid,
            "project_dir": str(target_dir),
            "targets": list(targets),
            "keep_keys": [],
            "instruction": instruction,
            "model": str(model or ""),
            "attachments": list(attachments or []),
            "dispatch_mode": mode,
            "started_event": threading.Event(),
            "initial_event": {
                "run_id": run_id,
                "phase": "planning" if len(targets) >= 2 else "working",
                "mode": "revise",
                "runner_pid": os.getpid(),
                "lease_ttl_ms": 45000,
                "targets": list(targets),
                "kept_keys": [],
                "orchestrator": {
                    "label": getattr(self._backend, "backend_label", DEFAULT_BACKEND_LABEL),
                    "status": "WORKING",
                    "message": (
                        f"Gemini Planner: planning updates for {tag_str}"
                        if len(targets) >= 2
                        else f"Updating 1 card ({tag_str})"
                    ),
                    "started_ms": now_ms,
                },
                "workers": [{"key": k, "status": "QUEUED", "step": "Queued"} for k in targets],
            },
        }
        self._enqueue_live_job(job)

    def _write_server_dotfile(self) -> None:
        dot_path = self.workspace_root / ".grid_server.json"
        tmp_path = self.workspace_root / f".grid_server.{os.getpid()}.tmp"
        data = {
            "port": self.port,
            "pid": os.getpid(),
            "updated_ms": int(time.time() * 1000),
        }
        try:
            tmp_path.write_text(json.dumps(data), encoding="utf-8")
            _replace_with_retry(tmp_path, dot_path)
        except OSError:
            pass

    def _remove_server_dotfile(self) -> None:
        dot_path = self.workspace_root / ".grid_server.json"
        try:
            if dot_path.is_file():
                meta = json.loads(dot_path.read_text(encoding="utf-8"))
                if int(meta.get("pid") or 0) in (0, os.getpid()):
                    dot_path.unlink(missing_ok=True)
        except Exception:
            try:
                dot_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _start_cell_port_servers(self) -> None:
        if not self.enable_cell_ports:
            return
        next_port = self.cell_port_base if self.cell_port_base else (self.port + 1)
        for idx in range(self.default_count):
            key = f"1{ALL_LETTERS[idx]}"
            bound = choose_available_port(next_port, host=self.host, max_scan=128)
            next_port = bound + 1
            handler_cls = _make_cell_port_handler(self.watch_dir, key, public_host=self.public_host)
            csrv = _QuietThreadingHTTPServer((self.host, bound), handler_cls)
            self.cell_ports[key] = int(csrv.server_address[1])
            self._cell_servers.append(csrv)
            t = threading.Thread(target=csrv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            t.start()

    def start(self) -> int:
        chosen_port = choose_available_port(self.requested_port, host=self.host, max_scan=96)
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send_bytes(
                self,
                status: int,
                content_type: str,
                data: bytes,
                head_only: bool = False,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                if extra_headers:
                    for h_key, h_val in extra_headers.items():
                        self.send_header(h_key, h_val)
                self.end_headers()
                if not head_only:
                    self.wfile.write(data)

            def _send_json(self, status: int, obj: dict[str, Any], head_only: bool = False) -> None:
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status, "application/json; charset=utf-8", raw, head_only=head_only)

            def _check_request_allowed(self, *, head_only: bool = False) -> bool:
                err = _validate_request_host_and_origin(
                    self.headers,
                    server_port=outer.port,
                    public_host=outer.public_host,
                )
                if err is not None:
                    self._send_json(403, {"ok": False, "error": err}, head_only=head_only)
                    return False
                return True

            def do_HEAD(self) -> None:
                self._handle_get(head_only=True)

            def do_OPTIONS(self) -> None:
                if not self._check_request_allowed():
                    return
                self.send_response(204)
                self.send_header("Allow", "GET, HEAD, POST, OPTIONS")
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()

            def do_GET(self) -> None:
                self._handle_get(head_only=False)

            def _handle_get(self, head_only: bool = False) -> None:
                if not self._check_request_allowed(head_only=head_only):
                    return
                parsed = urllib.parse.urlsplit(self.path)
                route = parsed.path

                if route in ("/", "/index.html"):
                    body = (outer.web_dir / "index.html").read_bytes()
                    self._send_bytes(200, "text/html; charset=utf-8", body, head_only=head_only)
                    return
                if route == "/styles.css":
                    body = (outer.web_dir / "styles.css").read_bytes()
                    self._send_bytes(200, "text/css; charset=utf-8", body, head_only=head_only)
                    return
                if route == "/app.js":
                    body = (outer.web_dir / "app.js").read_bytes()
                    self._send_bytes(200, "application/javascript; charset=utf-8", body, head_only=head_only)
                    return
                if route == "/favicon.ico":
                    self._send_bytes(204, "image/x-icon", b"", head_only=head_only)
                    return
                if route == "/api/state":
                    self._send_json(200, outer.current_state(), head_only=head_only)
                    return
                if route == "/api/projects":
                    outer.sync_projects_from_disk()
                    self._send_json(
                        200,
                        {
                            "active_project_id": outer.active_project_id,
                            "projects": outer.list_projects_summary(),
                            "state_version": outer.state_version,
                            "server_now_ms": int(time.time() * 1000),
                        },
                        head_only=head_only,
                    )
                    return
                if route == "/api/models":
                    self._send_json(
                        200,
                        {"models": fetch_live_dock_models(), "hasApiKey": bool(get_api_key())},
                        head_only=head_only,
                    )
                    return
                if route == "/api/status":
                    self._send_json(200, outer.current_worker_status(), head_only=head_only)
                    return
                if route == "/api/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()

                    client_q: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=32)
                    with outer._sse_lock:
                        outer._sse_clients.append(client_q)
                    try:
                        init_state = outer.current_state()
                        init_payload = json.dumps(init_state, ensure_ascii=False)
                        init_workers = json.dumps(init_state["worker_run"], ensure_ascii=False)
                        self.wfile.write(f"event: state\ndata: {init_payload}\n\n".encode("utf-8"))
                        self.wfile.write(f"event: workers\ndata: {init_workers}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        while not outer._stop_event.is_set():
                            try:
                                ev_name, msg = client_q.get(timeout=2.0)
                                self.wfile.write(f"event: {ev_name}\ndata: {msg}\n\n".encode("utf-8"))
                                self.wfile.flush()
                            except queue.Empty:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        with outer._sse_lock:
                            if client_q in outer._sse_clients:
                                outer._sse_clients.remove(client_q)
                    return

                if route.startswith("/sites/"):
                    sites_headers = {"Content-Security-Policy": _SITES_CSP}
                    rest = route[len("/sites/") :]
                    if "/" not in rest:
                        key = rest.upper()
                        if CELL_KEY_RE.match(key):
                            loc = f"/sites/{key}/"
                            if parsed.query:
                                loc = f"{loc}?{parsed.query}"
                            self.send_response(302)
                            self.send_header("Location", loc)
                            self.send_header("Content-Security-Policy", _SITES_CSP)
                            self.end_headers()
                            return
                        self._send_bytes(404, "text/plain; charset=utf-8", b"Not found", extra_headers=sites_headers)
                        return
                    key_raw, sub = rest.split("/", 1)
                    key = key_raw.upper()
                    if not CELL_KEY_RE.match(key):
                        self._send_bytes(404, "text/plain; charset=utf-8", b"Invalid cell key", extra_headers=sites_headers)
                        return
                    qs = urllib.parse.parse_qs(parsed.query)
                    p_vals = qs.get("p") or []
                    raw_p = str(p_vals[0]) if p_vals else ""
                    if raw_p:
                        if not is_valid_project_id(raw_p):
                            self._send_bytes(400, "text/plain; charset=utf-8", b"Invalid project id", head_only=head_only, extra_headers=sites_headers)
                            return
                        outer.sync_projects_from_disk()
                        target_dir = outer._resolve_project_dir_by_id(raw_p)
                        if target_dir is None or not target_dir.is_dir():
                            self._send_bytes(404, "text/plain; charset=utf-8", b"Project not found", head_only=head_only, extra_headers=sites_headers)
                            return
                    else:
                        target_dir = outer.watch_dir
                    status, ctype, body = render_cell_response(target_dir, key, sub)
                    self._send_bytes(status, ctype, body, head_only=head_only, extra_headers=sites_headers)
                    return

                self._send_bytes(404, "text/plain; charset=utf-8", b"Route not found", head_only=head_only)

            def _handle_create_project(self, payload: dict[str, Any]) -> None:
                topic_in = str(payload.get("topic") or "").strip()
                raw_cnt = payload.get("count")
                cnt_in: int | None = None
                if raw_cnt is not None and not (isinstance(raw_cnt, str) and raw_cnt.strip() == ""):
                    if isinstance(raw_cnt, (bool, float)):
                        self._send_json(400, {"ok": False, "error": "Invalid count"})
                        return
                    try:
                        cnt_in = int(raw_cnt)
                    except (TypeError, ValueError):
                        self._send_json(400, {"ok": False, "error": "Invalid count"})
                        return
                raw_art = payload.get("artifact_type")
                art_in: str | None = (
                    str(raw_art).strip()
                    if raw_art is not None and str(raw_art).strip() != ""
                    else None
                )
                with outer._project_lock:
                    with projects_file_lock(outer.workspace_root):
                        outer.sync_projects_from_disk_locked()
                        pid, pdir, _legacy, _created = outer.create_new_project_locked(
                            topic=topic_in,
                            count=cnt_in,
                            artifact_type=art_in,
                            allow_dedup=True,
                        )
                        outer.notify_state_change()
                        state = outer._build_state_for_dir(
                            pid,
                            pdir,
                            is_active=(pid == outer.active_project_id),
                            broadcast=False,
                        )
                outer._broadcast_state()
                outer._broadcast_workers(outer.current_worker_status(broadcast=False))
                self._send_json(200, {"ok": True, "project_id": state["project_id"], "state": state})

            def do_POST(self) -> None:
                if not self._check_request_allowed():
                    return
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path not in ("/api/reply", "/api/worker_event", "/api/projects", "/api/projects/switch"):
                    self._send_json(404, {"ok": False, "error": "Unknown endpoint"})
                    return
                content_type = str(self.headers.get("Content-Type") or "")
                if content_type.split(";", 1)[0].strip().lower() != "application/json":
                    self._send_json(415, {"ok": False, "error": "Content-Type must be application/json"})
                    return
                raw_lengths = self.headers.get_all("Content-Length") or []
                if len(raw_lengths) > 1:
                    self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
                    return
                if not raw_lengths:
                    length = 0
                else:
                    raw_length = raw_lengths[0].strip()
                    if not raw_length or not raw_length.isascii() or not raw_length.isdigit():
                        self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
                        return
                    try:
                        length = int(raw_length)
                    except ValueError:
                        self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
                        return
                if length > MAX_POST_BODY_BYTES:
                    self._send_json(413, {"ok": False, "error": "Request body too large"})
                    return
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
                try:
                    payload = json.loads(raw)
                    if not isinstance(payload, dict):
                        payload = {}
                except Exception:
                    self._send_json(400, {"ok": False, "error": "Invalid JSON body"})
                    return

                if parsed.path == "/api/projects":
                    self._handle_create_project(payload)
                    return

                if parsed.path == "/api/projects/switch":
                    action = str(payload.get("action") or "").strip().lower()
                    if action in ("new", "create"):
                        self._handle_create_project(payload)
                        return
                    raw_pid = payload.get("project_id")
                    if not is_valid_project_id(raw_pid):
                        self._send_json(400, {"ok": False, "error": "Invalid project_id"})
                        return
                    sw_err: tuple[int, str] | None = None
                    state: dict[str, Any] = {}
                    with outer._project_lock:
                        with projects_file_lock(outer.workspace_root):
                            outer.sync_projects_from_disk_locked()
                            try:
                                pid, pdir = outer.switch_project_locked(raw_pid)
                            except ValueError as exc:
                                sw_err = (400, str(exc))
                            except KeyError as exc:
                                sw_err = (404, str(exc.args[0]) if exc.args else str(exc))
                            else:
                                outer.notify_state_change()
                                state = outer._build_state_for_dir(
                                    pid,
                                    pdir,
                                    is_active=(pid == outer.active_project_id),
                                    broadcast=False,
                                )
                    if sw_err is not None:
                        self._send_json(sw_err[0], {"ok": False, "error": sw_err[1]})
                        return
                    outer._broadcast_state()
                    outer._broadcast_workers(outer.current_worker_status(broadcast=False))
                    self._send_json(200, {"ok": True, "project_id": state["project_id"], "state": state})
                    return

                if parsed.path == "/api/worker_event":
                    raw_ev_pid = payload.get("project_id")
                    resolved_ev_pid: str | None = None
                    if raw_ev_pid is not None and raw_ev_pid != "":
                        if not is_valid_project_id(raw_ev_pid):
                            self._send_json(400, {"ok": False, "error": "Invalid project_id"})
                            return
                        outer.sync_projects_from_disk()
                        resolved_ev_pid, ev_dir = outer._resolve_project_id_and_dir(raw_ev_pid)
                        if resolved_ev_pid is None or ev_dir is None:
                            self._send_json(404, {"ok": False, "error": "Unknown project"})
                            return
                    try:
                        resolved_ev_pid = outer._resolve_worker_pid(resolved_ev_pid)
                    except ValueError:
                        self._send_json(400, {"ok": False, "error": "Invalid project_id"})
                        return
                    except KeyError:
                        self._send_json(404, {"ok": False, "error": "Unknown project"})
                        return
                    try:
                        snap = outer.apply_worker_event(payload, project_id=resolved_ev_pid)
                    except ValueError:
                        self._send_json(400, {"ok": False, "error": "Invalid worker event payload"})
                        return
                    except KeyError:
                        self._send_json(404, {"ok": False, "error": "Unknown project"})
                        return
                    self._send_json(200, {"ok": True, "status": snap})
                    return

                raw_reply_pid = payload.get("project_id")
                has_reply_pid = raw_reply_pid is not None and raw_reply_pid != ""
                if has_reply_pid and not is_valid_project_id(raw_reply_pid):
                    self._send_json(400, {"ok": False, "error": "Invalid project_id"})
                    return

                has_live_runner = False
                if outer.enable_live_runner:
                    run_grid_mod = _import_run_grid()
                    has_live_runner = (outer._backend is not None) or run_grid_mod.has_live_runner_configured()
                staged_worker_snap: dict[str, Any] | None = None
                did_stage_waiting = False
                was_active = False
                reply_err: tuple[int, str] | None = None
                blocked_plan: dict[str, Any] | None = None
                target_pid = ""
                plan: dict[str, Any] = {}
                plan_mode = ""
                result: dict[str, Any] = {}
                with outer._project_lock:
                    with projects_file_lock(outer.workspace_root):
                        outer.sync_projects_from_disk_locked()
                        if has_reply_pid:
                            try:
                                target_pid, target_dir = outer.switch_project_locked(raw_reply_pid)
                            except ValueError as exc:
                                reply_err = (400, str(exc))
                                target_dir = outer.watch_dir
                            except KeyError as exc:
                                reply_err = (404, str(exc.args[0]) if exc.args else str(exc))
                                target_dir = outer.watch_dir
                        else:
                            target_pid = outer.active_project_id
                            target_dir = outer.watch_dir

                        if reply_err is None:
                            pre_state = outer._build_state_for_dir(
                                target_pid,
                                target_dir,
                                is_active=(target_pid == outer.active_project_id),
                                broadcast=False,
                            )
                            plan = resolve_reply_plan(payload, pre_state, default_count=outer.default_count)
                            plan_mode = plan["mode"]
                            if plan_mode == "blocked":
                                blocked_plan = plan
                            else:
                                dispatch_payload = dict(payload)
                                if dispatch_payload.get("gen") is None or str(dispatch_payload.get("gen")).strip() == "":
                                    dispatch_payload["gen"] = int(pre_state.get("max_gen") or 1)
                                if plan_mode in ("keep_and_regenerate", "branch_all") and plan.get("parent_gen") is not None:
                                    dispatch_payload.setdefault("parent_gen", plan.get("parent_gen"))

                                result = dispatch_reply(
                                    watch_dir=target_dir,
                                    payload=dispatch_payload,
                                    conversation_id="" if outer.enable_live_runner else outer.conversation_id,
                                    standalone=True if outer.enable_live_runner else outer.standalone,
                                )
                                if result.get("ok"):
                                    targets = plan["targets"]
                                    kept_keys = plan["keep"]
                                    target_gen = plan["target_gen"]
                                    plan_slots = list(plan.get("slots") or [])
                                    parent_gen = plan.get("parent_gen")
                                    msg_txt = str(payload.get("message") or payload.get("formatted") or result.get("formatted") or "").strip()

                                    should_update_manifest = (
                                        plan_mode in ("keep_and_regenerate", "branch_all", "regenerate_all")
                                        and bool(plan_slots)
                                        and target_gen is not None
                                    )
                                    stage_wait_msg = ""
                                    if outer.enable_live_runner and not has_live_runner:
                                        did_stage_waiting = True
                                        stage_wait_msg = "Queued for Antigravity · export GEMINI_API_KEY for direct browser runs"
                                    elif (not outer.enable_live_runner) and targets and msg_txt:
                                        did_stage_waiting = True
                                        stage_wait_msg = (
                                            f"Gen {target_gen} · Queued keeping {', '.join('@' + k for k in kept_keys[:3])}"
                                            if kept_keys
                                            else f"Queued for Antigravity · {len(targets)} card{'s' if len(targets) != 1 else ''}"
                                        )
                                    if should_update_manifest or did_stage_waiting:
                                        manifest_path = target_dir / "grid_manifest.json"
                                        with manifest_file_lock(target_dir):
                                            if should_update_manifest:
                                                manifest = _read_manifest(target_dir)
                                                manifest["kept_keys"] = list(kept_keys)
                                                ensure_generation_record(
                                                    manifest,
                                                    gen_num=int(target_gen),
                                                    slots=plan_slots,
                                                    kept_keys=kept_keys,
                                                    target_keys=targets,
                                                    parent_gen=parent_gen,
                                                    instruction=msg_txt,
                                                    base_count=int(manifest.get("count") or outer.default_count or len(plan_slots)),
                                                )
                                                _atomic_write_json(manifest_path, manifest)
                                            if did_stage_waiting:
                                                staged_worker_snap = outer.stage_reply_workers(
                                                    targets=targets,
                                                    kept_keys=kept_keys,
                                                    mode=plan_mode,
                                                    phase="waiting",
                                                    message=stage_wait_msg,
                                                    project_id=target_pid,
                                                    broadcast=False,
                                                )

                                    outer.touch_project_metadata_locked(target_pid, bump_updated_at=True)
                                    was_active = target_pid == outer.active_project_id

                if reply_err is not None:
                    self._send_json(reply_err[0], {"ok": False, "error": reply_err[1]})
                    return
                if blocked_plan is not None:
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "dispatched": False,
                            "mode": "blocked",
                            "plan": blocked_plan,
                            "targets": [],
                            "kept_keys": [],
                            "slots": [],
                            "generation": None,
                        },
                    )
                    return

                if result.get("ok"):
                    targets = plan["targets"]
                    kept_keys = plan["keep"]
                    target_gen = plan["target_gen"]
                    plan_slots = list(plan.get("slots") or [])
                    parent_gen = plan.get("parent_gen")
                    msg_txt = str(payload.get("message") or payload.get("formatted") or result.get("formatted") or "").strip()
                    result["project_id"] = target_pid

                    result["plan"] = plan
                    result["targets"] = targets
                    result["kept_keys"] = kept_keys
                    result["slots"] = plan_slots
                    result["generation"] = target_gen

                    if outer.enable_live_runner:
                        chosen_model = str(result.get("model") or payload.get("model") or DEFAULT_DOCK_MODEL)
                        dispatch_mode = str(result.get("dispatch_mode") or "now")
                        saved_atts = result.get("attachments") or []

                        if not has_live_runner:
                            result["dispatched"] = False
                            result["mode"] = "queued"
                            result["worker_run"] = staged_worker_snap
                        elif plan_mode in ("generate", "regenerate_all", "branch_all") and msg_txt:
                            outer.launch_live_generation_thread(
                                topic=msg_txt,
                                targets=targets,
                                target_gen=int(target_gen or 1),
                                model=chosen_model,
                                dispatch_mode=dispatch_mode,
                                kind=plan_mode,
                                parent_gen=parent_gen,
                                slots=plan_slots,
                                keep_keys=kept_keys,
                                project_id=target_pid,
                            )
                            result["dispatched"] = True
                            result["mode"] = "live_runner"
                            result["worker_run"] = outer.current_worker_status(project_id=target_pid)
                        elif plan_mode == "keep_and_regenerate" and targets and msg_txt:
                            outer.launch_live_keep_and_regenerate_thread(
                                keep_keys=kept_keys,
                                targets=targets,
                                instruction=msg_txt,
                                model=chosen_model,
                                attachments=saved_atts,
                                dispatch_mode=dispatch_mode,
                                target_gen=target_gen,
                                slots=plan_slots,
                                parent_gen=parent_gen,
                                project_id=target_pid,
                            )
                            result["dispatched"] = True
                            result["mode"] = "live_runner"
                            result["worker_run"] = outer.current_worker_status(project_id=target_pid)
                        elif targets and msg_txt:
                            outer.launch_live_revision_thread(
                                targets=targets,
                                instruction=msg_txt,
                                model=chosen_model,
                                attachments=saved_atts,
                                dispatch_mode=dispatch_mode,
                                project_id=target_pid,
                            )
                            result["dispatched"] = True
                            result["mode"] = "live_runner"
                            result["worker_run"] = outer.current_worker_status(project_id=target_pid)
                    elif did_stage_waiting:
                        if staged_worker_snap is not None:
                            result["worker_run"] = staged_worker_snap
                if was_active and staged_worker_snap is not None:
                    outer._broadcast_workers(staged_worker_snap)
                if result.get("ok") and was_active and did_stage_waiting:
                    outer.refresh_disk_fingerprint()
                status_code = 200 if result.get("ok") else 400
                outer._broadcast_state()
                self._send_json(status_code, result)

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        self._httpd = _QuietThreadingHTTPServer((self.host, chosen_port), Handler)
        self.port = int(self._httpd.server_address[1])
        self._write_server_dotfile()
        self._start_cell_port_servers()
        self._recover_staged_files_on_start()
        self._last_fingerprint = self._compute_disk_fingerprint()
        self._stop_event.clear()

        self._server_thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
        )
        self._server_thread.start()

        self._last_fingerprint = self._compute_disk_fingerprint()
        self._watcher_thread = threading.Thread(target=self._watch_loop, daemon=True)
        self._watcher_thread.start()
        return self.port

    def stop(self) -> None:
        self._stop_event.set()
        self.notify_state_change()
        with self._live_queue_lock:
            self._live_queue_cond.notify_all()
        self._remove_server_dotfile()
        for csrv in self._cell_servers:
            try:
                csrv.shutdown()
                csrv.server_close()
            except Exception:
                pass
        self._cell_servers.clear()

        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None

        if self._server_thread is not None:
            self._server_thread.join(timeout=2.0)
            self._server_thread = None
        if self._watcher_thread is not None:
            self._watcher_thread.join(timeout=2.0)
            self._watcher_thread = None
        if self._live_dispatcher_thread is not None:
            self._live_dispatcher_thread.join(timeout=2.0)
            self._live_dispatcher_thread = None


def _strip_scripts_for_static_preview(markup: str) -> str:
    """Strip executable script blocks and inline event attributes for sandboxed srcdoc previews."""
    without_scripts = re.sub(
        r"<script\b[^>]*>[\s\S]*?(?:</script>|$)",
        "",
        markup or "",
        flags=re.IGNORECASE,
    )
    return re.sub(
        r"""\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""",
        "",
        without_scripts,
        flags=re.IGNORECASE,
    )


def export_snapshot_html(
    watch_dir: pathlib.Path,
    out_path: pathlib.Path,
    live_url: str = "",
) -> pathlib.Path:
    """Export a clean self-contained HTML snapshot of the current Studio Sheet."""
    resolved_dir = resolve_active_project_dir(pathlib.Path(watch_dir).resolve())
    state = scan_workspace_state(resolved_dir, public_base_url=live_url)
    pref_type = state.get("artifact_type")
    gen_obj = state["generations"][-1]
    cards_html: list[str] = []

    for cell in gen_obj["cells"]:
        key = cell["key"]
        kind, src_path = _locate_cell_source(resolved_dir, key, preferred_type=pref_type)
        preview = '<div class="empty">Pending</div>'
        if src_path is not None and src_path.is_file():
            raw = src_path.read_text(encoding="utf-8", errors="replace")
            if kind == "svg":
                rep_svg, _ = recover_markup(raw, kind="svg", title=cell["name"])
                preview = f'<div class="svg-wrap">{_strip_scripts_for_static_preview(rep_svg)}</div>'
            else:
                rep_html, _ = recover_markup(raw, kind="html", title=cell["name"])
                safe_srcdoc = html.escape(_strip_scripts_for_static_preview(rep_html), quote=True)
                preview = f'<iframe sandbox="" srcdoc="{safe_srcdoc}" title="{html.escape(key)}"></iframe>'
        kept_badge = '<span class="kept">Kept</span>' if cell.get("kept") else ""
        cards_html.append(
            f'<article class="card{" is-kept" if cell.get("kept") else ""}">'
            f'<header><span class="key">{html.escape(key)}</span>'
            f'<span class="name">{html.escape(_sanitize_copy(cell["name"]))}</span>{kept_badge}</header>'
            f'<div class="stage">{preview}</div>'
            "</article>"
        )

    safe_topic = html.escape(_sanitize_copy(state["topic"]))
    safe_badge = html.escape(_sanitize_copy(state["timing"]["badge_text"]))
    live_anchor = (
        f'<a class="live-link" href="{html.escape(live_url)}" target="_blank" rel="noopener">Open Live Studio Sheet</a>'
        if live_url
        else ""
    )

    doc = f"""<!DOCTYPE html>
<!-- Copyright 2026 Google LLC. Licensed under the Apache License, Version 2.0. -->
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Flash Design Grid Snapshot · {safe_topic}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: #0d1117; color: #e6edf3; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif; padding: 16px; }}
  .head {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }}
  .title {{ font-size: 15px; font-weight: 700; }}
  .badge {{ font-size: 11px; color: #56d364; background: rgba(63, 185, 80, 0.14); border: 1px solid rgba(63, 185, 80, 0.45); padding: 3px 10px; border-radius: 999px; }}
  .live-link {{ font-size: 12px; color: #58a6ff; text-decoration: none; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 12px; }}
  .card {{ background: #161b22; border: 1px solid #30363d; border-radius: 9px; overflow: hidden; display: flex; flex-direction: column; height: 220px; }}
  .card.is-kept {{ border-color: #3fb950; box-shadow: 0 0 0 1px #3fb950; }}
  .card header {{ display: flex; align-items: center; gap: 6px; padding: 6px 8px; border-bottom: 1px solid #21262d; font-size: 11px; }}
  .key {{ font-weight: 800; color: #f0f6fc; background: #0d1117; border: 1px solid #30363d; padding: 1px 6px; border-radius: 4px; }}
  .name {{ flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #8b949e; }}
  .kept {{ font-size: 10px; font-weight: 700; color: #fff; background: #238636; padding: 1px 6px; border-radius: 999px; }}
  .stage {{ flex: 1; position: relative; overflow: hidden; background: #0d1117; }}
  .stage iframe {{ width: 1120px; height: 680px; border: 0; transform: scale(0.26); transform-origin: 0 0; pointer-events: none; }}
  .svg-wrap {{ width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; padding: 10px; }}
  .svg-wrap svg {{ max-width: 82%; max-height: 82%; }}
  .empty {{ width: 100%; height: 100%; display: grid; place-items: center; color: #8b949e; font-size: 12px; }}
</style>
</head>
<body>
  <div class="head">
    <div class="title">Flash Design Grid · {safe_topic}</div>
    <span class="badge">{safe_badge}</span>
    {live_anchor}
  </div>
  <main class="grid">{''.join(cards_html)}</main>
</body>
</html>
"""
    out_path = pathlib.Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Flash Design Grid Studio Sheet Server")
    parser.add_argument("--dir", required=True, help="Watched output directory (e.g. ./workspace)")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8970, help="Preferred Studio Sheet port (default: 8970)")
    parser.add_argument("--count", type=int, default=16, help="Default slot count 1..16 (default: 16)")
    parser.add_argument("--conversation-id", default="", help="Optional thread identifier for queued replies")
    parser.add_argument("--standalone", action="store_true", help="Queue replies locally without dispatching live runs")
    parser.add_argument("--live-runner", action="store_true", help="Run live Gemini API generation and revisions directly on reply submit")
    parser.add_argument("--cell-ports", action="store_true", help="Also bind 1:1 dedicated per-cell static ports")
    parser.add_argument("--cell-port-base", type=int, default=None, help="Starting port for 1:1 per-cell listeners")
    parser.add_argument("--public-host", default="", help="Hostname shown in open URLs (e.g. localhost)")
    parser.add_argument("--export-snapshot", default="", help="Export self-contained standalone HTML snapshot and exit")
    parser.add_argument("--live-url", default="", help="Live Studio Sheet URL to link in exported snapshot")
    args = parser.parse_args(argv)

    watch_dir = pathlib.Path(args.dir).resolve()
    if args.export_snapshot:
        snap_file = export_snapshot_html(
            watch_dir=watch_dir,
            out_path=pathlib.Path(args.export_snapshot),
            live_url=args.live_url,
        )
        print(json.dumps({"exported_snapshot": str(snap_file), "bytes": snap_file.stat().st_size}))
        return 0

    srv = StudioSheetServer(
        watch_dir=watch_dir,
        host=args.host,
        port=args.port,
        default_count=args.count,
        conversation_id=args.conversation_id,
        standalone=args.standalone,
        enable_cell_ports=args.cell_ports,
        cell_port_base=args.cell_port_base,
        public_host=args.public_host,
        enable_live_runner=args.live_runner,
    )
    bound_port = srv.start()
    print(
        json.dumps(
            {
                "status": "listening",
                "url": srv.public_base_url,
                "port": bound_port,
                "watch_dir": str(watch_dir),
                "cell_ports": srv.cell_ports,
            }
        ),
        flush=True,
    )
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        srv.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
