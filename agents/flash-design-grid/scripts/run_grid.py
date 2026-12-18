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
"""Overlapped 1 Gemini Planner + 8 parallel Flash design grid runner and reviser."""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import http.client
import json
import pathlib
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

try:
    from . import grid_server
except ImportError:
    _SCRIPTS_DIR = str(pathlib.Path(__file__).resolve().parent)
    if _SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, _SCRIPTS_DIR)
    import grid_server

DEFAULT_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models/"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_FALLBACK_CHAIN: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
)

EFFORT_TO_THINKING_LEVEL: dict[str, str] = {
    "low": "LOW",
    "medium": "MEDIUM",
    "high": "HIGH",
}

WORKER_MAX_OUTPUT_TOKENS: dict[str, int] = {
    "low": 16384,
    "medium": 24576,
    "high": 32768,
}
PLANNER_MAX_OUTPUT_TOKENS: int = 4096

EFFORT_TIMEOUT_SECONDS: dict[str, float] = {
    "low": 90.0,
    "medium": 160.0,
    "high": 220.0,
}

FALLBACK_ARCHETYPES: list[tuple[str, str, str, str, str]] = [
    ("Obsidian Telemetry", "#090D16", "#38BDF8", "Inter", "frosted glass nav and 3-metric live latency card"),
    ("Kinetic Brutalist", "#081710", "#3FB950", "Space Grotesk", "diagonal split hero and throughput bar card"),
    ("Swiss Editorial", "#F7F6F2", "#DC2626", "Georgia", "architectural 1px grid rules and 4-column spec strip"),
    ("Orbital Studio", "#0C1021", "#F59E0B", "Plus Jakarta Sans", "centered orbital arc diagram and dual pill CTAs"),
    ("Minimalist Docs", "#0B0F14", "#58A6FF", "IBM Plex Sans", "left docs sidebar and syntax-highlighted SDK card"),
    ("Isometric Launch", "#111428", "#8B5CF6", "Sora", "asymmetric hero copy and isometric 3D prism card"),
    ("Luxury Atelier", "#14110E", "#D4AF37", "Playfair Display", "framed serif editorial masthead and 3-pillar showcase"),
    ("Phosphor Terminal", "#050708", "#22C55E", "JetBrains Mono", "CLI command header and live cluster matrix card"),
    ("Blueprint CAD", "#0B192C", "#06B6D4", "DM Mono", "24px technical gridlines and coordinate telemetry table"),
    ("Warm Magazine", "#FFFDF7", "#EA580C", "Fraunces", "warm paper editorial story hero and stat bento"),
    ("Broadsheet Ink", "#FFFFFF", "#111827", "Merriweather", "high-contrast masthead rules and live benchmark ticker"),
    ("Cobalt Split", "#081226", "#3B82F6", "Outfit", "60-40 desktop split hero and live query diff card"),
    ("Terracotta Craft", "#FDF8F5", "#C2410C", "Cabinet Grotesk", "tactile craft badge and 3-tile feature bento"),
    ("Aurora Violet", "#0D0718", "#A855F7", "Manrope", "glowing plum border card and multi-region topology"),
    ("Titanium Hardware", "#18181B", "#10B981", "Geist", "brushed zinc bezel card and hardware p99 gauge"),
    ("Coastal Clean", "#F0F9FF", "#0D9488", "Plus Jakarta Sans", "airy sky gradient hero and dual device frame card"),
]


def _normalize_effort(value: str, label: str = "effort") -> str:
    norm = (value or "").strip().lower()
    if norm not in EFFORT_TO_THINKING_LEVEL:
        valid = ", ".join(EFFORT_TO_THINKING_LEVEL.keys())
        raise ValueError(f"Invalid {label} {value!r}: choose from {valid}")
    return norm


def resolve_effort_config(
    effort: str = "low",
    planner_effort: str = "",
    builder_effort: str = "",
) -> dict[str, Any]:
    """Resolve global `--effort` and optional per-stage `--planner-effort` / `--builder-effort`."""
    base = _normalize_effort(effort or "low", "effort")
    p_eff = _normalize_effort(planner_effort, "planner_effort") if planner_effort else base
    b_eff = _normalize_effort(builder_effort, "builder_effort") if builder_effort else base
    return {
        "effort": base,
        "planner_effort": p_eff,
        "builder_effort": b_eff,
        "planner_thinking_level": EFFORT_TO_THINKING_LEVEL[p_eff],
        "builder_thinking_level": EFFORT_TO_THINKING_LEVEL[b_eff],
    }


def build_gemini_generation_config(
    effort: str = "low",
    stage: str = "worker",
    max_output_tokens: int | None = None,
) -> dict[str, Any]:
    """Build Gemini Developer API generationConfig with LOW/MEDIUM/HIGH thinkingLevel and token budget."""
    norm = _normalize_effort(effort or "low", "effort")
    level = EFFORT_TO_THINKING_LEVEL[norm]
    if max_output_tokens is not None:
        tokens = int(max_output_tokens)
    elif (stage or "").strip().lower() == "planner":
        tokens = PLANNER_MAX_OUTPUT_TOKENS
    else:
        tokens = WORKER_MAX_OUTPUT_TOKENS[norm]
    return {
        "thinkingConfig": {"thinkingLevel": level},
        "maxOutputTokens": tokens,
    }


def compute_worker_batches(count: int, max_workers: int = 8) -> list[int]:
    """Compute pipeline-balanced front-loaded batch sizes keeping total agents <= 1 + max_workers (<10)."""
    clamped = max(1, min(16, int(count)))
    cap = max(1, min(8, int(max_workers)))
    if clamped == 16 and cap == 8:
        return [3, 3, 2, 2, 2, 2, 1, 1]
    if clamped >= 14 and cap == 8:
        workers = 8
        base = clamped // workers
        extra = clamped % workers
        arr = [base + 1] * extra + [base] * (workers - extra)
        if arr[-1] >= 2:
            arr[0] += 1
            arr[-1] -= 1
        return sorted(arr, reverse=True)
    workers = min(cap, clamped)
    base = clamped // workers
    extra = clamped % workers
    return [base + 1] * extra + [base] * (workers - extra)


def parse_pipe_line(
    raw_line: str,
    expected_ids: list[str],
    current_idx: int,
) -> dict[str, str] | None:
    """Parse a compact `ID|Style|#Bg|#Accent|Font|Widget` line streamed by Gemini Planner."""
    s = (raw_line or "").strip().strip("`- ")
    if not s or s.startswith("```") or "|" not in s:
        return None
    parts = [p.strip().strip("`*") for p in s.split("|")]
    if len(parts) < 4:
        return None
    cand_id = parts[0].upper()
    if cand_id in ("ID", "CELL"):
        return None

    safe_idx = min(max(0, current_idx), len(expected_ids) - 1)
    cid = cand_id if cand_id in expected_ids else expected_ids[safe_idx]
    fb_name, fb_bg, fb_acc, fb_font, fb_widget = FALLBACK_ARCHETYPES[safe_idx % len(FALLBACK_ARCHETYPES)]

    name = parts[1] if len(parts) > 1 and parts[1] else fb_name
    bg = parts[2] if len(parts) > 2 and parts[2] else fb_bg
    accent = parts[3] if len(parts) > 3 and parts[3] else fb_acc
    font = parts[4] if len(parts) > 4 and parts[4] else fb_font
    widget = parts[5] if len(parts) > 5 and parts[5] else fb_widget

    return {
        "id": cid,
        "name": name,
        "bg": bg,
        "accent": accent,
        "font": font,
        "widget": widget,
        "spec": f"bg {bg}, accent {accent}, font {font}, {widget}",
    }


def extract_delimited_blocks(
    response_text: str,
    expected_ids: list[str],
    artifact_type: str = "html",
    allow_unprefixed: bool = True,
) -> dict[str, str]:
    """Extract completed HTML or SVG documents prefixed by `===ID===` from streaming text."""
    found: dict[str, str] = {}
    if not response_text:
        return found

    end_tag = "</svg>" if artifact_type == "svg" else "</html>"
    kind = "svg" if artifact_type == "svg" else "html"
    has_any_delimiter = bool(re.search(r"===\s*[1-9]\d?[A-P]\s*===", response_text, flags=re.IGNORECASE))

    for cid in expected_ids:
        pattern = (
            rf"===\s*{re.escape(cid)}\s*===\s*"
            rf"((?:(?!===\s*[1-9]\d?[A-P]\s*===).)*?{re.escape(end_tag)})"
        )
        m = re.search(pattern, response_text, flags=re.IGNORECASE | re.DOTALL)
        if not m and allow_unprefixed and len(expected_ids) == 1 and not has_any_delimiter:
            start_tok = "<svg" if artifact_type == "svg" else "<!doctype html>"
            alt_pat = rf"({start_tok}.*?{re.escape(end_tag)})"
            m = re.search(alt_pat, response_text, flags=re.IGNORECASE | re.DOTALL)
            if not m and artifact_type != "svg":
                m = re.search(r"(<html.*?</html>)", response_text, flags=re.IGNORECASE | re.DOTALL)
        if m:
            raw_doc = m.group(1).strip()
            repaired, _ = grid_server.recover_markup(raw_doc, kind=kind, title=cid)
            found[cid] = repaired
    return found


def build_lineage_entry(source_cell: str, target_cell: str, instruction: str) -> dict[str, str]:
    """Build a structured parent-child generation lineage edge (`1B -> 2B`)."""
    src = source_cell.strip().upper()
    dst = target_cell.strip().upper()
    clean_instr = (instruction or "").strip()
    return {
        "from": src,
        "to": dst,
        "parent": src,
        "target": dst,
        "lineage": f"from {src}",
        "instruction": clean_instr,
    }


def _atomic_write_json(target: pathlib.Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)


