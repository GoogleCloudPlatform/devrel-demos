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
import html
import http.server
import json
import mimetypes
import os
import pathlib
import queue
import re
import socket
import threading
import time
import urllib.parse
from typing import Any, Iterator

try:
    import fcntl as _fcntl
except ImportError:  # Windows fallback
    _fcntl = None  # type: ignore[assignment]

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
            "message": f"Idle · {clean_label} ({cnt} {unit_word} ready)",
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


_MANIFEST_THREAD_LOCKS_GUARD = threading.Lock()
_MANIFEST_THREAD_LOCKS: dict[str, threading.RLock] = {}


def _get_manifest_thread_lock(watch_dir: pathlib.Path) -> threading.RLock:
    key = str(pathlib.Path(watch_dir).resolve())
    with _MANIFEST_THREAD_LOCKS_GUARD:
        lock = _MANIFEST_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _MANIFEST_THREAD_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def manifest_file_lock(watch_dir: pathlib.Path) -> Iterator[None]:
    """Serialize read-modify-write mutations to grid_manifest.json across threads and processes."""
    resolved = pathlib.Path(watch_dir).resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    tlock = _get_manifest_thread_lock(resolved)
    with tlock:
        if _fcntl is None:
            yield
            return
        lock_path = resolved / ".grid_manifest.lock"
        fh = open(lock_path, "a+", encoding="utf-8")
        try:
            _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX)
            yield
        finally:
            try:
                _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
            except OSError:
                pass
            fh.close()


def _atomic_write_json(path: pathlib.Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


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


def _locate_cell_source(watch_dir: pathlib.Path, key: str) -> tuple[str, pathlib.Path | None]:
    """Return `(kind, path)` for a cell key (`1A`, `2B`, etc.)."""
    folder = watch_dir / key
    if folder.is_dir():
        if (folder / "index.html").is_file():
            return "folder", folder / "index.html"
        if (folder / "logo.svg").is_file():
            return "svg", folder / "logo.svg"
        svg_files = sorted(p for p in folder.glob("*.svg") if not p.name.startswith("."))
        if svg_files:
            return "svg", svg_files[0]
        html_files = sorted(p for p in folder.glob("*.html") if not p.name.startswith("."))
        if html_files:
            return "folder", html_files[0]

    html_file = watch_dir / f"{key}.html"
    if html_file.is_file():
        return "html", html_file

    svg_file = watch_dir / f"{key}.svg"
    if svg_file.is_file():
        return "svg", svg_file

    return "missing", None


def _count_existing_ready_cells(watch_dir: pathlib.Path) -> int:
    """Return true on-disk ready cell count across all generations."""
    if not watch_dir.is_dir():
        return 0
    ready = 0
    seen: set[str] = set()
    for entry in watch_dir.iterdir():
        if entry.name.startswith("."):
            continue
        stem = entry.name if entry.is_dir() else entry.stem
        key = stem.upper()
        if not CELL_KEY_RE.match(key) or key in seen:
            continue
        kind, src = _locate_cell_source(watch_dir, key)
        if kind != "missing" and src is not None and src.is_file():
            seen.add(key)
            ready += 1
    return ready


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
) -> dict[str, Any]:
    """Inspect watch_dir and return structured multi-generation Studio Sheet state."""
    watch_dir.mkdir(parents=True, exist_ok=True)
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
    artifact_type = str(manifest.get("artifact_type") or "html")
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

            kind, src_path = _locate_cell_source(watch_dir, key)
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
                    if not b_meta.get("name") and kind == "html":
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

            preview_url = f"/sites/{key}/"
            if mtime_ns:
                preview_url = f"/sites/{key}/?v={mtime_ns}"

            open_url = f"/sites/{key}/"
            cell_port = (cell_ports or {}).get(key)
            if cell_port and public_base_url:
                parsed_base = urllib.parse.urlsplit(public_base_url)
                host_only = parsed_base.hostname or "127.0.0.1"
                scheme = parsed_base.scheme or "http"
                open_url = f"{scheme}://{host_only}:{cell_port}/"
            elif public_base_url:
                open_url = public_base_url.rstrip("/") + f"/sites/{key}/"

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
                    "raw_svg_url": f"/sites/{key}/logo.svg" if kind == "svg" else None,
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
    existing_ready = _count_existing_ready_cells(watch_dir)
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
    kind, src_path = _locate_cell_source(watch_dir, key)
    if kind == "missing" or src_path is None:
        msg = f"Cell {html.escape(key)} is not generated yet"
        return 404, "text/plain; charset=utf-8", msg.encode("utf-8")

    manifest = _read_manifest(watch_dir)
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