def _atomic_write_text(target: pathlib.Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{threading.get_ident()}.tmp"
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(target)


class _WorkerTelemetryEmitter:
    """Streams live Planner + parallel Flash Worker telemetry to StudioSheetServer."""

    def __init__(
        self,
        out_dir: pathlib.Path,
        run_id: str,
        backend_label: str,
        targets: list[str],
        kept_keys: list[str] | None = None,
        mode: str = "",
        cell_names: dict[str, str] | None = None,
        lease_ttl_ms: int = 30000,
    ) -> None:
        self.out_dir = pathlib.Path(out_dir).resolve()
        self.run_id = run_id
        self.backend_label = backend_label
        self.kept_keys = list(kept_keys or [])
        kept_set = set(self.kept_keys)
        self.targets = [t for t in targets if t not in kept_set]
        self.mode = mode
        self.lease_ttl_ms = lease_ttl_ms
        self._lock = threading.Lock()
        self._started_ms = int(time.time() * 1000)
        self._phase = "idle"
        self._message = ""
        self._last_emit_s = 0.0
        self._stop = threading.Event()
        names = cell_names or {}
        init_step = "Regenerating..." if mode in ("keep_and_regenerate", "regenerate_all") else "Queued"
        self._workers: dict[str, dict[str, Any]] = {
            k: {
                "key": k,
                "name": str(names.get(k) or ""),
                "status": "QUEUED",
                "step": init_step,
                "started_ms": self._started_ms,
                "ended_ms": 0,
            }
            for k in self.targets
        }
        self._hb_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._hb_thread.start()

    def _managed_project_id(self) -> str:
        if (
            self.out_dir.parent.name == "projects"
            and grid_server.is_valid_project_id(self.out_dir.name)
            and (self.out_dir.parent.parent / "projects.json").is_file()
        ):
            return self.out_dir.name
        return ""

    def _discover_endpoint(self) -> str:
        candidates = [self.out_dir / ".grid_server.json"]
        if self._managed_project_id():
            candidates.append(self.out_dir.parent.parent / ".grid_server.json")
        dot = next((p for p in candidates if p.is_file()), None)
        if dot is None:
            return ""
        try:
            meta = json.loads(dot.read_text(encoding="utf-8"))
            port = int(meta.get("port") or 0)
            return f"http://127.0.0.1:{port}/api/worker_event" if port > 0 else ""
        except Exception:
            return ""

    def _post_locked_payload(self, payload: dict[str, Any]) -> None:
        url = self._discover_endpoint()
        if not url:
            return
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                resp.read()
        except Exception:
            pass

    def _build_payload_locked(self, now_ms: int) -> dict[str, Any]:
        status_map = {
            "planning": "WORKING",
            "working": "WORKING",
            "done": "DONE",
            "error": "ERROR",
        }
        payload_out: dict[str, Any] = {
            "run_id": self.run_id,
            "phase": self._phase,
            "mode": self.mode,
            "backend_label": self.backend_label,
            "runner_pid": 0,
            "lease_ttl_ms": self.lease_ttl_ms,
            "targets": list(self.targets),
            "kept_keys": list(self.kept_keys),
            "orchestrator": {
                "label": self.backend_label,
                "status": status_map.get(self._phase, "IDLE"),
                "message": self._message,
                "started_ms": self._started_ms,
                "ended_ms": now_ms if self._phase in ("done", "error") else 0,
            },
            "workers": [dict(self._workers[k]) for k in self.targets if k in self._workers],
        }
        managed_pid = self._managed_project_id()
        if managed_pid:
            payload_out["project_id"] = managed_pid
        return payload_out

    def set_phase(self, phase: str, message: str = "") -> None:
        now_ms = int(time.time() * 1000)
        with self._lock:
            self._phase = phase
            if message:
                self._message = message
            payload = self._build_payload_locked(now_ms)
            self._last_emit_s = time.perf_counter()
        self._post_locked_payload(payload)

    def update_worker(
        self,
        key: str,
        status: str,
        step: str = "",
        force: bool = False,
        message: str = "",
    ) -> None:
        if key in self.kept_keys:
            return
        now_ms = int(time.time() * 1000)
        now_perf = time.perf_counter()
        payload: dict[str, Any] | None = None
        with self._lock:
            w = self._workers.setdefault(
                key,
                {
                    "key": key,
                    "name": "",
                    "status": "QUEUED",
                    "step": "",
                    "started_ms": now_ms,
                    "ended_ms": 0,
                },
            )
            prev_status = w.get("status")
            w["status"] = status.upper()
            if step:
                w["step"] = step
            if status.upper() in ("STREAMING", "WORKING") and prev_status == "QUEUED":
                w["started_ms"] = now_ms
            if status.upper() in ("DONE", "ERROR"):
                w["ended_ms"] = now_ms
            if message:
                self._message = message
            is_transition = (prev_status != w["status"]) or force
            if is_transition or (now_perf - self._last_emit_s) >= 0.10:
                self._last_emit_s = now_perf
                payload = self._build_payload_locked(now_ms)
        if payload is not None:
            self._post_locked_payload(payload)

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(2.0):
            payload: dict[str, Any] | None = None
            with self._lock:
                if self._phase in ("planning", "working"):
                    payload = self._build_payload_locked(int(time.time() * 1000))
            if payload is not None:
                self._post_locked_payload(payload)

    def close(self) -> None:
        self._stop.set()


def _build_planner_prompt(
    topic: str,
    expected_ids: list[str],
    artifact_type: str,
) -> str:
    num_items = len(expected_ids)
    id_list = ", ".join(expected_ids)
    first_id = expected_ids[0]
    col_label = "Logo Mark & Palette" if artifact_type == "svg" else "Hero Layout & Widget"
    return (
        f"Output ONLY {num_items} compact pipe-delimited creative brief lines for exact IDs ({id_list}) for \"{topic}\".\n"
        "No tools, no markdown fences, no intro, <=12 words per line:\n"
        f"ID|Style Name|#BgHex|#AccentHex|Font|{col_label}\n"
        f"Begin immediately with {first_id}|"
    )


def _build_worker_delim_prompt(
    topic: str,
    batch: list[dict[str, str]],
    artifact_type: str,
    builder_effort: str = "low",
) -> str:
    specs_lines = [f"- {b['id']} ({b['name']}): {b['spec']}" for b in batch]
    if artifact_type == "svg":
        delim_example = "\n".join(
            f"==={b['id']}===\n<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 240 240\">...</svg>"
            for b in batch
        )
        return (
            "Do NOT call any tools and do NOT use markdown code fences.\n"
            f"Output {len(batch)} distinct, crisp 30-50 line standalone `<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 240 240\">` "
            f"brand logo mark(s) with wordmark lockup and background card for \"{topic}\":\n"
            + "\n".join(specs_lines)
            + f"\nPrefix each SVG with its exact `===ID===` line:\n{delim_example}\nStart immediately with ==={batch[0]['id']}==="
        )

    delim_example = "\n".join(f"==={b['id']}===\n<!DOCTYPE html>\n...\n</html>" for b in batch)
    line_budget = "65-82" if builder_effort == "low" else ("85-120" if builder_effort == "medium" else "100-150")
    interactivity_hint = (
        "Include responsive nav, badge, bold headline, subcopy, 2 CTAs, and bespoke UI preview card matching each palette and font."
        if builder_effort == "low"
        else "Include responsive nav, headline, CTAs, and working inline `<script>` client-side interactivity matching each brief."
    )
    return (
        "Do NOT call any tools and do NOT use markdown code fences.\n"
        f"Output {len(batch)} distinct, complete, self-contained {line_budget} line HTML5 + compact `<style>` CSS "
        f"landing-page hero or interactive web app variation(s) for \"{topic}\":\n"
        + "\n".join(specs_lines)
        + f"\n{interactivity_hint}\n"
        f"Prefix each document with its exact `===ID===` line:\n{delim_example}\nStart immediately with ==={batch[0]['id']}==="
    )


def _build_revision_plan_prompt(
    topic: str,
    targets: list[dict[str, str]],
    instruction: str,
) -> str:
    cards_summary = "\n".join(f"- {t['src_key']} ({t['name']})" for t in targets)
    return (
        "Do NOT call any tools and do NOT use markdown code fences.\n"
        f"Project topic: \"{topic}\".\n"
        f"User multi-card feedback: \"{instruction}\".\n"
        f"Target cards:\n{cards_summary}\n"
        "Output one concise pipe-delimited revision directive per card in exact format:\n"
        "CELL_ID|Concrete visual or copy update for this specific card\n"
        f"Start immediately with {targets[0]['src_key']}|"
    )


def _build_revise_cell_prompt(
    cell_meta: dict[str, Any],
    instruction: str,
    artifact_type: str,
    effort: str,
    attachments: list[dict[str, Any]] | None = None,
) -> str:
    src_key = str(cell_meta["src_key"])
    dst_key = str(cell_meta["dst_key"])
    style_name = str(cell_meta.get("name") or f"Variation {src_key}")
    current_code = str(cell_meta.get("current_code") or "")
    norm_type = "svg" if artifact_type == "svg" else "html"
    doc_kind_desc = (
        'standalone `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 240">...</svg>` logo'
        if norm_type == "svg"
        else (
            "self-contained 70-95 line `<!DOCTYPE html>...</html>` landing-page hero"
            if effort == "low"
            else "self-contained `<!DOCTYPE html>...</html>` interactive web page or component"
        )
    )
    att_note = ""
    if attachments:
        names = [str(a.get("name") or "attachment") for a in attachments if isinstance(a, dict)]
        if names:
            att_note = f"\nAttached references: {', '.join(names)}\n"
    return (
        "Do NOT call any tools and do NOT use markdown code fences.\n"
        f"Revise cell {src_key} ({style_name}) according to this user direction: \"{instruction}\".\n"
        f"{att_note}"
        f"Current {src_key} markup:\n{current_code[:5200]}\n\n"
        f"Output ONLY the updated {doc_kind_desc} prefixed immediately by ==={dst_key}===\n"
        f"Start immediately with ==={dst_key}==="
    )


def _parse_revision_plan_lines(
    resp_txt: str,
    targets: list[dict[str, str]],
    instruction: str,
) -> dict[str, str]:
    valid_src = {t["src_key"] for t in targets}
    parsed: dict[str, str] = {}
    for raw_ln in (resp_txt or "").splitlines():
        ln = raw_ln.strip().strip("`*- ")
        if "|" not in ln:
            continue
        lhs, rhs = ln.split("|", 1)
        k = lhs.strip().lstrip("@").upper()
        directive = rhs.strip()
        if k in valid_src and directive:
            parsed[k] = f"{directive} (Context: {instruction})"
    for src_k in valid_src:
        parsed.setdefault(src_k, instruction)
    return parsed


def _complete_planner_briefs(
    briefs: list[dict[str, str]],
    emitted: set[str],
    brief_times: dict[str, float],
    expected_ids: list[str],
    t0: float,
    on_brief: Callable[[int, dict[str, str], float], None] | None,
    allow_fallback_fill: bool = True,
) -> dict[str, Any]:
    raw_parsed = len(briefs)
    num_items = len(expected_ids)
    if allow_fallback_fill and raw_parsed > 0:
        for idx, fid in enumerate(expected_ids):
            if fid not in emitted and len(briefs) < num_items:
                emitted.add(fid)
                tb = round(time.perf_counter() - t0, 3)
                brief_times[fid] = tb
                nm, bg, acc, fnt, wdg = FALLBACK_ARCHETYPES[idx % len(FALLBACK_ARCHETYPES)]
                b = {
                    "id": fid,
                    "name": nm,
                    "bg": bg,
                    "accent": acc,
                    "font": fnt,
                    "widget": wdg,
                    "spec": f"bg {bg}, accent {acc}, font {fnt}, {wdg}",
                }
                briefs.append(b)
                if on_brief is not None:
                    on_brief(len(briefs) - 1, b, tb)

    sorted_bt = sorted(brief_times.values())
    return {
        "raw_parsed_briefs": raw_parsed,
        "briefs": briefs,
        "brief_times_s": brief_times,
        "t_first_brief_s": sorted_bt[0] if sorted_bt else 0.0,
        "t_all_briefs_s": sorted_bt[-1] if sorted_bt else round(time.perf_counter() - t0, 3),
    }


class GridBackendAdapter:
    """Pluggable runner adapter interface for Gemini Developer API, Antigravity CLI, or custom CLI."""

    backend_label: str = "Custom Runner"

    def plan_briefs(
        self,
        topic: str,
        expected_ids: list[str],
        artifact_type: str,
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_brief: Callable[[int, dict[str, str], float], None] | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def generate_batch(
        self,
        topic: str,
        out_dir: pathlib.Path,
        batch: list[dict[str, str]],
        artifact_type: str,
        t0: float,
        cell_times_s: dict[str, float],
        on_cell_written: Callable[[str, float], None],
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def plan_revisions(
        self,
        topic: str,
        targets: list[dict[str, str]],
        instruction: str,
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
    ) -> dict[str, str]:
        return {t["src_key"]: instruction for t in targets}

    def revise_cell(
        self,
        cell_meta: dict[str, Any],
        instruction: str,
        artifact_type: str = "html",
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_progress: Callable[[str], None] | None = None,
        model_override: str = "",
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        raise NotImplementedError

    def close(self) -> int:
        return 0


class GeminiDeveloperAPIBackend(GridBackendAdapter):
    """Public Gemini Developer API backend using Python stdlib urllib.request and x-goog-api-key."""

    backend_label: str = "Gemini API"

    def __init__(
        self,
        api_key: str = "",
        planner_model: str = "",
        worker_model: str = "",
        api_base: str = "",
    ) -> None:
        self._api_key = (api_key or grid_server.get_api_key()).strip()
        if not self._api_key:
            raise RuntimeError("Missing GEMINI_API_KEY in environment")
        self._planner_model = (
            planner_model or grid_server.get_config_value("GEMINI_PLANNER_MODEL", DEFAULT_GEMINI_MODEL)
        ).strip() or DEFAULT_GEMINI_MODEL
        self._worker_model = (
            worker_model or grid_server.get_config_value("GEMINI_WORKER_MODEL", DEFAULT_GEMINI_MODEL)
        ).strip() or DEFAULT_GEMINI_MODEL
        base = (
            api_base or grid_server.get_config_value("GEMINI_API_BASE", DEFAULT_GEMINI_API_BASE)
        ).strip() or DEFAULT_GEMINI_API_BASE
        if not base.endswith("/"):
            base += "/"
        self._api_base = base

    @staticmethod
    def _model_chain(primary: str) -> list[str]:
        chain: list[str] = []
        for cand in (primary, *GEMINI_FALLBACK_CHAIN):
            c = str(cand or "").strip()
            if c and c not in chain:
                chain.append(c)
        return chain

    @staticmethod
    def _extract_chunk_text(chunk: dict[str, Any]) -> str:
        parts_out: list[str] = []
        for cand in chunk.get("candidates") or []:
            if not isinstance(cand, dict):
                continue
            content = cand.get("content") or {}
            for part in content.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("thought") is True:
                    continue
                txt = part.get("text")
                if isinstance(txt, str) and txt:
                    parts_out.append(txt)
        return "".join(parts_out)

    @staticmethod
    def _build_parts(
        prompt: str,
        attachments: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = [{"text": prompt}]
        for att in attachments or []:
            if not isinstance(att, dict):
                continue
            mime = str(att.get("mime_type") or att.get("mimeType") or "").split(";")[0].strip().lower()
            kind = str(att.get("kind") or "").strip().lower()
            if not (mime.startswith("image/") or mime.startswith("audio/") or kind in ("image", "audio")):
                continue
            b64_data = str(att.get("data_b64") or att.get("dataB64") or "").strip()
            data_url = str(att.get("data_url") or att.get("dataUrl") or "").strip()
            if not b64_data and data_url.startswith("data:") and ";base64," in data_url:
                header, b64_part = data_url.split(";base64,", 1)
                if not mime:
                    mime = header[len("data:"):].split(";")[0].strip().lower()
                b64_data = b64_part.strip()
            if not b64_data and att.get("saved_path"):
                sp = pathlib.Path(str(att["saved_path"]))
                if sp.is_file():
                    try:
                        b64_data = base64.b64encode(sp.read_bytes()).decode("ascii")
                    except OSError:
                        b64_data = ""
            if b64_data and mime:
                parts.append({"inlineData": {"mimeType": mime, "data": b64_data}})
        return parts

    def _stream_generate_content(
        self,
        primary_model: str,
        prompt: str,
        effort: str,
        stage: str,
        timeout_s: float,
        attachments: list[dict[str, Any]] | None = None,
        on_text: Callable[[str], None] | None = None,
    ) -> str:
        chain = self._model_chain(primary_model)
        parts = self._build_parts(prompt, attachments)
        base_gen_cfg = build_gemini_generation_config(effort=effort, stage=stage)
        last_err: Exception | None = None
        need_reset_on_text = False

        for model in chain:
            disable_thinking = False
            attempt = 0
            while attempt < 3:
                gen_cfg = dict(base_gen_cfg)
                if disable_thinking:
                    gen_cfg.pop("thinkingConfig", None)
                body = json.dumps(
                    {
                        "contents": [{"parts": parts}],
                        "generationConfig": gen_cfg,
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                url = f"{self._api_base}{urllib.parse.quote(model, safe='')}:streamGenerateContent?alt=sse"
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self._api_key,
                    },
                    method="POST",
                )
                try:
                    if need_reset_on_text and on_text is not None:
                        on_text("")
                        need_reset_on_text = False
                    resp_txt = ""
                    saw_sse = False
                    non_sse_lines: list[str] = []
                    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                        for raw_line in resp:
                            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                            if line.startswith("data:"):
                                saw_sse = True
                                data_str = line[5:].strip()
                                if not data_str or data_str == "[DONE]":
                                    continue
                                try:
                                    chunk_obj = json.loads(data_str)
                                except Exception:
                                    continue
                                if isinstance(chunk_obj, dict):
                                    delta = self._extract_chunk_text(chunk_obj)
                                    if delta:
                                        resp_txt += delta
                                        if on_text is not None:
                                            on_text(resp_txt)
                                            need_reset_on_text = True
                            elif not saw_sse:
                                non_sse_lines.append(line)

                    if not saw_sse and non_sse_lines:
                        raw_json = "\n".join(non_sse_lines).strip()
                        if raw_json:
                            parsed = json.loads(raw_json)
                            if isinstance(parsed, dict):
                                delta = self._extract_chunk_text(parsed)
                                if delta:
                                    resp_txt += delta
                            elif isinstance(parsed, list):
                                for item in parsed:
                                    if isinstance(item, dict):
                                        resp_txt += self._extract_chunk_text(item)
                            if resp_txt and on_text is not None:
                                on_text(resp_txt)
                                need_reset_on_text = True

                    if resp_txt.strip():
                        return resp_txt
                    last_err = RuntimeError(f"Empty response from Gemini model {model}")
                    break
                except urllib.error.HTTPError as exc:
                    try:
                        err_body = exc.read().decode("utf-8", errors="replace")
                    except Exception:
                        err_body = ""
                    last_err = RuntimeError(f"Gemini API HTTP {exc.code} for {model}: {err_body[:200]}")
                    if (
                        exc.code == 400
                        and not disable_thinking
                        and "thinking" in err_body.lower()
                        and "thinkingConfig" in gen_cfg
                    ):
                        disable_thinking = True
                        continue
                    if exc.code == 401:
                        raise last_err from exc
                    if exc.code in (400, 403, 404):
                        break
                    if exc.code in (429, 500, 502, 503, 504):
                        if attempt < 2:
                            time.sleep(0.5 if attempt == 0 else 1.2)
                            attempt += 1
                            continue
                        break
                    raise last_err from exc
                except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                    last_err = exc
                    if attempt < 2:
                        time.sleep(0.5 if attempt == 0 else 1.2)
                        attempt += 1
                        continue
                    break

        raise RuntimeError(f"Gemini API request failed: {last_err}")

    def plan_briefs(
        self,
        topic: str,
        expected_ids: list[str],
        artifact_type: str,
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_brief: Callable[[int, dict[str, str], float], None] | None = None,
    ) -> dict[str, Any]:
        p_eff = _normalize_effort(effort or "low", "planner_effort")
        t0 = time.perf_counter()
        prompt = _build_planner_prompt(topic, expected_ids, artifact_type)
        timeout_s = EFFORT_TIMEOUT_SECONDS.get(p_eff, 90.0)

        emitted: set[str] = set()
        briefs: list[dict[str, str]] = []
        brief_times: dict[str, float] = {}
        processed_lines = 0
        prev_len = 0
        num_items = len(expected_ids)

        def _on_text(cumulative: str) -> None:
            nonlocal processed_lines, prev_len
            if len(cumulative) < prev_len:
                processed_lines = 0
            prev_len = len(cumulative)
            if not cumulative:
                return
            lines = cumulative.split("\n")
            complete = lines[:-1]
            while processed_lines < len(complete):
                ln = complete[processed_lines]
                processed_lines += 1
                b = parse_pipe_line(ln, expected_ids, len(briefs))
                if b and b["id"] not in emitted and len(briefs) < num_items:
                    emitted.add(b["id"])
                    tb = round(time.perf_counter() - t0, 3)
                    brief_times[b["id"]] = tb
                    briefs.append(b)
                    if on_brief is not None:
                        on_brief(len(briefs) - 1, b, tb)

        resp_txt = self._stream_generate_content(
            primary_model=self._planner_model,
            prompt=prompt,
            effort=p_eff,
            stage="planner",
            timeout_s=timeout_s,
            on_text=_on_text,
        )
        if len(resp_txt) < prev_len:
            processed_lines = 0
        all_lines = resp_txt.split("\n")
        while processed_lines < len(all_lines):
            ln = all_lines[processed_lines]
            processed_lines += 1
            b = parse_pipe_line(ln, expected_ids, len(briefs))
            if b and b["id"] not in emitted and len(briefs) < num_items:
                emitted.add(b["id"])
                tb = round(time.perf_counter() - t0, 3)
                brief_times[b["id"]] = tb
                briefs.append(b)
                if on_brief is not None:
                    on_brief(len(briefs) - 1, b, tb)

        if not briefs:
            raise RuntimeError("Gemini Planner returned 0 valid design briefs")
        return _complete_planner_briefs(briefs, emitted, brief_times, expected_ids, t0, on_brief)

    def generate_batch(
        self,
        topic: str,
        out_dir: pathlib.Path,
        batch: list[dict[str, str]],
        artifact_type: str,
        t0: float,
        cell_times_s: dict[str, float],
        on_cell_written: Callable[[str, float], None],
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
    ) -> dict[str, Any]:
        b_eff = _normalize_effort(effort or "low", "builder_effort")
        ext = "svg" if artifact_type == "svg" else "html"
        target_ids = [b["id"] for b in batch]
        prompt = _build_worker_delim_prompt(topic, batch, artifact_type, builder_effort=b_eff)
        timeout_s = EFFORT_TIMEOUT_SECONDS.get(b_eff, 90.0)
        written: set[str] = set()

        def _on_text(cumulative: str) -> None:
            if not cumulative:
                return
            missing = [cid for cid in target_ids if cid not in written and cid not in cell_times_s]
            if not missing:
                return
            extracted = extract_delimited_blocks(
                cumulative,
                missing,
                artifact_type=artifact_type,
                allow_unprefixed=(len(target_ids) == 1),
            )
            for cid, doc in extracted.items():
                if cid not in cell_times_s:
                    _atomic_write_text(out_dir / f"{cid}.{ext}", doc)
                    tw = round(time.perf_counter() - t0, 3)
                    on_cell_written(cid, tw)
                written.add(cid)

        resp_txt = self._stream_generate_content(
            primary_model=self._worker_model,
            prompt=prompt,
            effort=b_eff,
            stage="worker",
            timeout_s=timeout_s,
            on_text=_on_text,
        )
        _on_text(resp_txt)

        if resp_txt and len(written) < len(target_ids):
            for cid in target_ids:
                if cid in written or cid in cell_times_s:
                    continue
                m = re.search(rf"===\s*{re.escape(cid)}\s*===\s*(.*)", resp_txt, flags=re.IGNORECASE | re.DOTALL)
                if m:
                    chunk = m.group(1).split("===")[0].strip()
                    if len(chunk) >= 160:
                        repaired, _ = grid_server.recover_markup(chunk, kind=ext, title=cid)
                        _atomic_write_text(out_dir / f"{cid}.{ext}", repaired)
                        tw = round(time.perf_counter() - t0, 3)
                        written.add(cid)
                        on_cell_written(cid, tw)

        return {"cells": target_ids, "written": sorted(written), "errors_429": 0}

    def plan_revisions(
        self,
        topic: str,
        targets: list[dict[str, str]],
        instruction: str,
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
    ) -> dict[str, str]:
        if len(targets) <= 1:
            return {t["src_key"]: instruction for t in targets}
        p_eff = _normalize_effort(effort or "low", "planner_effort")
        prompt = _build_revision_plan_prompt(topic, targets, instruction)
        timeout_s = min(35.0, EFFORT_TIMEOUT_SECONDS.get(p_eff, 90.0))
        resp_txt = self._stream_generate_content(
            primary_model=self._planner_model,
            prompt=prompt,
            effort=p_eff,
            stage="planner",
            timeout_s=timeout_s,
        )
        return _parse_revision_plan_lines(resp_txt, targets, instruction)

    def revise_cell(
        self,
        cell_meta: dict[str, Any],
        instruction: str,
        artifact_type: str = "html",
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_progress: Callable[[str], None] | None = None,
        model_override: str = "",
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        b_eff = _normalize_effort(effort or "low", "builder_effort")
        dst_key = str(cell_meta["dst_key"])
        norm_type = "svg" if artifact_type == "svg" else "html"
        ext = "svg" if norm_type == "svg" else "html"
        chosen_model = (
            grid_server.resolve_dock_model_id(model_override)
            if (model_override or "").strip()
            else self._worker_model
        )
        prompt = _build_revise_cell_prompt(
            cell_meta=cell_meta,
            instruction=instruction,
            artifact_type=norm_type,
            effort=b_eff,
            attachments=attachments,
        )
        timeout_s = EFFORT_TIMEOUT_SECONDS.get(b_eff, 90.0)
        last_lines = 0

        def _on_text(cumulative: str) -> None:
            nonlocal last_lines
            if not cumulative:
                last_lines = 0
                return
            ln_cnt = len(cumulative.splitlines())
            if on_progress is not None and ln_cnt != last_lines:
                last_lines = ln_cnt
                on_progress(f"Streaming {ext.upper()} ({ln_cnt} ln)")

        resp_txt = self._stream_generate_content(
            primary_model=chosen_model,
            prompt=prompt,
            effort=b_eff,
            stage="worker",
            timeout_s=timeout_s,
            attachments=attachments,
            on_text=_on_text,
        )
        blocks = extract_delimited_blocks(resp_txt, [dst_key], artifact_type=norm_type, allow_unprefixed=True)
        if dst_key in blocks:
            return blocks[dst_key]
        cleaned = re.sub(rf"^===\s*{re.escape(dst_key)}\s*===\s*", "", (resp_txt or "").strip(), flags=re.I)
        if not cleaned.strip():
            raise RuntimeError(f"Revision for {dst_key} returned empty output")
        updated_doc, _ = grid_server.recover_markup(cleaned, kind=ext, title=dst_key)
        return updated_doc


class _SubprocessPromptBackend(GridBackendAdapter):
    """Shared helper for non-interactive CLI backends (Antigravity `agy -p` or custom runner)."""

    def _run_prompt(
        self,
        prompt: str,
        effort: str,
        workspace_dir: pathlib.Path | None = None,
    ) -> str:
        raise NotImplementedError

    def plan_briefs(
        self,
        topic: str,
        expected_ids: list[str],
        artifact_type: str,
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_brief: Callable[[int, dict[str, str], float], None] | None = None,
    ) -> dict[str, Any]:
        p_eff = _normalize_effort(effort or "low", "planner_effort")
        t0 = time.perf_counter()
        prompt = _build_planner_prompt(topic, expected_ids, artifact_type)
        out = self._run_prompt(prompt, effort=p_eff, workspace_dir=workspace_dir)
        emitted: set[str] = set()
        briefs: list[dict[str, str]] = []
        brief_times: dict[str, float] = {}
        for ln in out.splitlines():
            b = parse_pipe_line(ln, expected_ids, len(briefs))
            if b and b["id"] not in emitted and len(briefs) < len(expected_ids):
                emitted.add(b["id"])
                tb = round(time.perf_counter() - t0, 3)
                brief_times[b["id"]] = tb
                briefs.append(b)
                if on_brief is not None:
                    on_brief(len(briefs) - 1, b, tb)
        if not briefs:
            raise RuntimeError(f"{self.backend_label} returned 0 valid design briefs")
        return _complete_planner_briefs(briefs, emitted, brief_times, expected_ids, t0, on_brief)

    def generate_batch(
        self,
        topic: str,
        out_dir: pathlib.Path,
        batch: list[dict[str, str]],
        artifact_type: str,
        t0: float,
        cell_times_s: dict[str, float],
        on_cell_written: Callable[[str, float], None],
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
    ) -> dict[str, Any]:
        b_eff = _normalize_effort(effort or "low", "builder_effort")
        ext = "svg" if artifact_type == "svg" else "html"
        target_ids = [b["id"] for b in batch]
        prompt = _build_worker_delim_prompt(topic, batch, artifact_type, builder_effort=b_eff)
        out = self._run_prompt(prompt, effort=b_eff, workspace_dir=workspace_dir)
        extracted = extract_delimited_blocks(
            out,
            target_ids,
            artifact_type=artifact_type,
            allow_unprefixed=(len(target_ids) == 1),
        )
        written: set[str] = set()
        for cid, doc in extracted.items():
            if cid not in cell_times_s:
                _atomic_write_text(out_dir / f"{cid}.{ext}", doc)
                on_cell_written(cid, round(time.perf_counter() - t0, 3))
            written.add(cid)
        if not written:
            raise RuntimeError(f"{self.backend_label} produced 0 valid {ext.upper()} cells for {target_ids}")
        return {"cells": target_ids, "written": sorted(written), "errors_429": 0}

    def plan_revisions(
        self,
        topic: str,
        targets: list[dict[str, str]],
        instruction: str,
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
    ) -> dict[str, str]:
        if len(targets) <= 1:
            return {t["src_key"]: instruction for t in targets}
        p_eff = _normalize_effort(effort or "low", "planner_effort")
        prompt = _build_revision_plan_prompt(topic, targets, instruction)
        out = self._run_prompt(prompt, effort=p_eff, workspace_dir=workspace_dir)
        return _parse_revision_plan_lines(out, targets, instruction)

    def revise_cell(
        self,
        cell_meta: dict[str, Any],
        instruction: str,
        artifact_type: str = "html",
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_progress: Callable[[str], None] | None = None,
        model_override: str = "",
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        b_eff = _normalize_effort(effort or "low", "builder_effort")
        dst_key = str(cell_meta["dst_key"])
        norm_type = "svg" if artifact_type == "svg" else "html"
        ext = "svg" if norm_type == "svg" else "html"
        if on_progress is not None:
            on_progress(f"Running {self.backend_label}")
        prompt = _build_revise_cell_prompt(
            cell_meta=cell_meta,
            instruction=instruction,
            artifact_type=norm_type,
            effort=b_eff,
            attachments=attachments,
        )
        out = self._run_prompt(prompt, effort=b_eff, workspace_dir=workspace_dir)
        blocks = extract_delimited_blocks(out, [dst_key], artifact_type=norm_type, allow_unprefixed=True)
        if dst_key in blocks:
            return blocks[dst_key]
        cleaned = re.sub(rf"^===\s*{re.escape(dst_key)}\s*===\s*", "", (out or "").strip(), flags=re.I)
        if not cleaned.strip():
            raise RuntimeError(f"{self.backend_label} revision for {dst_key} returned empty output")
        if norm_type == "svg" and "<svg" not in cleaned.lower():
            raise RuntimeError(f"{self.backend_label} revision for {dst_key} produced non-SVG output")
        if norm_type == "html" and "<" not in cleaned:
            raise RuntimeError(f"{self.backend_label} revision for {dst_key} produced non-HTML output")
        repaired, _ = grid_server.recover_markup(cleaned, kind=ext, title=dst_key)
        return repaired


class AntigravityLocalBackend(_SubprocessPromptBackend):
    """Non-interactive public Antigravity CLI backend (`agy -p <prompt> --output-format text`)."""

    backend_label: str = "Local Antigravity"

    def __init__(self, agy_cmd: str = "") -> None:
        self._agy_cmd_override = grid_server.get_config_value("FLASH_GRID_AGY_CMD", "").strip()
        self._explicit_cmd = str(agy_cmd or "").strip()

    def _build_cmd(self, prompt: str) -> list[str]:
        if self._agy_cmd_override:
            return shlex.split(self._agy_cmd_override) + [prompt]
        if self._explicit_cmd and (" " in self._explicit_cmd or pathlib.Path(self._explicit_cmd).name != "agy"):
            parts = shlex.split(self._explicit_cmd)
            if "-p" not in parts and "--output-format" not in parts:
                return parts + ["-p", prompt, "--output-format", "text"]
            return parts + [prompt]
        agy_bin = self._explicit_cmd or shutil.which("agy") or ""
        if not agy_bin:
            raise RuntimeError("Local Antigravity `agy` CLI not found on PATH")
        return [agy_bin, "-p", prompt, "--output-format", "text"]

    def _run_prompt(
        self,
        prompt: str,
        effort: str,
        workspace_dir: pathlib.Path | None = None,
    ) -> str:
        cmd = self._build_cmd(prompt)
        timeout_s = EFFORT_TIMEOUT_SECONDS.get(_normalize_effort(effort or "low"), 90.0)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(workspace_dir) if workspace_dir else None,
            timeout=timeout_s,
            check=True,
        )
        stdout = (proc.stdout or "").strip()
        if not stdout:
            raise RuntimeError("Local Antigravity `agy` returned empty output")
        return stdout


class CommandBackendAdapter(_SubprocessPromptBackend):
    """External CLI adapter running a user-supplied command via FLASH_GRID_RUNNER_CMD."""

    def __init__(self, command_template: str, label: str = "External CLI") -> None:
        self._cmd = shlex.split(command_template)
        if not self._cmd:
            raise ValueError("FLASH_GRID_RUNNER_CMD must not be empty")
        self.backend_label = label or "External CLI"

    def _run_prompt(
        self,
        prompt: str,
        effort: str,
        workspace_dir: pathlib.Path | None = None,
    ) -> str:
        timeout_s = EFFORT_TIMEOUT_SECONDS.get(_normalize_effort(effort or "low"), 90.0)
        proc = subprocess.run(
            self._cmd,
            input=prompt,
            capture_output=True,
            text=True,
            cwd=str(workspace_dir) if workspace_dir else None,
            timeout=timeout_s,
            check=True,
        )
        stdout = (proc.stdout or "").strip()
        if not stdout:
            raise RuntimeError(f"{self.backend_label} returned empty output")
        return stdout


class FallbackBackend(GridBackendAdapter):
    """Tries primary backend and falls back cleanly to secondary backend."""

    def __init__(self, primary: GridBackendAdapter, fallback: GridBackendAdapter) -> None:
        self.primary = primary
        self.fallback = fallback
        self.backend_label = primary.backend_label

    def plan_briefs(
        self,
        topic: str,
        expected_ids: list[str],
        artifact_type: str,
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_brief: Callable[[int, dict[str, str], float], None] | None = None,
    ) -> dict[str, Any]:
        seen_lock = threading.Lock()
        seen_ids: set[str] = set()

        def _dedup_on_brief(idx: int, brief: dict[str, str], tb: float) -> None:
            if on_brief is None:
                return
            bid = str(brief.get("id") or "").upper()
            with seen_lock:
                if not bid or bid in seen_ids:
                    return
                seen_ids.add(bid)
            on_brief(idx, brief, tb)

        try:
            return self.primary.plan_briefs(
                topic=topic,
                expected_ids=expected_ids,
                artifact_type=artifact_type,
                effort=effort,
                workspace_dir=workspace_dir,
                on_brief=_dedup_on_brief,
            )
        except Exception:
            self.backend_label = self.fallback.backend_label
            return self.fallback.plan_briefs(
                topic=topic,
                expected_ids=expected_ids,
                artifact_type=artifact_type,
                effort=effort,
                workspace_dir=workspace_dir,
                on_brief=_dedup_on_brief,
            )

    def generate_batch(
        self,
        topic: str,
        out_dir: pathlib.Path,
        batch: list[dict[str, str]],
        artifact_type: str,
        t0: float,
        cell_times_s: dict[str, float],
        on_cell_written: Callable[[str, float], None],
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
    ) -> dict[str, Any]:
        try:
            return self.primary.generate_batch(
                topic=topic,
                out_dir=out_dir,
                batch=batch,
                artifact_type=artifact_type,
                t0=t0,
                cell_times_s=cell_times_s,
                on_cell_written=on_cell_written,
                effort=effort,
                workspace_dir=workspace_dir,
            )
        except Exception:
            self.backend_label = self.fallback.backend_label
            return self.fallback.generate_batch(
                topic=topic,
                out_dir=out_dir,
                batch=batch,
                artifact_type=artifact_type,
                t0=t0,
                cell_times_s=cell_times_s,
                on_cell_written=on_cell_written,
                effort=effort,
                workspace_dir=workspace_dir,
            )

    def plan_revisions(
        self,
        topic: str,
        targets: list[dict[str, str]],
        instruction: str,
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
    ) -> dict[str, str]:
        try:
            return self.primary.plan_revisions(
                topic=topic,
                targets=targets,
                instruction=instruction,
                effort=effort,
                workspace_dir=workspace_dir,
            )
        except Exception:
            self.backend_label = self.fallback.backend_label
            return self.fallback.plan_revisions(
                topic=topic,
                targets=targets,
                instruction=instruction,
                effort=effort,
                workspace_dir=workspace_dir,
            )

    def revise_cell(
        self,
        cell_meta: dict[str, Any],
        instruction: str,
        artifact_type: str = "html",
        effort: str = "low",
        workspace_dir: pathlib.Path | None = None,
        on_progress: Callable[[str], None] | None = None,
        model_override: str = "",
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        try:
            return self.primary.revise_cell(
                cell_meta=cell_meta,
                instruction=instruction,
                artifact_type=artifact_type,
                effort=effort,
                workspace_dir=workspace_dir,
                on_progress=on_progress,
                model_override=model_override,
                attachments=attachments,
            )
        except Exception:
            self.backend_label = self.fallback.backend_label
            return self.fallback.revise_cell(
                cell_meta=cell_meta,
                instruction=instruction,
                artifact_type=artifact_type,
                effort=effort,
                workspace_dir=workspace_dir,
                on_progress=on_progress,
                model_override=model_override,
                attachments=attachments,
            )

    def close(self) -> int:
        return self.primary.close() + self.fallback.close()


def has_live_runner_configured() -> bool:
    """Return True when a Gemini API key, custom CLI runner, or explicit local agy runner is available."""
    if grid_server.get_api_key():
        return True
    if grid_server.get_config_value("FLASH_GRID_RUNNER_CMD", ""):
        return True
    if grid_server.get_config_value("FLASH_GRID_PREFER_AGY", "") == "1":
        if grid_server.get_config_value("FLASH_GRID_AGY_CMD", "") or shutil.which("agy"):
            return True
    return False


def resolve_backend_adapter(
    backend: GridBackendAdapter | None = None,
    planner_model: str = "",
    worker_model: str = "",
) -> GridBackendAdapter:
    """Resolve the public execution backend dynamically at call time."""
    if backend is not None:
        return backend

    eff_planner = (
        planner_model or grid_server.get_config_value("GEMINI_PLANNER_MODEL", DEFAULT_GEMINI_MODEL)
    ).strip() or DEFAULT_GEMINI_MODEL
    eff_worker = (
        worker_model or grid_server.get_config_value("GEMINI_WORKER_MODEL", DEFAULT_GEMINI_MODEL)
    ).strip() or DEFAULT_GEMINI_MODEL

    api_key = grid_server.get_api_key()
    api_base = grid_server.get_config_value("GEMINI_API_BASE", DEFAULT_GEMINI_API_BASE)
    api_fallback = (
        GeminiDeveloperAPIBackend(
            api_key=api_key,
            planner_model=eff_planner,
            worker_model=eff_worker,
            api_base=api_base,
        )
        if api_key
        else None
    )
    no_fallback = grid_server.get_config_value("FLASH_GRID_NO_FALLBACK", "") == "1"

    ext_cmd = grid_server.get_config_value("FLASH_GRID_RUNNER_CMD", "").strip()
    if ext_cmd:
        ext_lbl = grid_server.get_config_value("FLASH_GRID_BACKEND_LABEL", "External CLI") or "External CLI"
        cmd_adapter = CommandBackendAdapter(ext_cmd, label=ext_lbl)
        if api_fallback is not None and not no_fallback:
            return FallbackBackend(cmd_adapter, api_fallback)
        return cmd_adapter

    prefer_agy = grid_server.get_config_value("FLASH_GRID_PREFER_AGY", "") == "1"
    agy_cmd = grid_server.get_config_value("FLASH_GRID_AGY_CMD", "").strip()
    agy_bin = agy_cmd or (shutil.which("agy") or "")
    if (prefer_agy or api_fallback is None) and agy_bin:
        agy_adapter = AntigravityLocalBackend(agy_cmd=agy_bin)
        if api_fallback is not None and not no_fallback:
            return FallbackBackend(agy_adapter, api_fallback)
        return agy_adapter

    if api_fallback is not None:
        return api_fallback

    raise RuntimeError(
        "Missing GEMINI_API_KEY in environment, and no local runner (FLASH_GRID_RUNNER_CMD) configured."
    )


def run_design_grid(
    topic: str,
    out_dir: pathlib.Path,
    count: int = 16,
    artifact_type: str = "html",
    gen: int = 1,
    max_workers: int = 8,
    effort: str = "low",
    planner_effort: str = "",
    builder_effort: str = "",
    planner_model: str = "",
    worker_model: str = "",
    conversation_id: str = "",
    export_snapshot: pathlib.Path | None = None,
    live_url: str = "",
    backend: GridBackendAdapter | None = None,
    run_id: str = "",
    parent_gen: int | None = None,
    slots: list[str] | None = None,
    kept_keys: list[str] | None = None,
    targets: list[str] | None = None,
) -> dict[str, Any]:
    """Execute overlapped 1 Gemini Planner + <=8 Flash generation into `out_dir`."""
    eff_cfg = resolve_effort_config(effort=effort, planner_effort=planner_effort, builder_effort=builder_effort)
    p_eff = eff_cfg["planner_effort"]
    b_eff = eff_cfg["builder_effort"]
    out_dir = pathlib.Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    clamped_count = max(1, min(16, int(count)))
    norm_type = "svg" if artifact_type in ("svg", "logo", "logos") else "html"
    ext = "svg" if norm_type == "svg" else "html"
    clean_kept = [k for k in (kept_keys or []) if grid_server.parse_cell_key(k)]
    expected_ids = (
        [k for k in targets if grid_server.parse_cell_key(k)]
        if targets
        else [f"{gen}{grid_server.ALL_LETTERS[i]}" for i in range(clamped_count)]
    )
    recorded_slots = (
        [k for k in slots if grid_server.parse_cell_key(k)]
        if slots
        else list(expected_ids)
    )

    batches = compute_worker_batches(max(1, len(expected_ids)), max_workers=max_workers)
    num_workers = len(batches)

    manifest_path = out_dir / "grid_manifest.json"
    existing_manifest = grid_server._read_manifest(out_dir) if gen > 1 else {}
    existing_gens = dict(existing_manifest.get("generations") or {}) if gen > 1 else {}
    existing_g_meta = existing_gens.get(str(gen)) if isinstance(existing_gens.get(str(gen)), dict) else {}
    resolved_parent = (
        parent_gen
        if parent_gen is not None
        else (existing_g_meta.get("parent_gen") if existing_g_meta else ((gen - 1) if gen > 1 else None))
    )
    manifest: dict[str, Any] = {
        "topic": topic,
        "status": "running",
        "count": existing_manifest.get("count", clamped_count) if gen > 1 else clamped_count,
        "artifact_type": norm_type,
        "effort": {"planner": p_eff, "builder": b_eff},
        "conversation_id": conversation_id or existing_manifest.get("conversation_id") or "",
        "kept_keys": clean_kept,
        "generations": existing_gens,
        "briefs": dict(existing_manifest.get("briefs") or {}),
        "revisions": dict(existing_manifest.get("revisions") or {}),
        "cell_times_s": dict(existing_manifest.get("cell_times_s") or {}),
        "errors": {},
        "lineage_edges": list(existing_manifest.get("lineage_edges") or []),
        "timing": {"workers": num_workers},
    }
    grid_server.ensure_generation_record(
        manifest,
        gen_num=gen,
        slots=recorded_slots,
        kept_keys=clean_kept,
        target_keys=expected_ids,
        parent_gen=resolved_parent,
        instruction=topic,
        base_count=existing_manifest.get("count", clamped_count) if gen > 1 else clamped_count,
    )
    _atomic_write_json(manifest_path, manifest)

    adapter = resolve_backend_adapter(
        backend=backend,
        planner_model=planner_model,
        worker_model=worker_model,
    )

    manifest_lock = threading.Lock()
    cell_times_s: dict[str, float] = {}
    run_slug = f"g{gen}-{int(time.time()) % 100000}"
    active_run_id = run_id or f"grid-{run_slug}"

    t0 = time.perf_counter()
    emitter = _WorkerTelemetryEmitter(
        out_dir=out_dir,
        run_id=active_run_id,
        backend_label=adapter.backend_label,
        targets=expected_ids,
        kept_keys=clean_kept,
        mode="generate",
    )
    emitter.set_phase("planning", f"Gemini Planner: planning {clamped_count} variations")

    worker_pool = concurrent.futures.ThreadPoolExecutor(max_workers=num_workers + 4)
    brief_buf: list[dict[str, str]] = []
    briefs_by_id: dict[str, dict[str, str]] = {}
    next_worker_idx = [0]
    worker_futs: list[concurrent.futures.Future[dict[str, Any]]] = []

    def _on_cell_written(cid: str, tw: float) -> None:
        with manifest_lock:
            cell_times_s.setdefault(cid, tw)
            manifest["cell_times_s"][cid] = cell_times_s[cid]
            _atomic_write_json(manifest_path, manifest)
        emitter.update_worker(cid, "DONE", step="Ready", force=True)

    def _dispatch_worker(w_idx: int, batch_items: list[dict[str, str]]) -> dict[str, Any]:
        for bi in batch_items:
            emitter.update_worker(bi["id"], "STREAMING", step=f"Generating {bi['name']}")
        return adapter.generate_batch(
            topic=topic,
            out_dir=out_dir,
            batch=batch_items,
            artifact_type=norm_type,
            t0=t0,
            cell_times_s=cell_times_s,
            on_cell_written=_on_cell_written,
            effort=b_eff,
            workspace_dir=out_dir,
        )

    def _on_brief(_idx: int, b: dict[str, str], _tb: float) -> None:
        batch_copy: list[dict[str, str]] | None = None
        w_id = -1
        with manifest_lock:
            if b["id"] in briefs_by_id:
                return
            briefs_by_id[b["id"]] = b
            manifest["briefs"][b["id"]] = {
                "name": b["name"],
                "spec": b["spec"],
                "bg": b["bg"],
                "accent": b["accent"],
                "font": b["font"],
                "lineage": f"from Gen {resolved_parent}" if (gen > 1 and resolved_parent is not None) else f"Gen {gen} seed",
            }
            _atomic_write_json(manifest_path, manifest)

            if next_worker_idx[0] < num_workers:
                brief_buf.append(b)
                needed = batches[next_worker_idx[0]]
                if len(brief_buf) == needed:
                    batch_copy = list(brief_buf)
                    brief_buf.clear()
                    w_id = next_worker_idx[0]
                    next_worker_idx[0] += 1

        if batch_copy is not None:
            if w_id == 0:
                emitter.set_phase("working", f"Generating {clamped_count} variations ({expected_ids[0]}..{expected_ids[-1]})")
            worker_futs.append(worker_pool.submit(_dispatch_worker, w_id, batch_copy))

    total_429 = 0
    planner_meta: dict[str, Any] = {}

    try:
        planner_meta = adapter.plan_briefs(
            topic=topic,
            expected_ids=expected_ids,
            artifact_type=norm_type,
            effort=p_eff,
            workspace_dir=out_dir,
            on_brief=_on_brief,
        )
        if int(planner_meta.get("raw_parsed_briefs") or 0) <= 0:
            raise RuntimeError("Gemini Planner returned 0 valid design briefs")

        with manifest_lock:
            rem_batch = list(brief_buf) if (brief_buf and next_worker_idx[0] < num_workers) else None
            if rem_batch is not None:
                rem_idx = next_worker_idx[0]
                next_worker_idx[0] += 1
                brief_buf.clear()
            else:
                rem_idx = -1
        if rem_batch is not None:
            if rem_idx == 0:
                emitter.set_phase("working", f"Generating {clamped_count} variations ({expected_ids[0]}..{expected_ids[-1]})")
            worker_futs.append(worker_pool.submit(_dispatch_worker, rem_idx, rem_batch))

        for fut in worker_futs:
            w_res = fut.result()
            total_429 += int(w_res.get("errors_429") or 0)

        missing_ids = [cid for cid in expected_ids if not (out_dir / f"{cid}.{ext}").is_file()]
        if missing_ids:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(missing_ids))) as rpool:
                rfuts = [
                    rpool.submit(
                        adapter.generate_batch,
                        topic,
                        out_dir,
                        [briefs_by_id[mid]],
                        norm_type,
                        t0,
                        cell_times_s,
                        _on_cell_written,
                        b_eff,
                        out_dir,
                    )
                    for mid in missing_ids
                    if mid in briefs_by_id
                ]
                for rf in concurrent.futures.as_completed(rfuts):
                    total_429 += int(rf.result().get("errors_429") or 0)
    except Exception as exc:
        err_msg = grid_server._sanitize_copy(str(exc))[:160]
        with manifest_lock:
            manifest["status"] = "error"
            manifest["errors"]["run"] = err_msg
            _atomic_write_json(manifest_path, manifest)
        emitter.set_phase("error", f"Runner interrupted · {err_msg or 'generation failed'}")
        raise
    finally:
        emitter.close()
        worker_pool.shutdown(wait=False)
        adapter.close()

    sorted_times = sorted(cell_times_s[c] for c in expected_ids if c in cell_times_s)
    total_s = sorted_times[-1] if len(sorted_times) == clamped_count else round(time.perf_counter() - t0, 3)
    plan_s = round(float(planner_meta.get("t_all_briefs_s") or 0.0), 3)
    flash_build_s = round(max(0.1, total_s - plan_s), 3)

    hashes: set[str] = set()
    line_counts: list[int] = []
    valid_count = 0
    for cid in expected_ids:
        fp = out_dir / f"{cid}.{ext}"
        if fp.is_file() and fp.stat().st_size > 40:
            txt = fp.read_text(encoding="utf-8", errors="replace")
            valid_count += 1
            hashes.add(hashlib.sha256(txt.encode("utf-8")).hexdigest())
            line_counts.append(len(txt.splitlines()))
        else:
            manifest["errors"][cid] = "Generation incomplete"

    if valid_count == 0:
        err_msg = "Generation produced 0 valid variations"
        manifest["status"] = "error"
        _atomic_write_json(manifest_path, manifest)
        emitter.set_phase("error", f"Runner interrupted · {err_msg}")
        raise RuntimeError(err_msg)

    emitter.set_phase("done", f"Done · Generated {valid_count} variations in {total_s:.1f}s")

    manifest["status"] = "ready"
    manifest["timing"] = {
        "plan_s": round(plan_s, 2),
        "flash_build_s": round(flash_build_s, 2),
        "total_s": round(total_s, 2),
        "workers": num_workers,
        "total_agents": 1 + num_workers,
        "t_first_brief_s": planner_meta.get("t_first_brief_s"),
        "t_all_briefs_s": plan_s,
        "t_first_site_s": sorted_times[0] if sorted_times else None,
        "t_mid_site_s": sorted_times[(clamped_count // 2) - 1] if len(sorted_times) >= max(1, clamped_count // 2) else None,
        "t_last_site_s": total_s,
    }
    _atomic_write_json(manifest_path, manifest)

    exported_snapshot_str = None
    if export_snapshot is not None:
        s_out = grid_server.export_snapshot_html(out_dir, pathlib.Path(export_snapshot), live_url=live_url)
        exported_snapshot_str = str(s_out)

    summary = {
        "topic": topic,
        "out_dir": str(out_dir),
        "status": "ready",
        "artifact_type": norm_type,
        "effort": {"planner": p_eff, "builder": b_eff},
        "backend": adapter.backend_label,
        "count_expected": clamped_count,
        "count_valid": valid_count,
        "unique_sha256": len(hashes),
        "workers": num_workers,
        "total_agents": 1 + num_workers,
        "plan_s": round(plan_s, 3),
        "flash_build_s": round(flash_build_s, 3),
        "total_s": round(total_s, 3),
        "t_first_brief_s": planner_meta.get("t_first_brief_s"),
        "t_all_briefs_s": plan_s,
        "t_first_site_s": sorted_times[0] if sorted_times else None,
        "t_last_site_s": total_s,
        "errors_429": total_429,
        "lines_min_med_max": [min(line_counts), int(statistics.median(line_counts)), max(line_counts)] if line_counts else None,
        "cell_times_s": dict(sorted(cell_times_s.items(), key=lambda kv: kv[1])),
        "exported_snapshot": exported_snapshot_str,
    }
    _atomic_write_json(out_dir / "run_summary.json", summary)
    return summary


def regenerate_around_keepers(
    out_dir: pathlib.Path,
    keep_keys: list[str],
    target_keys: list[str],
    instruction: str,
    artifact_type: str = "",
    max_workers: int = 8,
    effort: str = "low",
    planner_effort: str = "",
    builder_effort: str = "",
    planner_model: str = "",
    worker_model: str = "",
    model_override: str = "",
    attachments: list[dict[str, Any]] | None = None,
    backend: GridBackendAdapter | None = None,
    run_id: str = "",
    export_snapshot: pathlib.Path | None = None,
    live_url: str = "",
    target_gen: int | None = None,
    slots: list[str] | None = None,
    parent_gen: int | None = None,
) -> dict[str, Any]:
    """Preserve `keep_keys` untouched on disk and regenerate `target_keys` inspired by them."""
    eff_cfg = resolve_effort_config(effort=effort, planner_effort=planner_effort, builder_effort=builder_effort)
    p_eff = eff_cfg["planner_effort"]
    b_eff = eff_cfg["builder_effort"]
    out_dir = pathlib.Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    clean_keep: list[str] = []
    for raw_k in keep_keys:
        ck = str(raw_k or "").strip().lstrip("@").upper()
        if grid_server.CELL_KEY_RE.match(ck) and ck not in clean_keep:
            clean_keep.append(ck)
    keep_set = set(clean_keep)

    clean_targets: list[str] = []
    for raw_t in target_keys:
        ct = str(raw_t or "").strip().lstrip("@").upper()
        if grid_server.CELL_KEY_RE.match(ct) and ct not in keep_set and ct not in clean_targets:
            clean_targets.append(ct)
    if not clean_targets:
        raise ValueError("target_keys must contain at least one non-kept cell ID")

    manifest_path = out_dir / "grid_manifest.json"
    manifest = grid_server._read_manifest(out_dir)
    manifest.setdefault("briefs", {})
    manifest.setdefault("revisions", {})
    manifest.setdefault("cell_times_s", {})
    manifest.setdefault("lineage_edges", [])
    manifest.setdefault("errors", {})

    base_topic = str(manifest.get("topic") or "Parallel Design Exploration")
    raw_type = str(artifact_type or manifest.get("artifact_type") or "").strip().lower()
    if raw_type in ("svg", "logo", "logos"):
        norm_type = "svg"
    elif not raw_type:
        norm_type = grid_server._infer_project_artifact_type(out_dir, manifest)
    else:
        norm_type = "html"
    ext = "svg" if norm_type == "svg" else "html"

    # Read kept cells across generations and capture pre-run SHA256 hashes.
    kept_context_lines: list[str] = []
    kept_pre_hashes: dict[str, str] = {}
    for kk in clean_keep:
        kind, src_path = grid_server._locate_cell_source(out_dir, kk, preferred_type=norm_type)
        b_meta = manifest["briefs"].get(kk) or {}
        nm = str(b_meta.get("name") or f"Variation {kk}")
        spec = str(b_meta.get("spec") or "")
        snippet = ""
        if src_path is not None and src_path.is_file():
            raw_bytes = src_path.read_bytes()
            kept_pre_hashes[kk] = hashlib.sha256(raw_bytes).hexdigest()
            snippet = raw_bytes.decode("utf-8", errors="replace")[:900].replace("\n", " ")
        kept_context_lines.append(f"- {kk} ({nm}, {spec}): {snippet[:360]}")

    keep_label = ", ".join(clean_keep) if clean_keep else "selected keepers"
    inspiration_topic = (
        f"{base_topic} | User direction: {instruction.strip()} | "
        f"Create distinct new variations inspired by kept designs ({keep_label}): "
        + " ; ".join(kept_context_lines)
    )

    batches = compute_worker_batches(len(clean_targets), max_workers=max_workers)
    num_workers = len(batches)

    manifest["status"] = "running"
    manifest["kept_keys"] = clean_keep
    resolved_target_gen = int(target_gen or 0)
    if resolved_target_gen <= 0 and clean_targets:
        first_tm = grid_server.CELL_KEY_RE.match(clean_targets[0])
        if first_tm:
            resolved_target_gen = int(first_tm.group(1))
    if resolved_target_gen >= 1:
        recorded_slots = list(slots or [])
        if not recorded_slots:
            base_cnt = max(1, min(16, int(manifest.get("count") or (len(clean_keep) + len(clean_targets)) or 16)))
            recorded_slots, _, _ = grid_server.build_generation_slots(
                next_gen=resolved_target_gen,
                slot_count=base_cnt,
                keep_keys=clean_keep,
                explicit_target_letters=[
                    t[-1] for t in clean_targets if grid_server.CELL_KEY_RE.match(t)
                ],
            )
        grid_server.ensure_generation_record(
            manifest,
            gen_num=resolved_target_gen,
            slots=recorded_slots,
            kept_keys=clean_keep,
            target_keys=clean_targets,
            parent_gen=parent_gen,
            instruction=instruction,
            base_count=int(manifest.get("count") or len(recorded_slots) or 16),
        )
    _atomic_write_json(manifest_path, manifest)

    chosen_worker_model = (
        grid_server.resolve_dock_model_id(model_override)
        if (model_override or "").strip()
        else worker_model
    )
    adapter = resolve_backend_adapter(
        backend=backend,
        planner_model=planner_model,
        worker_model=chosen_worker_model,
    )

    manifest_lock = threading.Lock()
    cell_times_s: dict[str, float] = {}
    active_run_id = run_id or f"keep-regen-{int(time.time() * 1000)}"

    t0 = time.perf_counter()
    emitter = _WorkerTelemetryEmitter(
        out_dir=out_dir,
        run_id=active_run_id,
        backend_label=adapter.backend_label,
        targets=clean_targets,
        kept_keys=clean_keep,
        mode="keep_and_regenerate",
    )
    emitter.set_phase("planning", f"Keeping {', '.join('@' + k for k in clean_keep[:3])} · planning {len(clean_targets)} variations")

    worker_pool = concurrent.futures.ThreadPoolExecutor(max_workers=num_workers + 4)
    brief_buf: list[dict[str, str]] = []
    briefs_by_id: dict[str, dict[str, str]] = {}
    next_worker_idx = [0]
    worker_futs: list[concurrent.futures.Future[dict[str, Any]]] = []

    def _on_cell_written(cid: str, tw: float) -> None:
        if cid in keep_set:
            return
        with manifest_lock:
            cell_times_s.setdefault(cid, tw)
            manifest["cell_times_s"][cid] = cell_times_s[cid]
            rev_num = int(manifest["revisions"].get(cid) or 0) + 1
            manifest["revisions"][cid] = rev_num
            _atomic_write_json(manifest_path, manifest)
        emitter.update_worker(cid, "DONE", step="Ready", force=True)

    def _dispatch_worker(w_idx: int, batch_items: list[dict[str, str]]) -> dict[str, Any]:
        safe_batch = [bi for bi in batch_items if bi["id"] not in keep_set]
        if not safe_batch:
            return {"cells": [], "written": [], "errors_429": 0}
        for bi in safe_batch:
            emitter.update_worker(bi["id"], "STREAMING", step=f"Generating {bi['name']}")
        return adapter.generate_batch(
            topic=inspiration_topic,
            out_dir=out_dir,
            batch=safe_batch,
            artifact_type=norm_type,
            t0=t0,
            cell_times_s=cell_times_s,
            on_cell_written=_on_cell_written,
            effort=b_eff,
            workspace_dir=out_dir,
        )

    def _on_brief(_idx: int, b: dict[str, str], _tb: float) -> None:
        if b["id"] in keep_set:
            return
        batch_copy: list[dict[str, str]] | None = None
        w_id = -1
        with manifest_lock:
            if b["id"] in briefs_by_id:
                return
            briefs_by_id[b["id"]] = b
            manifest["briefs"][b["id"]] = {
                "name": b["name"],
                "spec": b["spec"],
                "bg": b["bg"],
                "accent": b["accent"],
                "font": b["font"],
                "inspired_by": list(clean_keep),
                "lineage": f"inspired by {keep_label}",
            }
            for kk in clean_keep[:2]:
                manifest["lineage_edges"].append(build_lineage_entry(kk, b["id"], instruction))
            _atomic_write_json(manifest_path, manifest)

            if next_worker_idx[0] < num_workers:
                brief_buf.append(b)
                needed = batches[next_worker_idx[0]]
                if len(brief_buf) == needed:
                    batch_copy = list(brief_buf)
                    brief_buf.clear()
                    w_id = next_worker_idx[0]
                    next_worker_idx[0] += 1

        if batch_copy is not None:
            if w_id == 0:
                emitter.set_phase(
                    "working",
                    f"Keeping {', '.join('@' + k for k in clean_keep[:3])} · regenerating {len(clean_targets)} cards",
                )
            worker_futs.append(worker_pool.submit(_dispatch_worker, w_id, batch_copy))

    planner_meta: dict[str, Any] = {}
    try:
        planner_meta = adapter.plan_briefs(
            topic=inspiration_topic,
            expected_ids=clean_targets,
            artifact_type=norm_type,
            effort=p_eff,
            workspace_dir=out_dir,
            on_brief=_on_brief,
        )
        with manifest_lock:
            rem_batch = list(brief_buf) if (brief_buf and next_worker_idx[0] < num_workers) else None
            if rem_batch is not None:
                rem_idx = next_worker_idx[0]
                next_worker_idx[0] += 1
                brief_buf.clear()
            else:
                rem_idx = -1
        if rem_batch is not None:
            if rem_idx == 0:
                emitter.set_phase(
                    "working",
                    f"Keeping {', '.join('@' + k for k in clean_keep[:3])} · regenerating {len(clean_targets)} cards",
                )
            worker_futs.append(worker_pool.submit(_dispatch_worker, rem_idx, rem_batch))

        for fut in worker_futs:
            fut.result()

        missing_ids = [cid for cid in clean_targets if cid not in cell_times_s and cid in briefs_by_id]
        if missing_ids:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(missing_ids))) as rpool:
                rfuts = [
                    rpool.submit(
                        adapter.generate_batch,
                        inspiration_topic,
                        out_dir,
                        [briefs_by_id[mid]],
                        norm_type,
                        t0,
                        cell_times_s,
                        _on_cell_written,
                        b_eff,
                        out_dir,
                    )
                    for mid in missing_ids
                ]
                for rf in concurrent.futures.as_completed(rfuts):
                    rf.result()
    except Exception as exc:
        err_msg = grid_server._sanitize_copy(str(exc))[:160]
        with manifest_lock:
            manifest["status"] = "error"
            manifest["errors"]["run"] = err_msg
            _atomic_write_json(manifest_path, manifest)
        emitter.set_phase("error", f"Runner interrupted · {err_msg or 'regeneration failed'}")
        raise
    finally:
        emitter.close()
        worker_pool.shutdown(wait=False)
        adapter.close()

    # Verify kept files on disk were never modified.
    for kk, pre_hash in kept_pre_hashes.items():
        _, src_path = grid_server._locate_cell_source(out_dir, kk, preferred_type=norm_type)
        if src_path is not None and src_path.is_file():
            post_hash = hashlib.sha256(src_path.read_bytes()).hexdigest()
            if post_hash != pre_hash:
                raise RuntimeError(f"Invariant violation: kept cell {kk} was modified on disk")

    elapsed_s = round(time.perf_counter() - t0, 3)
    plan_s = round(float(planner_meta.get("t_all_briefs_s") or 0.0), 3)
    flash_build_s = round(max(0.1, elapsed_s - plan_s), 3)

    manifest["status"] = "ready"
    manifest["kept_keys"] = clean_keep
    manifest["timing"] = {
        "plan_s": round(plan_s, 2),
        "flash_build_s": round(flash_build_s, 2),
        "total_s": round(elapsed_s, 2),
        "workers": num_workers,
        "total_agents": 1 + num_workers,
    }
    _atomic_write_json(manifest_path, manifest)

    emitter.set_phase(
        "done",
        f"Done · Kept {', '.join('@' + k for k in clean_keep[:3])} and regenerated {len(clean_targets)} cards in {elapsed_s:.1f}s",
    )

    exported_snapshot_str = None
    if export_snapshot is not None:
        s_out = grid_server.export_snapshot_html(out_dir, pathlib.Path(export_snapshot), live_url=live_url)
        exported_snapshot_str = str(s_out)

    return {
        "mode": "keep_and_regenerate",
        "generation": resolved_target_gen or None,
        "kept_keys": clean_keep,
        "regenerated_cells": clean_targets,
        "slots": list(manifest.get("generations", {}).get(str(resolved_target_gen), {}).get("slots") or []),
        "instruction": instruction,
        "backend": adapter.backend_label,
        "elapsed_s": elapsed_s,
        "exported_snapshot": exported_snapshot_str,
    }


def revise_single_cell(
    out_dir: pathlib.Path,
    cell_key: str,
    instruction: str,
    next_gen: bool = False,
    effort: str = "low",
    builder_effort: str = "",
    worker_model: str = "",
    export_snapshot: pathlib.Path | None = None,
    live_url: str = "",
    backend: GridBackendAdapter | None = None,
    model_override: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Revise a single cell in place or into the next generation (`1B -> 2B`)."""
    eff_cfg = resolve_effort_config(effort=effort, builder_effort=builder_effort)
    b_eff = eff_cfg["builder_effort"]
    out_dir = pathlib.Path(out_dir).resolve()
    src_key = cell_key.strip().upper()
    m = grid_server.CELL_KEY_RE.match(src_key)
    if not m:
        raise ValueError(f"Invalid cell key: {cell_key}")

    src_gen = int(m.group(1))
    letter = m.group(2)
    dst_key = f"{min(grid_server.MAX_GEN, src_gen + 1)}{letter}" if next_gen else src_key

    manifest_path = out_dir / "grid_manifest.json"
    manifest = grid_server._read_manifest(out_dir)
    kind, src_path = grid_server._locate_cell_source(out_dir, src_key, preferred_type=manifest.get("artifact_type"))
    if kind == "missing" or src_path is None:
        raise FileNotFoundError(f"Source cell {src_key} does not exist in {out_dir}")

    norm_type = "svg" if kind == "svg" else "html"
    ext = "svg" if norm_type == "svg" else "html"
    current_code = src_path.read_text(encoding="utf-8", errors="replace")

    manifest.setdefault("briefs", {})
    manifest.setdefault("revisions", {})
    manifest.setdefault("cell_times_s", {})
    manifest.setdefault("lineage_edges", [])

    src_brief = manifest["briefs"].get(src_key) or {}
    style_name = str(src_brief.get("name") or f"Variation {src_key}")

    adapter = resolve_backend_adapter(backend=backend, worker_model=worker_model)

    t0 = time.perf_counter()
    rev_emitter = _WorkerTelemetryEmitter(
        out_dir=out_dir,
        run_id=f"rev-{dst_key}-{int(time.time() * 1000)}",
        backend_label=adapter.backend_label,
        targets=[dst_key],
        mode="revise",
        cell_names={dst_key: style_name},
    )
    rev_emitter.set_phase("working", f"Updating 1 card (@{dst_key})")
    rev_emitter.update_worker(dst_key, "STREAMING", step=f"Revising {style_name}", force=True)
    try:
        updated_doc = adapter.revise_cell(
            cell_meta={
                "src_key": src_key,
                "dst_key": dst_key,
                "src_gen": src_gen,
                "name": style_name,
                "artifact_type": norm_type,
                "ext": ext,
                "current_code": current_code,
            },
            instruction=instruction,
            artifact_type=norm_type,
            effort=b_eff,
            workspace_dir=out_dir,
            on_progress=lambda step_txt: rev_emitter.update_worker(dst_key, "STREAMING", step=step_txt),
            model_override=model_override,
            attachments=attachments,
        )
        if not updated_doc:
            raise RuntimeError(f"Revision for {dst_key} returned empty output")

        target_file = out_dir / f"{dst_key}.{ext}"
        _atomic_write_text(target_file, updated_doc)
        elapsed_s = round(time.perf_counter() - t0, 3)

        if next_gen:
            lin = build_lineage_entry(src_key, dst_key, instruction)
            manifest["briefs"][dst_key] = {
                "name": f"{style_name} v{src_gen + 1}",
                "parent": src_key,
                "lineage": lin["lineage"],
                "instruction": instruction,
            }
            manifest["lineage_edges"].append(lin)
            manifest[f"gen_{src_gen + 1}_summary"] = f"from {src_key}"
        else:
            rev_num = int(manifest["revisions"].get(src_key) or 0) + 1
            manifest["revisions"][src_key] = rev_num
            cur_b = dict(manifest["briefs"].get(src_key) or {"name": style_name})
            cur_b["lineage"] = f"Rev {rev_num + 1} in place"
            cur_b["last_instruction"] = instruction
            manifest["briefs"][src_key] = cur_b

        manifest["last_revision"] = {
            "source": src_key,
            "target": dst_key,
            "instruction": instruction,
            "elapsed_s": elapsed_s,
        }
        _atomic_write_json(manifest_path, manifest)
        rev_emitter.update_worker(dst_key, "DONE", step="Updated", force=True)
        rev_emitter.set_phase("done", f"Done · Updated 1 card (@{dst_key}) in {elapsed_s:.1f}s")
    except Exception:
        rev_emitter.set_phase("error", f"Runner interrupted · failed updating @{dst_key}")
        raise
    finally:
        rev_emitter.close()
        adapter.close()

    exported_snapshot_str = None
    if export_snapshot is not None:
        s_out = grid_server.export_snapshot_html(out_dir, pathlib.Path(export_snapshot), live_url=live_url)
        exported_snapshot_str = str(s_out)

    return {
        "source_cell": src_key,
        "target_cell": dst_key,
        "next_gen": next_gen,
        "effort": b_eff,
        "instruction": instruction,
        "backend": adapter.backend_label,
        "elapsed_s": elapsed_s,
        "output_file": str(out_dir / f"{dst_key}.{ext}"),
        "exported_snapshot": exported_snapshot_str,
    }


def revise_cells_batch(
    out_dir: pathlib.Path,
    cell_keys: list[str],
    instruction: str,
    next_gen: bool = False,
    effort: str = "low",
    planner_effort: str = "",
    builder_effort: str = "",
    max_workers: int = 8,
    backend: GridBackendAdapter | None = None,
    run_id: str = "",
    export_snapshot: pathlib.Path | None = None,
    live_url: str = "",
    worker_model: str = "",
    model_override: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Revise 1..N tagged cells in parallel with Gemini Planner and live worker telemetry."""
    eff_cfg = resolve_effort_config(effort=effort, planner_effort=planner_effort, builder_effort=builder_effort)
    p_eff = eff_cfg["planner_effort"]
    b_eff = eff_cfg["builder_effort"]
    out_dir = pathlib.Path(out_dir).resolve()

    clean_keys: list[str] = []
    for raw_k in cell_keys:
        sk = str(raw_k or "").strip().lstrip("@").upper()
        if sk and sk not in clean_keys:
            if not grid_server.CELL_KEY_RE.match(sk):
                raise ValueError(f"Invalid cell key: {raw_k}")
            clean_keys.append(sk)
    if not clean_keys:
        raise ValueError("cell_keys must contain at least one valid cell ID")

    manifest_path = out_dir / "grid_manifest.json"
    manifest = grid_server._read_manifest(out_dir)
    manifest.setdefault("briefs", {})
    manifest.setdefault("revisions", {})
    manifest.setdefault("cell_times_s", {})
    manifest.setdefault("lineage_edges", [])
    topic = str(manifest.get("topic") or "Parallel Design Exploration")
    manifest_lock = threading.Lock()

    targets_meta: list[dict[str, Any]] = []
    for src_key in clean_keys:
        m = grid_server.CELL_KEY_RE.match(src_key)
        assert m is not None
        src_gen = int(m.group(1))
        letter = m.group(2)
        dst_key = f"{min(grid_server.MAX_GEN, src_gen + 1)}{letter}" if next_gen else src_key
        kind, src_path = grid_server._locate_cell_source(out_dir, src_key, preferred_type=manifest.get("artifact_type"))
        if kind == "missing" or src_path is None:
            raise FileNotFoundError(f"Source cell {src_key} does not exist in {out_dir}")
        norm_type = "svg" if kind == "svg" else "html"
        src_brief = manifest["briefs"].get(src_key) or {}
        style_name = str(src_brief.get("name") or f"Variation {src_key}")
        targets_meta.append(
            {
                "src_key": src_key,
                "dst_key": dst_key,
                "src_gen": src_gen,
                "name": style_name,
                "artifact_type": norm_type,
                "ext": "svg" if norm_type == "svg" else "html",
                "current_code": src_path.read_text(encoding="utf-8", errors="replace"),
            }
        )

    dst_keys = [t["dst_key"] for t in targets_meta]
    cell_names = {t["dst_key"]: t["name"] for t in targets_meta}
    tag_preview = ", ".join(f"@{k}" for k in dst_keys[:4])
    if len(dst_keys) > 4:
        tag_preview += f" +{len(dst_keys) - 4}"
    card_noun = "1 card" if len(dst_keys) == 1 else f"{len(dst_keys)} cards"

    adapter = resolve_backend_adapter(backend=backend, worker_model=worker_model)
    active_run_id = run_id or f"batch-{int(time.time() * 1000)}"
    emitter = _WorkerTelemetryEmitter(
        out_dir=out_dir,
        run_id=active_run_id,
        backend_label=adapter.backend_label,
        targets=dst_keys,
        mode="revise",
        cell_names=cell_names,
    )

    t0 = time.perf_counter()
    updated_cells: list[str] = []
    try:
        if len(targets_meta) >= 2:
            emitter.set_phase("planning", f"Gemini Planner: planning updates for {tag_preview}")
            planned_map = adapter.plan_revisions(
                topic=topic,
                targets=[{"src_key": t["src_key"], "name": t["name"]} for t in targets_meta],
                instruction=instruction,
                effort=p_eff,
                workspace_dir=out_dir,
            )
        else:
            planned_map = {targets_meta[0]["src_key"]: instruction}

        emitter.set_phase("working", f"Updating {card_noun} ({tag_preview})")

        def _run_one(t_meta: dict[str, Any]) -> str:
            sk = t_meta["src_key"]
            dk = t_meta["dst_key"]
            emitter.update_worker(dk, "STREAMING", step=f"Revising {t_meta['name']}", force=True)
            tailored = planned_map.get(sk, instruction)
            updated_doc = adapter.revise_cell(
                cell_meta=t_meta,
                instruction=tailored,
                artifact_type=t_meta["artifact_type"],
                effort=b_eff,
                workspace_dir=out_dir,
                on_progress=lambda step_txt: emitter.update_worker(dk, "STREAMING", step=step_txt),
                model_override=model_override,
                attachments=attachments,
            )
            out_file = out_dir / f"{dk}.{t_meta['ext']}"
            _atomic_write_text(out_file, updated_doc)
            cell_elapsed = round(time.perf_counter() - t0, 3)

            with manifest_lock:
                if next_gen:
                    lin = build_lineage_entry(sk, dk, instruction)
                    manifest["briefs"][dk] = {
                        "name": f"{t_meta['name']} v{t_meta['src_gen'] + 1}",
                        "parent": sk,
                        "lineage": lin["lineage"],
                        "instruction": instruction,
                    }
                    manifest["lineage_edges"].append(lin)
                    manifest[f"gen_{t_meta['src_gen'] + 1}_summary"] = f"from {tag_preview}"
                else:
                    rev_num = int(manifest["revisions"].get(sk) or 0) + 1
                    manifest["revisions"][sk] = rev_num
                    cur_b = dict(manifest["briefs"].get(sk) or {"name": t_meta["name"]})
                    cur_b["lineage"] = f"Rev {rev_num + 1} in place"
                    cur_b["last_instruction"] = instruction
                    manifest["briefs"][sk] = cur_b
                manifest["last_revision"] = {
                    "source": sk,
                    "target": dk,
                    "instruction": instruction,
                    "elapsed_s": cell_elapsed,
                }
                _atomic_write_json(manifest_path, manifest)

            emitter.update_worker(dk, "DONE", step="Updated", force=True)
            return dk

        worker_cap = max(1, min(int(max_workers), 8, len(targets_meta)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_cap) as pool:
            futs = [pool.submit(_run_one, tm) for tm in targets_meta]
            for fut in futs:
                updated_cells.append(fut.result())

        elapsed_s = round(time.perf_counter() - t0, 3)
        emitter.set_phase("done", f"Done · Updated {card_noun} ({tag_preview}) in {elapsed_s:.1f}s")
    except Exception as exc:
        emitter.set_phase("error", f"Runner interrupted · {str(exc)[:80]}")
        raise
    finally:
        emitter.close()
        adapter.close()

    exported_snapshot_str = None
    if export_snapshot is not None:
        s_out = grid_server.export_snapshot_html(out_dir, pathlib.Path(export_snapshot), live_url=live_url)
        exported_snapshot_str = str(s_out)

    return {
        "source_cells": clean_keys,
        "updated_cells": updated_cells,
        "next_gen": next_gen,
        "effort": {"planner": p_eff, "builder": b_eff},
        "instruction": instruction,
        "backend": adapter.backend_label,
        "elapsed_s": elapsed_s,
        "exported_snapshot": exported_snapshot_str,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Flash Design Grid parallel runner (1 Gemini Planner + 8 Flash)")
    parser.add_argument("topic", nargs="?", default="Specialty coffee bar with espresso flights and vinyl")
    parser.add_argument("--dir", required=True, help="Target Studio Sheet directory (e.g. ./workspace)")
    parser.add_argument("--count", type=int, default=16, help="Number of designs to generate (1..16, default: 16)")
    parser.add_argument(
        "--type",
        choices=["html", "svg", "logo"],
        default=None,
        help="Artifact type (html or svg; inherited on --keep/--revise when omitted)",
    )
    parser.add_argument("--gen", type=int, default=None, help="Generation number (default: 1 for new runs, latest for --keep)")
    parser.add_argument("--workers", type=int, default=8, help="Max parallel Flash workers (<=8, default: 8)")
    parser.add_argument(
        "--effort",
        choices=["low", "medium", "high"],
        default="low",
        help="Thinking effort level across planner and builders (default: low)",
    )
    parser.add_argument(
        "--planner-effort",
        choices=["low", "medium", "high"],
        default="",
        help="Optional thinking effort override for the Gemini Planner stage",
    )
    parser.add_argument(
        "--builder-effort",
        choices=["low", "medium", "high"],
        default="",
        help="Optional thinking effort override for the Flash builder stage",
    )
    parser.add_argument("--keep", default=None, help="Kept cell key(s) to preserve untouched while regenerating the rest (e.g. 1A,2B)")
    parser.add_argument("--revise", default=None, help="Cell key(s) to revise in place (e.g. 1B or 1C,1F)")
    parser.add_argument("--instruction", default="", help="Instruction for --keep or --revise")
    parser.add_argument("--next-gen", action="store_true", help="Write revision to next generation (e.g. 1B -> 2B)")
    parser.add_argument("--conversation-id", default="", help="Optional thread identifier")
    parser.add_argument("--export-snapshot", default="", help="Export self-contained standalone HTML snapshot")
    parser.add_argument("--live-url", default="", help="Live Studio Sheet URL for exported snapshot link")
    args = parser.parse_args(argv)

    def _parse_cli_cell_keys(raw: str, flag: str) -> list[str]:
        tokens = [k.strip() for k in raw.split(",") if k.strip()]
        if not tokens:
            parser.error(f"{flag} requires at least one valid cell key (for example 1A or 1A,2B)")
        keys: list[str] = []
        invalid: list[str] = []
        for tok in tokens:
            parsed = grid_server.parse_cell_key(tok)
            if parsed is None:
                invalid.append(tok)
            else:
                keys.append(f"{parsed[0]}{parsed[1]}")
        if invalid:
            parser.error(f"Invalid cell key for {flag}: {', '.join(invalid)} (expected 1A..99P)")
        return keys

    keep_keys = _parse_cli_cell_keys(args.keep, "--keep") if args.keep is not None else []
    rev_keys = _parse_cli_cell_keys(args.revise, "--revise") if args.revise is not None else []

    root_dir = pathlib.Path(args.dir).resolve()
    ws_root = (
        root_dir.parent.parent
        if (
            root_dir.parent.name == "projects"
            and grid_server.is_valid_project_id(root_dir.name)
            and (root_dir.parent.parent / "projects.json").is_file()
        )
        else root_dir
    )
    out_dir = grid_server.resolve_active_project_dir(root_dir)
    snap_path = pathlib.Path(args.export_snapshot) if args.export_snapshot else None

    if args.keep is not None:
        keep_manifest = grid_server._read_manifest(out_dir)
        manifest_art = str(keep_manifest.get("artifact_type") or "").strip().lower()
        if args.type is not None:
            eff_type = args.type
        elif manifest_art in ("svg", "logo", "logos", "html"):
            eff_type = manifest_art
        else:
            eff_type = grid_server._infer_project_artifact_type(out_dir, keep_manifest)
        state = grid_server.scan_workspace_state(out_dir, default_count=args.count)
        plan = grid_server.resolve_reply_plan(
            {
                "keep_keys": keep_keys,
                "mode": "keep_and_regenerate",
                "gen": args.gen,
                "count": args.count,
                "message": args.instruction or f"Keep {', '.join(keep_keys)} and generate more variations like them",
            },
            state,
            default_count=args.count,
        )
        if plan.get("mode") == "blocked":
            print(json.dumps({"ok": False, "mode": "blocked", "plan": plan}, indent=2), flush=True)
            return 2
        keep_res = regenerate_around_keepers(
            out_dir=out_dir,
            keep_keys=plan["keep"],
            target_keys=plan["targets"],
            instruction=plan["instruction"],
            artifact_type=eff_type,
            max_workers=args.workers,
            effort=args.effort,
            planner_effort=args.planner_effort,
            builder_effort=args.builder_effort,
            export_snapshot=snap_path,
            live_url=args.live_url,
            target_gen=plan.get("target_gen"),
            slots=plan.get("slots"),
            parent_gen=plan.get("parent_gen"),
        )
        print(json.dumps(keep_res, indent=2), flush=True)
        return 0

    if args.revise is not None:
        if not args.instruction:
            parser.error("--instruction is required when using --revise")
        if len(rev_keys) > 1:
            batch_res = revise_cells_batch(
                out_dir=out_dir,
                cell_keys=rev_keys,
                instruction=args.instruction,
                next_gen=args.next_gen,
                effort=args.effort,
                planner_effort=args.planner_effort,
                builder_effort=args.builder_effort,
                max_workers=args.workers,
                export_snapshot=snap_path,
                live_url=args.live_url,
            )
            print(json.dumps(batch_res, indent=2), flush=True)
            return 0
        rev_res = revise_single_cell(
            out_dir=out_dir,
            cell_key=rev_keys[0],
            instruction=args.instruction,
            next_gen=args.next_gen,
            effort=args.effort,
            builder_effort=args.builder_effort,
            export_snapshot=snap_path,
            live_url=args.live_url,
        )
        print(json.dumps(rev_res, indent=2), flush=True)
        return 0

    target_gen = int(args.gen or 1)
    if target_gen == 1:
        eff_type = args.type if args.type is not None else "html"
        if grid_server.is_project_populated(out_dir):
            norm_art = "svg" if eff_type in ("svg", "logo", "logos") else "html"
            _new_pid, out_dir = grid_server.create_project_in_workspace(
                ws_root,
                topic=args.topic,
                count=args.count,
                artifact_type=norm_art,
            )
    else:
        gen_manifest = grid_server._read_manifest(out_dir)
        manifest_art = str(gen_manifest.get("artifact_type") or "").strip().lower()
        if args.type is not None:
            eff_type = args.type
        elif manifest_art in ("svg", "logo", "logos", "html"):
            eff_type = manifest_art
        else:
            eff_type = grid_server._infer_project_artifact_type(out_dir, gen_manifest)

    grid_res = run_design_grid(
        topic=args.topic,
        out_dir=out_dir,
        count=args.count,
        artifact_type=eff_type,
        gen=target_gen,
        max_workers=args.workers,
        effort=args.effort,
        planner_effort=args.planner_effort,
        builder_effort=args.builder_effort,
        conversation_id=args.conversation_id,
        export_snapshot=snap_path,
        live_url=args.live_url,
    )
    print(json.dumps(grid_res, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