def _make_cell_port_handler(watch_dir: pathlib.Path, cell_key: str):
    class CellPortHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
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
        self.watch_dir = pathlib.Path(watch_dir).resolve()
        self.watch_dir.mkdir(parents=True, exist_ok=True)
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
        self._worker_run: dict[str, Any] = default_worker_run_state(self._count_ready_slots())
        self._staged_target_baseline: dict[str, tuple[int, int]] = {}
        self._live_runner_lock = threading.Lock()
        self._live_queue_lock = threading.Lock()
        self._live_queue_cond = threading.Condition(self._live_queue_lock)
        self._live_now_queue: list[dict[str, Any]] = []
        self._live_fifo_queue: list[dict[str, Any]] = []
        self._live_runner_busy = False
        self._live_dispatcher_thread: threading.Thread | None = None

    @property
    def public_base_url(self) -> str:
        host_str = "127.0.0.1" if self.host == "127.0.0.1" else self.public_host
        return f"http://{host_str}:{self.port}"

    def _count_ready_slots(self) -> int:
        manifest = _read_manifest(self.watch_dir)
        cfg_count = max(1, min(16, int(manifest.get("count") or self.default_count or 16)))
        ready = _count_existing_ready_cells(self.watch_dir)
        return ready if ready > 0 else cfg_count

    def _check_worker_lease_locked(self, now_ms: int) -> bool:
        phase = str(self._worker_run.get("phase") or "idle")
        if phase not in ("planning", "working"):
            return False
        deadline = int(self._worker_run.get("lease_deadline_ms") or 0)
        expired = bool(deadline > 0 and now_ms >= deadline)
        rpid = self._worker_run.get("runner_pid")
        pid_grace = int(self._worker_run.get("_pid_grace_ms") or 0)
        if not expired and isinstance(rpid, int) and rpid > 0 and now_ms >= pid_grace:
            try:
                os.kill(rpid, 0)
            except ProcessLookupError:
                expired = True
            except OSError:
                pass
        if not expired:
            return False

        self._worker_seq += 1
        if self._worker_run.get("_awaiting_runner"):
            fresh = default_worker_run_state(
                self._count_ready_slots(),
                self._worker_run.get("backend_label") or DEFAULT_BACKEND_LABEL,
                kept_keys=list(self._worker_run.get("kept_keys") or []),
            )
            fresh["seq"] = self._worker_seq
            fresh["last_run"] = self._worker_run.get("last_run")
            fresh["server_now_ms"] = now_ms
            self._worker_run = fresh
            return True

        self._worker_run["seq"] = self._worker_seq
        self._worker_run["phase"] = "error"
        self._worker_run["lease_deadline_ms"] = 0
        updated_workers: list[dict[str, Any]] = []
        for w in self._worker_run.get("workers") or []:
            wc = dict(w)
            if str(wc.get("status") or "").upper() in ("QUEUED", "STREAMING", "WORKING", ""):
                wc["status"] = "ERROR"
                wc["step"] = "Interrupted"
                wc["ended_ms"] = now_ms
            updated_workers.append(wc)
        self._worker_run["workers"] = updated_workers
        orch = dict(self._worker_run.get("orchestrator") or {})
        orch["status"] = "ERROR"
        orch["ended_ms"] = now_ms
        orch["message"] = "Runner interrupted · worker lease expired"
        self._worker_run["orchestrator"] = orch
        self._worker_run["server_now_ms"] = now_ms
        self._worker_run["last_run"] = {
            "run_id": self._worker_run.get("run_id") or "",
            "phase": "error",
            "targets": list(self._worker_run.get("targets") or []),
            "kept_keys": list(self._worker_run.get("kept_keys") or []),
            "orchestrator": dict(orch),
            "workers": [dict(x) for x in updated_workers],
        }
        return True

    def _snapshot_worker_locked(self, now_ms: int) -> dict[str, Any]:
        if self._worker_run.get("phase") == "idle":
            cnt = self._count_ready_slots()
            lbl = _sanitize_copy(self._worker_run.get("backend_label") or DEFAULT_BACKEND_LABEL)
            unit_word = "variation" if cnt == 1 else "variations"
            self._worker_run["ready_count"] = cnt
            orch = dict(self._worker_run.get("orchestrator") or {})
            orch["label"] = lbl
            orch["status"] = "IDLE"
            orch["message"] = f"Idle · {lbl} ({cnt} {unit_word} ready)"
            self._worker_run["orchestrator"] = orch
        snap = {k: v for k, v in self._worker_run.items() if not k.startswith("_")}
        snap["orchestrator"] = dict(self._worker_run.get("orchestrator") or {})
        snap["workers"] = [dict(w) for w in (self._worker_run.get("workers") or [])]
        snap["targets"] = list(self._worker_run.get("targets") or [])
        snap["kept_keys"] = list(self._worker_run.get("kept_keys") or [])
        snap["server_now_ms"] = now_ms
        return snap

    def current_worker_status(self) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        expired = False
        with self._worker_lock:
            expired = self._check_worker_lease_locked(now_ms)
            snap = self._snapshot_worker_locked(now_ms)
        if expired:
            self._broadcast_workers(snap)
        return snap

    def apply_worker_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        raw_phase = str(payload.get("phase") or "idle").strip().lower()
        phase = raw_phase if raw_phase in VALID_WORKER_PHASES else "idle"

        with self._worker_lock:
            self._worker_seq += 1
            prev = self._worker_run
            orch_in = payload.get("orchestrator") if isinstance(payload.get("orchestrator"), dict) else {}
            backend_label = _sanitize_copy(
                payload.get("backend_label")
                or orch_in.get("label")
                or prev.get("backend_label")
                or DEFAULT_BACKEND_LABEL
            )
            ready_cnt = self._count_ready_slots()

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
                self._worker_run = fresh
                snap = self._snapshot_worker_locked(now_ms)
            else:
                run_id = _sanitize_copy(payload.get("run_id") or prev.get("run_id") or f"run-{now_ms}")
                same_run = bool(run_id and run_id == prev.get("run_id"))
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
                self._worker_run = next_state
                snap = self._snapshot_worker_locked(now_ms)

        self._broadcast_workers(snap)
        return snap

    def mark_worker_cell_done(self, cell_key: str, step: str = "Ready") -> dict[str, Any]:
        """Mark a single staged worker DONE and transition to phase=done once all targets finish."""
        ck = str(cell_key or "").strip().upper()
        now_ms = int(time.time() * 1000)
        with self._worker_lock:
            workers = [dict(w) for w in (self._worker_run.get("workers") or [])]
            if not workers:
                return self._snapshot_worker_locked(now_ms)
            updated = False
            for w in workers:
                if w.get("key") == ck:
                    w["status"] = "DONE"
                    w["step"] = _sanitize_copy(step or "Ready")
                    w["ended_ms"] = now_ms
                    updated = True
            if not updated:
                return self._snapshot_worker_locked(now_ms)
            all_done = all(str(w.get("status") or "").upper() in ("DONE", "ERROR") for w in workers)
            phase = "done" if all_done else str(self._worker_run.get("phase") or "working")
            orch = dict(self._worker_run.get("orchestrator") or {})
            if all_done:
                started_ms = int(orch.get("started_ms") or now_ms)
                dur_s = max(0.1, (now_ms - started_ms) / 1000.0)
                orch["status"] = "DONE"
                orch["ended_ms"] = now_ms
                orch["message"] = f"Done · Updated {len(workers)} card{'s' if len(workers) != 1 else ''} in {dur_s:.1f}s"
            payload = {
                "run_id": self._worker_run.get("run_id") or f"run-{now_ms}",
                "phase": phase,
                "mode": self._worker_run.get("mode") or "",
                "backend_label": self._worker_run.get("backend_label") or DEFAULT_BACKEND_LABEL,
                "targets": list(self._worker_run.get("targets") or []),
                "kept_keys": list(self._worker_run.get("kept_keys") or []),
                "orchestrator": orch,
                "workers": workers,
                "awaiting_runner": not all_done and bool(self._worker_run.get("_awaiting_runner")),
            }
        return self.apply_worker_event(payload)

    def current_state(self) -> dict[str, Any]:
        st = scan_workspace_state(
            self.watch_dir,
            default_count=self.default_count,
            public_base_url=self.public_base_url,
            cell_ports=self.cell_ports,
        )
        st["worker_run"] = self.current_worker_status()
        return st

    def _compute_disk_fingerprint(self) -> str:
        parts: list[str] = []
        try:
            for entry in sorted(self.watch_dir.iterdir(), key=lambda p: p.name):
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
        payload = json.dumps(self.current_state(), ensure_ascii=False)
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

    def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            fp = self._compute_disk_fingerprint()
            changed = False
            with self._fingerprint_lock:
                if fp != self._last_fingerprint:
                    self._last_fingerprint = fp
                    changed = True
            if changed:
                if (
                    _count_existing_ready_cells(self.watch_dir) == 0
                    and _read_manifest(self.watch_dir) == {}
                ):
                    reset_snap: dict[str, Any] | None = None
                    with self._live_queue_lock:
                        live_busy = self._live_runner_busy
                    with self._worker_lock:
                        cur_phase = str(self._worker_run.get("phase") or "idle")
                        if cur_phase != "idle" and (not live_busy or cur_phase in ("done", "error", "waiting")):
                            self._worker_seq += 1
                            fresh = default_worker_run_state(
                                self._count_ready_slots(),
                                self._worker_run.get("backend_label") or DEFAULT_BACKEND_LABEL,
                            )
                            fresh["seq"] = self._worker_seq
                            fresh["last_run"] = None
                            self._worker_run = fresh
                            reset_snap = self._snapshot_worker_locked(int(time.time() * 1000))
                    if reset_snap is not None:
                        self._broadcast_workers(reset_snap)
                else:
                    completed_keys: list[str] = []
                    with self._worker_lock:
                        awaiting = bool(self._worker_run.get("_awaiting_runner"))
                        cur_phase = str(self._worker_run.get("phase") or "idle")
                        if awaiting and cur_phase in ("working", "waiting", "planning"):
                            for w in self._worker_run.get("workers") or []:
                                wk = str(w.get("key") or "").upper()
                                st_label = str(w.get("status") or "").upper()
                                if not wk or st_label in ("DONE", "ERROR"):
                                    continue
                                base = self._staged_target_baseline.get(wk)
                                kind, src_p = _locate_cell_source(self.watch_dir, wk)
                                if kind != "missing" and src_p is not None and src_p.is_file():
                                    try:
                                        fstat = src_p.stat()
                                        sig = (int(fstat.st_mtime_ns), int(fstat.st_size))
                                        if fstat.st_size > 0 and (base is None or sig != base):
                                            completed_keys.append(wk)
                                    except OSError:
                                        pass
                    for ck in completed_keys:
                        self.mark_worker_cell_done(ck, step="Ready")
                self._broadcast_state()
            now_ms = int(time.time() * 1000)
            expired_snap: dict[str, Any] | None = None
            with self._worker_lock:
                if self._check_worker_lease_locked(now_ms):
                    expired_snap = self._snapshot_worker_locked(now_ms)
            if expired_snap is not None:
                self._broadcast_workers(expired_snap)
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
    ) -> dict[str, Any] | None:
        """Stage targeted worker spinners and kept badges immediately."""
        clean_keep = [k for k in (kept_keys or []) if CELL_KEY_RE.match(str(k).upper())]
        keep_set = set(clean_keep)
        clean_targets = [t for t in (targets or []) if t not in keep_set]
        if not clean_targets:
            return None
        baseline: dict[str, tuple[int, int]] = {}
        for tk in clean_targets:
            kind, src_p = _locate_cell_source(self.watch_dir, tk)
            if kind != "missing" and src_p is not None and src_p.is_file():
                try:
                    fst = src_p.stat()
                    baseline[tk] = (int(fst.st_mtime_ns), int(fst.st_size))
                except OSError:
                    pass
        with self._worker_lock:
            self._staged_target_baseline = baseline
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
                "run_id": f"reply-{now_ms}",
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
            }
        )

    def _set_queued_count(self, count: int) -> None:
        now_ms = int(time.time() * 1000)
        with self._worker_lock:
            self._worker_seq += 1
            self._worker_run["seq"] = self._worker_seq
            self._worker_run["queued_count"] = max(0, int(count))
            snap = self._snapshot_worker_locked(now_ms)
        self._broadcast_workers(snap)

    def _ensure_live_dispatcher_locked(self) -> None:
        if self._live_dispatcher_thread is not None and self._live_dispatcher_thread.is_alive():
            return
        self._live_dispatcher_thread = threading.Thread(target=self._live_dispatcher_loop, daemon=True)
        self._live_dispatcher_thread.start()

    def _execute_live_job_locked(self, job: dict[str, Any], rem_queued: int) -> None:
        run_id = job["run_id"]
        init_ev = dict(job["initial_event"])
        init_ev["queued_count"] = rem_queued
        try:
            self.apply_worker_event(init_ev)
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
                    out_dir=self.watch_dir,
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
                    out_dir=self.watch_dir,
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
                    out_dir=self.watch_dir,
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
                }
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
            self._set_queued_count(q_cnt)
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
    ) -> None:
        """Enqueue serialized live grid generation, branch, or full regeneration."""
        clean_topic = str(topic or "").strip()
        if not clean_topic:
            return
        if targets is not None and len(targets) == 0:
            return
        clean_targets = list(targets if targets is not None else [f"{target_gen}{ALL_LETTERS[i]}" for i in range(self.default_count)])
        clean_keep = [k for k in (keep_keys or []) if parse_cell_key(k)]
        now_ms = int(time.time() * 1000)
        run_id = f"live-gen-{now_ms}"
        mode = "queue" if dispatch_mode == "queue" else "now"
        step_lbl = "Regenerating..." if kind in ("regenerate_all", "branch_all") else "Queued"
        job = {
            "kind": kind,
            "run_id": run_id,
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
    ) -> None:
        """Enqueue serialized live regeneration around kept cards."""
        clean_keep = [k for k in keep_keys if CELL_KEY_RE.match(k)]
        keep_set = set(clean_keep)
        clean_targets = [t for t in targets if t not in keep_set]
        if not clean_targets or not instruction.strip():
            return
        now_ms = int(time.time() * 1000)
        run_id = f"live-keep-{now_ms}"
        keep_str = ", ".join(f"@{k}" for k in clean_keep[:4])
        mode = "queue" if dispatch_mode == "queue" else "now"
        gen_tag = f"Gen {target_gen} · " if target_gen else ""
        job = {
            "kind": "keep_and_regenerate",
            "run_id": run_id,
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
    ) -> None:
        """Enqueue serialized live batch revision thread for targeted cells."""
        if not targets or not instruction.strip():
            return
        now_ms = int(time.time() * 1000)
        run_id = f"live-{now_ms}"
        tag_str = ", ".join(f"@{k}" for k in targets[:4])
        if len(targets) > 4:
            tag_str += f" +{len(targets) - 4}"
        mode = "queue" if dispatch_mode == "queue" else "now"
        job = {
            "kind": "revise",
            "run_id": run_id,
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
        dot_path = self.watch_dir / ".grid_server.json"
        tmp_path = self.watch_dir / f".grid_server.{os.getpid()}.tmp"
        data = {
            "port": self.port,
            "pid": os.getpid(),
            "updated_ms": int(time.time() * 1000),
        }
        try:
            tmp_path.write_text(json.dumps(data), encoding="utf-8")
            tmp_path.replace(dot_path)
        except OSError:
            pass

    def _remove_server_dotfile(self) -> None:
        dot_path = self.watch_dir / ".grid_server.json"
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
            handler_cls = _make_cell_port_handler(self.watch_dir, key)
            csrv = _QuietThreadingHTTPServer((self.host, bound), handler_cls)
            self.cell_ports[key] = int(csrv.server_address[1])
            self._cell_servers.append(csrv)
            t = threading.Thread(target=csrv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            t.start()

    def start(self) -> int:
        chosen_port = choose_available_port(self.requested_port, host=self.host, max_scan=96)
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send_bytes(self, status: int, content_type: str, data: bytes, head_only: bool = False) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                if not head_only:
                    self.wfile.write(data)

            def _send_json(self, status: int, obj: dict[str, Any], head_only: bool = False) -> None:
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status, "application/json; charset=utf-8", raw, head_only=head_only)

            def do_HEAD(self) -> None:
                self._handle_get(head_only=True)

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()

            def do_GET(self) -> None:
                self._handle_get(head_only=False)

            def _handle_get(self, head_only: bool = False) -> None:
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
                    self.send_header("Access-Control-Allow-Origin", "*")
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
                    rest = route[len("/sites/") :]
                    if "/" not in rest:
                        key = rest.upper()
                        if CELL_KEY_RE.match(key):
                            self.send_response(302)
                            self.send_header("Location", f"/sites/{key}/")
                            self.end_headers()
                            return
                        self._send_bytes(404, "text/plain; charset=utf-8", b"Not found")
                        return
                    key_raw, sub = rest.split("/", 1)
                    key = key_raw.upper()
                    if not CELL_KEY_RE.match(key):
                        self._send_bytes(404, "text/plain; charset=utf-8", b"Invalid cell key")
                        return
                    status, ctype, body = render_cell_response(outer.watch_dir, key, sub)
                    self._send_bytes(status, ctype, body, head_only=head_only)
                    return

                self._send_bytes(404, "text/plain; charset=utf-8", b"Route not found", head_only=head_only)

            def do_POST(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path not in ("/api/reply", "/api/worker_event"):
                    self._send_json(404, {"ok": False, "error": "Unknown endpoint"})
                    return
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
                try:
                    payload = json.loads(raw)
                    if not isinstance(payload, dict):
                        payload = {}
                except Exception:
                    self._send_json(400, {"ok": False, "error": "Invalid JSON body"})
                    return

                if parsed.path == "/api/worker_event":
                    snap = outer.apply_worker_event(payload)
                    self._send_json(200, {"ok": True, "status": snap})
                    return

                pre_state = outer.current_state()
                plan = resolve_reply_plan(payload, pre_state, default_count=outer.default_count)
                plan_mode = plan["mode"]
                if plan_mode == "blocked":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "dispatched": False,
                            "mode": "blocked",
                            "plan": plan,
                            "targets": [],
                            "kept_keys": [],
                            "slots": [],
                            "generation": None,
                        },
                    )
                    return

                dispatch_payload = dict(payload)
                if dispatch_payload.get("gen") is None or str(dispatch_payload.get("gen")).strip() == "":
                    dispatch_payload["gen"] = int(pre_state.get("max_gen") or 1)
                if plan_mode in ("keep_and_regenerate", "branch_all") and plan.get("parent_gen") is not None:
                    dispatch_payload.setdefault("parent_gen", plan.get("parent_gen"))

                result = dispatch_reply(
                    watch_dir=outer.watch_dir,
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

                    if plan_mode in ("keep_and_regenerate", "branch_all", "regenerate_all") and plan_slots and target_gen is not None:
                        manifest_path = outer.watch_dir / "grid_manifest.json"
                        with manifest_file_lock(outer.watch_dir):
                            manifest = _read_manifest(outer.watch_dir)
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

                    result["plan"] = plan
                    result["targets"] = targets
                    result["kept_keys"] = kept_keys
                    result["slots"] = plan_slots
                    result["generation"] = target_gen

                    if outer.enable_live_runner:
                        run_grid_mod = _import_run_grid()
                        has_runner = (outer._backend is not None) or run_grid_mod.has_live_runner_configured()
                        chosen_model = str(result.get("model") or payload.get("model") or DEFAULT_DOCK_MODEL)
                        dispatch_mode = str(result.get("dispatch_mode") or "now")
                        saved_atts = result.get("attachments") or []

                        if not has_runner:
                            wait_snap = outer.stage_reply_workers(
                                targets=targets,
                                kept_keys=kept_keys,
                                mode=plan_mode,
                                phase="waiting",
                                message="Queued for Antigravity · export GEMINI_API_KEY for direct browser runs",
                            )
                            result["dispatched"] = False
                            result["mode"] = "queued"
                            result["worker_run"] = wait_snap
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
                            )
                            result["dispatched"] = True
                            result["mode"] = "live_runner"
                            result["worker_run"] = outer.current_worker_status()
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
                            )
                            result["dispatched"] = True
                            result["mode"] = "live_runner"
                            result["worker_run"] = outer.current_worker_status()
                        elif targets and msg_txt:
                            outer.launch_live_revision_thread(
                                targets=targets,
                                instruction=msg_txt,
                                model=chosen_model,
                                attachments=saved_atts,
                                dispatch_mode=dispatch_mode,
                            )
                            result["dispatched"] = True
                            result["mode"] = "live_runner"
                            result["worker_run"] = outer.current_worker_status()
                    elif targets and msg_txt:
                        snap = outer.stage_reply_workers(
                            targets=targets,
                            kept_keys=kept_keys,
                            mode=plan_mode,
                            phase="waiting",
                            message=(
                                f"Gen {target_gen} · Queued keeping {', '.join('@' + k for k in kept_keys[:3])}"
                                if kept_keys
                                else f"Queued for Antigravity · {len(targets)} card{'s' if len(targets) != 1 else ''}"
                            ),
                        )
                        if snap is not None:
                            result["worker_run"] = snap
                status_code = 200 if result.get("ok") else 400
                outer._broadcast_state()
                self._send_json(status_code, result)

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        self._httpd = _QuietThreadingHTTPServer((self.host, chosen_port), Handler)
        self.port = int(self._httpd.server_address[1])
        self._write_server_dotfile()
        self._start_cell_port_servers()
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
    state = scan_workspace_state(pathlib.Path(watch_dir).resolve(), public_base_url=live_url)
    gen_obj = state["generations"][-1]
    cards_html: list[str] = []

    for cell in gen_obj["cells"]:
        key = cell["key"]
        kind, src_path = _locate_cell_source(pathlib.Path(watch_dir), key)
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
