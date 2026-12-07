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
"""Glowworm Newsroom — Virtual Writing Workshop session, telemetry, and HTML renderer.

Zero-dependency Python 3.12+ stdlib module that turns live repository telemetry
(Lifted Evidence Cuts, Stage 1 Trust Score, Stage 2 Blind Critic history, and
promoted Office Rules) into a self-contained sunlit 16-bit pixel-art inline UI
for Antigravity (<agent-embed>) or concise terminal summaries.
"""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import struct
import tempfile
from typing import Any, Dict, List, Optional, Tuple

from .analyzer import analyze_markdown
from .critic import CriticError, CriticHistory, compute_draft_sha256, critic_history_path, load_critic_history
from .cuts import (
    CutLedger,
    CutValidationError,
    _validate_article_id_format,
    evaluate_ledger,
    load_ledger,
    resolve_ledger_path,
    resolve_memory_dir,
    utc_now_iso,
)
from .office_rules import OfficeRulesError, OfficeRulesRegistry, load_office_rules


_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HQ_ASSET_PATH = _REPO_ROOT / "assets" / "glowworm_newsroom_hq.png"
NEWSROOM_SESSION_SCHEMA_VERSION = "1.0"
NEWSROOM_SESSION_FILENAME = ".newsroom_session.json"
DEFAULT_HTML_FILENAME = "newsroom_view.html"

STATION_NAMES: Dict[int, str] = {
    0: "HQ // GLOWWORM NEWSROOM",
    1: "01 // WIRE DESK",
    2: "02 // DRAFTING DESK",
    3: "03 // COPY DESK",
    4: "04 // BLIND CRITIC BOOTH",
    5: "05 // THE PRESS",
}

VALID_VOICES = ("executive", "technical", "blend")
VOICE_DISPLAY_LABELS: Dict[str, str] = {
    "executive": "Executive",
    "technical": "Technical",
    "blend": "50/50 Blend",
}
PACING_FLOORS: Dict[str, float] = {
    "executive": 0.28,
    "technical": 0.34,
    "blend": 0.31,
}
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class NewsroomError(ValueError):
    """Structured error raised on invalid Newsroom arguments, assets, or unsafe paths."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass
class NewsroomState:
    active: bool
    stepped_out: bool
    station: int
    station_name: str
    article_id: Optional[str]
    voice: str
    voice_display: str
    ledger_exists: bool
    cuts_count: int
    contested_cuts_count: int
    stale_cuts_count: int
    facts_display: str
    office_rules_count: int
    trust_score: Optional[int]
    trust_grade: Optional[str]
    trust_passed: Optional[bool]
    trust_display: str
    writing_score: Optional[int]
    writing_grade: Optional[str]
    writing_passed: Optional[bool]
    writing_display: str
    burstiness_cv: Optional[float]
    cv_display: str
    pacing_status: Optional[str]
    pacing_display: str
    word_count: Optional[int]
    issue_count: int
    critic_round: int
    critic_model: Optional[str]
    critic_display: str
    publish_ready: bool
    escalate_to_human: bool
    dispatch_note: str
    next_command: str
    entered_at: Optional[str]
    left_at: Optional[str]
    updated_at: str
    tech_chair_score: Optional[int] = None
    writing_chair_score: Optional[int] = None
    gdoc_url: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _validate_article_slug(article_id: str) -> str:
    try:
        _validate_article_id_format(article_id)
    except CutValidationError as exc:
        raise NewsroomError("INVALID_ARTICLE_ID", exc.message) from exc
    return article_id


def _validate_voice(voice: str) -> str:
    cleaned = str(voice or "executive").strip().lower()
    if cleaned not in VALID_VOICES:
        raise NewsroomError(
            "INVALID_VOICE",
            f"Invalid voice '{voice}'. Expected one of: {', '.join(VALID_VOICES)}.",
        )
    return cleaned


def _validate_station(station: Optional[int]) -> Optional[int]:
    if station is None:
        return None
    if isinstance(station, bool) or not isinstance(station, int) or station not in STATION_NAMES:
        raise NewsroomError("INVALID_STATION", f"Station must be an integer between 0 and 5 (got {station!r}).")
    return station


def classify_pacing(
    burstiness_cv: Optional[float],
    *,
    voice: str = "executive",
    stepped_out: bool = False,
) -> Tuple[Optional[str], str]:
    """Translate sentence-length Burstiness CV into a plain-English pacing status and compact label."""
    floor = PACING_FLOORS.get(voice, 0.28)
    if stepped_out:
        return None, "SAVED"
    if burstiness_cv is None:
        return None, f"AIM {floor:.2f}+"
    if burstiness_cv < floor:
        return "flat", f"FLAT {burstiness_cv:.2f}"
    if burstiness_cv >= floor + 0.12:
        return "great", f"GREAT {burstiness_cv:.2f}"
    return "good", f"GOOD {burstiness_cv:.2f}"


def _resolve_session_path(memory_dir: Optional[Path] = None) -> Path:
    """Resolve and strictly contain memory_dir/.newsroom_session.json (blocking symlinks and traversal)."""
    base_dir = resolve_memory_dir(memory_dir)
    target = base_dir / NEWSROOM_SESSION_FILENAME
    if target.is_symlink():
        raise NewsroomError(
            "UNSAFE_SESSION_PATH",
            "Refusing to read or write symlinked Newsroom session file.",
        )
    base_resolved = base_dir.resolve()
    target_resolved = target.resolve()
    if not target_resolved.is_relative_to(base_resolved) or target_resolved == base_resolved:
        raise NewsroomError(
            "UNSAFE_SESSION_PATH",
            "Resolved Newsroom session path escapes memory directory.",
        )
    return target


def _resolve_html_out_path(out_path: Optional[Path], memory_dir: Optional[Path] = None) -> Path:
    """Resolve and validate the HTML output path (blocking symlinks and default memory-dir escapes)."""
    if out_path is not None:
        target = Path(out_path)
        if target.is_symlink():
            raise NewsroomError("UNSAFE_OUT_PATH", "Refusing to write Newsroom HTML through a symlink.")
        return target
    base_dir = resolve_memory_dir(memory_dir)
    target = base_dir / DEFAULT_HTML_FILENAME
    if target.is_symlink():
        raise NewsroomError("UNSAFE_OUT_PATH", "Refusing to write default Newsroom HTML through a symlink.")
    base_resolved = base_dir.resolve()
    target_resolved = target.resolve()
    if not target_resolved.is_relative_to(base_resolved) or target_resolved == base_resolved:
        raise NewsroomError("UNSAFE_OUT_PATH", "Default Newsroom HTML path escapes memory directory.")
    return target


def _atomic_write_text(target: Path, content: str, *, prefix: str, suffix: str) -> Path:
    """Atomically write UTF-8 text via sibling temp file + fsync + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=prefix,
            suffix=suffix,
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError as exc:
        raise NewsroomError("FILE_WRITE_ERROR", f"Failed to write '{target.name}': {exc}") from exc
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return target


def _load_session(memory_dir: Optional[Path] = None) -> Dict[str, Any]:
    path = _resolve_session_path(memory_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NewsroomError("CORRUPT_SESSION", f"Failed to read Newsroom session file: {exc}") from exc
    if not isinstance(data, dict):
        raise NewsroomError("CORRUPT_SESSION", "Newsroom session JSON must be an object.")
    saved_article = data.get("article_id")
    if saved_article is not None:
        _validate_article_slug(str(saved_article))
    return data


def _save_session(session: Dict[str, Any], memory_dir: Optional[Path] = None) -> Path:
    path = _resolve_session_path(memory_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Re-validate after mkdir in case of race/symlink
    _resolve_session_path(memory_dir)
    serialized = json.dumps(session, indent=2, ensure_ascii=False) + "\n"
    return _atomic_write_text(path, serialized, prefix=".newsroom_session.", suffix=".tmp")


def load_hq_asset_base64(asset_path: Optional[Path] = None) -> str:
    """Validate and base64-encode the lossless pixel-art HQ PNG asset."""
    path = Path(asset_path) if asset_path is not None else DEFAULT_HQ_ASSET_PATH
    if not path.exists():
        raise NewsroomError("ASSET_NOT_FOUND", f"HQ pixel-art asset not found: {path.name}")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise NewsroomError("INVALID_ASSET", f"Failed to read HQ asset '{path.name}': {exc}") from exc
    if len(raw) < 33 or not raw.startswith(_PNG_SIGNATURE):
        raise NewsroomError("INVALID_ASSET", f"Asset '{path.name}' is not a valid PNG image.")
    chunk_len, chunk_type = struct.unpack_from(">I4s", raw, 8)
    if chunk_type != b"IHDR" or chunk_len != 13:
        raise NewsroomError("INVALID_ASSET", f"Asset '{path.name}' has an invalid PNG IHDR header.")
    return base64.b64encode(raw).decode("ascii")


def _safe_json_for_script(payload: Dict[str, Any]) -> str:
    """Serialize JSON safely for embedding inside <script type='application/json'> without HTML/script breakout."""
    raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _count_active_office_rules(
    *,
    office_rules_path: Optional[Path] = None,
    use_default_office_rules: bool = True,
) -> Tuple[Optional[OfficeRulesRegistry], int]:
    if not use_default_office_rules and office_rules_path is None:
        return None, 0
    try:
        reg = load_office_rules(path=office_rules_path)
    except OfficeRulesError as exc:
        raise NewsroomError(exc.code, exc.message) from exc
    active_count = sum(1 for rule in reg.rules if rule.status == "active")
    return reg, active_count


def _format_next_command(
    *,
    stepped_out: bool,
    station: int,
    article_id: Optional[str],
    voice: str,
) -> str:
    art_slug = article_id or "<article-id>"
    if stepped_out:
        return f"bin/glowworm newsroom enter --article {art_slug} --voice {voice}" if article_id else "bin/glowworm newsroom enter"
    if station == 0:
        return f"bin/glowworm cuts init {art_slug} --voice {voice}"
    if station == 1:
        return f"bin/glowworm lint <draft.md> --cuts {art_slug}"
    if station == 2:
        return f"bin/glowworm lint <draft.md> --cuts {art_slug}"
    if station == 3:
        return f"bin/glowworm critic packet <draft.md> --cuts {art_slug} --out /tmp/{art_slug}_packet.json --json"
    if station == 4:
        return f"bin/glowworm critic grade <draft.md> --cuts {art_slug} --verdict /tmp/{art_slug}_verdict.json --json"
    return f"bin/glowworm evolve survival --before <pre.md> --after <final.md> --cuts {art_slug} --json"


def _build_dispatch_note(
    *,
    stepped_out: bool,
    station: int,
    article_id: Optional[str],
    voice_display: str,
    cuts_count: int,
    contested_cuts_count: int,
    stale_cuts_count: int,
    trust_display: str,
    writing_display: str,
    issue_count: int,
    critic_round: int,
    publish_ready: bool,
    escalate_to_human: bool,
) -> str:
    if stepped_out:
        saved = f"Your notes for '{article_id}' are saved" if article_id else "Your newsroom notes are saved"
        return (
            f"Stepped back out onto the sunny sidewalk. {saved} — say "
            "'Load the Glowworm Newsroom' anytime to walk right back in."
        )
    if station == 0:
        return (
            f"Welcome to Glowworm Newsroom ({voice_display} voice)! "
            "Drop a document to update, pick your voice, and tell me whether to create a new Glowworm tab in your Google Doc."
        )
    if station == 1:
        fact_word = "fact" if cuts_count == 1 else "facts"
        conflicts = contested_cuts_count + stale_cuts_count
        conflict_word = "conflict" if conflicts == 1 else "conflicts"
        if conflicts and cuts_count > 0:
            summary = f"{cuts_count} saved {fact_word} from your sources, plus {conflicts} {conflict_word} to resolve before drafting."
        elif conflicts:
            summary = f"{conflicts} fact {conflict_word} to resolve before drafting."
        else:
            summary = f"{cuts_count} saved {fact_word} from your sources."
        return (
            f"Wire Desk ready for '{article_id}': {summary} "
            "Run a Trust check once your first draft is ready."
        )
    if station == 2:
        return (
            f"Drafting Desk ({voice_display} voice) — Trust is {trust_display} with {issue_count} item(s) "
            "to clear before sending to the Copy Desk."
        )
    if station == 3:
        return (
            f"Trust passed at {trust_display} ({voice_display} voice). "
            "Ready for an independent Blind Critic review."
        )
    if station == 4:
        if escalate_to_human:
            return (
                f"Round {critic_round} scored {writing_display} (needs 87 / B+ under {voice_display} voice). "
                "Paused for your call — revise the remaining notes, switch voice, or publish as-is."
            )
        return (
            f"Round {critic_round} scored {writing_display} ({voice_display} voice). "
            "Revise the flagged notes, re-verify Trust, and send the next draft for review."
        )
    return (
        f"Ready to publish! Trust ({trust_display}) and Writing ({writing_display}) both cleared B+ "
        f"after {critic_round} review round(s)."
        if publish_ready
        else "Press desk ready — confirm both Trust (B+) and Writing (B+) pass before publishing."
    )


def collect_newsroom_state(
    *,
    article_id: Optional[str] = None,
    draft_path: Optional[Path] = None,
    voice: Optional[str] = None,
    station: Optional[int] = None,
    fresh: bool = False,
    gdoc_url: Optional[str] = None,
    memory_dir: Optional[Path] = None,
    office_rules_path: Optional[Path] = None,
    use_default_office_rules: bool = True,
    active_override: Optional[bool] = None,
    stepped_out_override: Optional[bool] = None,
) -> NewsroomState:
    """Gather deterministic, read-only Glowworm Newsroom telemetry from local ledgers, critic history, and draft."""
    if fresh and article_id is not None:
        raise NewsroomError("CONFLICTING_ARGS", "Cannot combine --fresh with --article.")

    if fresh:
        _resolve_session_path(memory_dir)
        session: Dict[str, Any] = {}
    else:
        session = _load_session(memory_dir=memory_dir)

    resolved_article = None if fresh else (article_id if article_id is not None else session.get("article_id"))
    if resolved_article is not None:
        resolved_article = _validate_article_slug(str(resolved_article))

    resolved_station_override = _validate_station(station)

    office_reg, office_rules_count = _count_active_office_rules(
        office_rules_path=office_rules_path,
        use_default_office_rules=use_default_office_rules,
    )

    ledger: Optional[CutLedger] = None
    ledger_exists = False
    cuts_count = 0
    contested_cuts_count = 0
    stale_cuts_count = 0

    if resolved_article is not None:
        try:
            ledger_path = resolve_ledger_path(resolved_article, memory_dir=memory_dir)
            if ledger_path.exists():
                ledger = load_ledger(resolved_article, memory_dir=memory_dir)
                ledger_exists = True
                report = evaluate_ledger(ledger)
                cuts_count = len(report.binding) + len(report.advisory)
                contested_cuts_count = len(report.contested)
                stale_cuts_count = len(report.stale)
        except CutValidationError as exc:
            raise NewsroomError(exc.code, exc.message) from exc

    # Resolve voice priority: explicit arg -> ledger base_voice -> saved session -> default 'executive'
    if voice is not None:
        resolved_voice = _validate_voice(voice)
    elif ledger is not None and ledger.base_voice.voice in VALID_VOICES:
        resolved_voice = ledger.base_voice.voice
    elif isinstance(session.get("voice"), str) and session["voice"] in VALID_VOICES:
        resolved_voice = session["voice"]
    else:
        resolved_voice = "executive"

    # Optional Stage 1 deterministic draft analysis (never exposes raw draft text or host path)
    trust_score: Optional[int] = None
    trust_grade: Optional[str] = None
    trust_passed: Optional[bool] = None
    burstiness_cv: Optional[float] = None
    word_count: Optional[int] = None
    issue_count = 0
    draft_sha256: Optional[str] = None

    if draft_path is not None:
        dp = Path(draft_path)
        if not dp.exists():
            raise NewsroomError("FILE_NOT_FOUND", f"Draft file not found: {dp.name}")
        try:
            draft_text = dp.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise NewsroomError("FILE_READ_ERROR", f"Failed to read draft '{dp.name}': {exc}") from exc
        draft_sha256 = compute_draft_sha256(draft_text)
        try:
            analysis = analyze_markdown(
                draft_text,
                voice=resolved_voice,
                ledger=ledger,
                office_rules=office_reg,
                use_default_office_rules=use_default_office_rules,
            )
        except (CutValidationError, OfficeRulesError, ValueError) as exc:
            raise NewsroomError(getattr(exc, "code", "ANALYSIS_ERROR"), getattr(exc, "message", str(exc))) from exc
        trust_score = analysis.trust_score.score
        trust_grade = analysis.trust_score.grade
        trust_passed = analysis.passed
        burstiness_cv = round(float(analysis.metrics.sentence_length_cv), 2)
        word_count = analysis.metrics.total_words
        issue_count = len(analysis.issues)

    # Optional Stage 2 Blind Critic round history
    critic_round = 0
    critic_model: Optional[str] = None
    writing_score: Optional[int] = None
    writing_grade: Optional[str] = None
    writing_passed: Optional[bool] = None
    tech_chair_score: Optional[int] = None
    writing_chair_score: Optional[int] = None
    publish_ready = False
    escalate_to_human = False
    critic_matches_live_draft = True

    if resolved_article is not None:
        try:
            cpath = critic_history_path(resolved_article, memory_dir=memory_dir)
            if cpath.exists():
                history: CriticHistory = load_critic_history(resolved_article, memory_dir=memory_dir)
                if history.rounds:
                    latest = history.rounds[-1]
                    critic_round = latest.iteration
                    critic_model = latest.critic_model
                    ws = latest.writing_score or {}
                    ws_score = ws.get("score")
                    if isinstance(ws_score, int) and not isinstance(ws_score, bool):
                        writing_score = ws_score
                    if isinstance(ws.get("grade"), str):
                        writing_grade = ws["grade"]
                    if isinstance(ws.get("passed"), bool):
                        writing_passed = ws["passed"]
                    if isinstance(latest.tech_chair_score, int) and not isinstance(latest.tech_chair_score, bool):
                        tech_chair_score = latest.tech_chair_score
                    if isinstance(latest.writing_chair_score, int) and not isinstance(latest.writing_chair_score, bool):
                        writing_chair_score = latest.writing_chair_score
                    # Pull Trust Score from latest critic round if no live --draft was passed
                    if trust_score is None:
                        ts = latest.trust_score or {}
                        ts_score = ts.get("score")
                        if isinstance(ts_score, int) and not isinstance(ts_score, bool):
                            trust_score = ts_score
                        if isinstance(ts.get("grade"), str):
                            trust_grade = ts["grade"]
                        if isinstance(ts.get("passed"), bool):
                            trust_passed = ts["passed"]
                    if draft_sha256 is not None and latest.draft_sha256 != draft_sha256:
                        critic_matches_live_draft = False
                    publish_ready = bool(latest.publish_ready) and critic_matches_live_draft and (trust_passed is not False)
                    escalate_to_human = bool(latest.escalate_to_human) and critic_matches_live_draft
        except CriticError as exc:
            raise NewsroomError(exc.code, exc.message) from exc

    active = bool(session.get("active", False)) if active_override is None else active_override
    stepped_out = bool(session.get("stepped_out", False)) if stepped_out_override is None else stepped_out_override

    # Determine Newsroom station (0..5)
    # Live failing draft always returns to Drafting Desk (2); a live edited passing draft
    # whose SHA differs from prior critic rounds returns to Copy Desk (3) for fresh grading.
    if stepped_out:
        computed_station = 0
    elif resolved_station_override is not None:
        computed_station = resolved_station_override
    elif draft_path is not None and trust_passed is False:
        computed_station = 2
    elif draft_path is not None and not critic_matches_live_draft:
        computed_station = 3
    elif publish_ready:
        computed_station = 5
    elif critic_round > 0:
        computed_station = 4
    elif draft_path is not None and trust_passed:
        computed_station = 3
    elif draft_path is not None:
        computed_station = 2
    elif ledger_exists:
        computed_station = 1
    else:
        computed_station = 0

    writing_is_stale = draft_path is not None and critic_round > 0 and not critic_matches_live_draft
    if writing_is_stale:
        writing_passed = None
        tech_chair_score = None
        writing_chair_score = None

    voice_display = VOICE_DISPLAY_LABELS.get(resolved_voice, resolved_voice.title())
    conflicts_count = contested_cuts_count + stale_cuts_count
    if conflicts_count > 0:
        facts_display = f"{conflicts_count} conflict" if conflicts_count == 1 else f"{conflicts_count} conflicts"
    else:
        facts_display = f"{cuts_count} saved"

    trust_display = (
        f"{trust_score} / {trust_grade}"
        if trust_score is not None and trust_grade
        else ("Saved" if stepped_out else "Ready")
    )
    writing_display = (
        "Stale"
        if writing_is_stale
        else (
            f"{writing_score} / {writing_grade}"
            if writing_score is not None and writing_grade
            else ("Saved" if stepped_out else ("Pending" if computed_station in (1, 2, 3) else "Standby"))
        )
    )
    pacing_floor = PACING_FLOORS.get(resolved_voice, 0.28)
    cv_display = f"{burstiness_cv:.2f}" if burstiness_cv is not None else f"{pacing_floor:.2f}+"
    pacing_status, pacing_display = classify_pacing(
        burstiness_cv,
        voice=resolved_voice,
        stepped_out=stepped_out,
    )

    if stepped_out:
        critic_display = "Paused"
    elif draft_path is not None and trust_passed is False:
        critic_display = "Fix Trust"
    elif draft_path is not None and critic_round > 0 and not critic_matches_live_draft:
        critic_display = "Re-check"
    elif publish_ready:
        critic_display = "Approved"
    elif escalate_to_human:
        critic_display = "Needs You"
    elif critic_round > 0:
        critic_display = f"Round {critic_round}"
    elif computed_station == 3:
        critic_display = "Next Up"
    else:
        critic_display = "Not Started"

    dispatch_note = _build_dispatch_note(
        stepped_out=stepped_out,
        station=computed_station,
        article_id=resolved_article,
        voice_display=voice_display,
        cuts_count=cuts_count,
        contested_cuts_count=contested_cuts_count,
        stale_cuts_count=stale_cuts_count,
        trust_display=trust_display,
        writing_display=writing_display,
        issue_count=issue_count,
        critic_round=critic_round,
        publish_ready=publish_ready,
        escalate_to_human=escalate_to_human,
    )
    next_command = _format_next_command(
        stepped_out=stepped_out,
        station=computed_station,
        article_id=resolved_article,
        voice=resolved_voice,
    )

    return NewsroomState(
        active=active,
        stepped_out=stepped_out,
        station=computed_station,
        station_name=STATION_NAMES[computed_station],
        article_id=resolved_article,
        voice=resolved_voice,
        voice_display=voice_display,
        ledger_exists=ledger_exists,
        cuts_count=cuts_count,
        contested_cuts_count=contested_cuts_count,
        stale_cuts_count=stale_cuts_count,
        facts_display=facts_display,
        office_rules_count=office_rules_count,
        trust_score=trust_score,
        trust_grade=trust_grade,
        trust_passed=trust_passed,
        trust_display=trust_display,
        writing_score=writing_score,
        writing_grade=writing_grade,
        writing_passed=writing_passed,
        writing_display=writing_display,
        burstiness_cv=burstiness_cv,
        cv_display=cv_display,
        pacing_status=pacing_status,
        pacing_display=pacing_display,
        word_count=word_count,
        issue_count=issue_count,
        critic_round=critic_round,
        critic_model=critic_model,
        critic_display=critic_display,
        publish_ready=publish_ready,
        escalate_to_human=escalate_to_human,
        dispatch_note=dispatch_note,
        next_command=next_command,
        entered_at=session.get("entered_at"),
        left_at=session.get("left_at"),
        updated_at=utc_now_iso(),
        tech_chair_score=tech_chair_score,
        writing_chair_score=writing_chair_score,
        gdoc_url=gdoc_url,
    )


def render_newsroom_html(state: NewsroomState, *, asset_path: Optional[Path] = None) -> str:
    """Render a self-contained, XSS-hardened sunlit 16-bit pixel-art Newsroom widget for Antigravity <agent-embed>.

    Security note:
    - Static self-contained HTML intended for Antigravity's sandboxed <agent-embed> iframe.
    - Uses zero cookies, zero localStorage/sessionStorage, zero server calls, and zero unsafe DOM sinks.
    - Dynamic state is injected solely as escaped JSON inside <script id='newsroom-state' type='application/json'>
      and rendered strictly via textContent/setAttribute.
    - TODO(security): Content-Security-Policy and X-Frame-Options HTTP headers are governed by the host
      <agent-embed> sandbox rather than this static file; Tailwind CSS uses Antigravity's allowlisted first-party
      runtime (https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js) with inline fallback CSS.
    """
    hq_b64 = load_hq_asset_base64(asset_path=asset_path)
    state_json = _safe_json_for_script(state.to_dict())

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Glowworm Newsroom</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
  <style>
    /* Baseline offline fallback layout, WCAG AA theme tokens & crisp pixel-art scaling */
    :root {{
      --gw-fail: var(--destructive, var(--error, #b83227));
      --gw-warn: var(--warning, #9a5204);
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --gw-fail: var(--destructive, var(--error, #f87171));
        --gw-warn: var(--warning, #fbbf24);
      }}
    }}
    body {{
      margin: 0;
      padding: 0;
      background: transparent;
      color: var(--foreground, #1f1a17);
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }}
    .pixel-art {{
      image-rendering: pixelated;
      image-rendering: crisp-edges;
    }}
    button:focus-visible, input:focus-visible {{
      outline: 2px solid #b84a30;
      outline-offset: 1px;
    }}
    .intake-seg[aria-checked="true"] {{
      background-color: #d96c40;
      border-color: #b84a30;
      color: #fffaf0;
      font-weight: 700;
    }}
    .intake-seg[aria-checked="false"] {{
      background-color: var(--card);
      border-color: var(--card-border);
      color: var(--foreground);
    }}
    .intake-drop-active {{
      border-color: #d96c40 !important;
      background-color: rgba(217, 108, 64, 0.10) !important;
    }}
    @keyframes blinkBlock {{
      0%, 49% {{ opacity: 1; }}
      50%, 100% {{ opacity: 0; }}
    }}
    .cursor-blink {{
      display: inline-block;
      width: 7px;
      height: 11px;
      vertical-align: -1px;
      background: #d97045;
      animation: blinkBlock 1s steps(1) infinite;
    }}
    @media (prefers-reduced-motion: reduce) {{
      .cursor-blink {{
        animation: none;
        opacity: 0.85;
      }}
    }}
  </style>
</head>
<body class="bg-transparent text-[var(--foreground)] antialiased p-0 m-0 font-mono select-none">
  <div class="py-1.5 space-y-2 max-w-[520px] mx-auto">
    <!-- Sunlit Newsroom Masthead -->
    <div class="flex flex-wrap items-center justify-between gap-2 pb-1.5 border-b border-[var(--card-border)] text-xs">
      <div class="flex items-center gap-2 min-w-0">
        <span class="inline-block w-2.5 h-2.5 rounded-sm bg-[#f5cb73] border border-[#b84a30] shrink-0" aria-hidden="true"></span>
        <span class="font-bold tracking-wider uppercase text-[var(--foreground)]">GLOWWORM NEWSROOM</span>
        <span id="articleBadge" class="text-[var(--muted-foreground)] truncate hidden sm:inline">VIRTUAL WORKSHOP</span>
      </div>
      <div class="flex items-center gap-1.5">
        <button id="voiceBtn" type="button"
          class="px-2 py-0.5 text-xs rounded border border-[var(--card-border)] bg-[var(--card)] text-[var(--foreground)] hover:border-[var(--primary)] transition cursor-pointer"
          aria-label="Switch grading voice profile">
          SWITCH VOICE
        </button>
        <button id="doorBtn" type="button"
          class="px-2 py-0.5 text-xs rounded border border-[var(--card-border)] bg-[var(--card)] text-[var(--muted-foreground)] hover:border-[#b84a30] hover:text-[#d97045] transition cursor-pointer"
          aria-label="Enter or leave Glowworm Newsroom">
          ENTER HQ
        </button>
      </div>
    </div>

    <!-- Sunlit 16-Bit Pixel-Art Viewport (uncropped 16:9 native 320x180 ratio) -->
    <div class="relative aspect-[16/9] w-full rounded-md overflow-hidden border-2 border-[#c2833c] bg-[#42a8e6] shadow-sm">
      <img id="hqImg" alt="Glowworm Newsroom Headquarters sunlit pixel art exterior"
        src="data:image/png;base64,{hq_b64}"
        class="pixel-art block w-full h-full object-contain" />
      <canvas id="scene" width="240" height="84" aria-hidden="true"
        class="pixel-art absolute inset-0 w-full h-full pointer-events-none"></canvas>

      <div class="pointer-events-none absolute top-1.5 left-2 px-2 py-0.5 text-xs font-bold tracking-wider border border-[#b84a30] text-[#59261b] shadow-sm"
        style="background-color: rgba(252, 246, 227, 0.94);">
        <span id="roomTag">HQ // GLOWWORM NEWSROOM</span>
      </div>
      <div class="pointer-events-none absolute top-1.5 right-2 px-2 py-0.5 text-xs font-bold tracking-wider border border-[#f5cb73] text-[#fff7d1] shadow-sm"
        style="background-color: rgba(30, 92, 74, 0.95);">
        <span id="statusStamp">DOORS OPEN</span>
      </div>
    </div>

    <!-- Compact Live Newsroom Scorecard (2 Graded Publish Gates + Voice, Facts & Review Status) -->
    <div class="grid grid-cols-5 gap-1.5 text-xs" aria-label="Newsroom publish grades and article status">
      <div id="trustTile" class="px-2 py-1 rounded border border-[var(--card-border)] border-l-2 border-l-[#c2833c] bg-[var(--card)]"
        title="Stage 1 automated Trust grade (needs 87 / B+ or higher to publish)">
        <div class="text-[var(--muted-foreground)] uppercase tracking-wide" style="font-size:10px">Trust (B+)</div>
        <div id="mTrust" class="font-bold tabular-nums text-[var(--foreground)]">Ready</div>
      </div>
      <div id="writingTile" class="px-2 py-1 rounded border border-[var(--card-border)] border-l-2 border-l-[#c2833c] bg-[var(--card)]"
        title="Stage 2 independent Writing grade (needs 87 / B+ or higher to publish)">
        <div class="text-[var(--muted-foreground)] uppercase tracking-wide" style="font-size:10px">Writing (B+)</div>
        <div id="mWriting" class="font-bold tabular-nums text-[var(--foreground)]">Standby</div>
      </div>
      <div id="voiceTile" class="px-2 py-1 rounded border border-[var(--card-border)] bg-[var(--card)]"
        title="Writing voice and style rubric used to grade this article">
        <div class="text-[var(--muted-foreground)] uppercase tracking-wide" style="font-size:10px">Voice</div>
        <div id="mVoice" class="font-bold text-[var(--primary)]">Executive</div>
      </div>
      <div id="factsTile" class="px-2 py-1 rounded border border-[var(--card-border)] bg-[var(--card)]"
        title="Verified facts, quotes, and rules saved from your source docs">
        <div class="text-[var(--muted-foreground)] uppercase tracking-wide" style="font-size:10px">Facts</div>
        <div id="mFacts" class="font-bold tabular-nums text-[var(--foreground)]">0 saved</div>
      </div>
      <div id="reviewTile" class="px-2 py-1 rounded border border-[var(--card-border)] bg-[var(--card)]"
        title="Current independent editorial review status">
        <div class="text-[var(--muted-foreground)] uppercase tracking-wide" style="font-size:10px">Review</div>
        <div id="mReview" class="font-bold text-[var(--foreground)]">Not Started</div>
      </div>
    </div>

    <!-- Warm Newsprint Dispatch Strip -->
    <div class="px-2.5 py-1.5 rounded border border-[#c99b56]/70 bg-[#fcf6e3] text-[#2b1e16] text-xs leading-snug min-h-[44px]" aria-live="polite">
      <span class="text-[#b84a30] font-bold" id="dispatchSpeaker">FRONT STEPS&gt;</span>
      <span id="dispatchText"></span><span class="cursor-blink ml-0.5" aria-hidden="true"></span>
    </div>

    <!-- Accessible Station Navigation & Desk Action Bar -->
    <div class="flex flex-wrap items-center justify-between gap-1.5 text-xs">
      <div class="flex flex-wrap items-center gap-1" id="stationBar" role="tablist" aria-label="Newsroom stations">
        <button data-station="0" type="button" role="tab" aria-selected="true" class="station-btn px-2 py-1 rounded border cursor-pointer transition">HQ</button>
        <button data-station="1" type="button" role="tab" aria-selected="false" class="station-btn px-2 py-1 rounded border cursor-pointer transition">1. Wire</button>
        <button data-station="2" type="button" role="tab" aria-selected="false" class="station-btn px-2 py-1 rounded border cursor-pointer transition">2. Draft</button>
        <button data-station="3" type="button" role="tab" aria-selected="false" class="station-btn px-2 py-1 rounded border cursor-pointer transition">3. Copy Desk</button>
        <button data-station="4" type="button" role="tab" aria-selected="false" class="station-btn px-2 py-1 rounded border cursor-pointer transition">4. Blind Critic</button>
        <button data-station="5" type="button" role="tab" aria-selected="false" class="station-btn px-2 py-1 rounded border cursor-pointer transition">5. Press</button>
      </div>
      <button id="actionBtn" type="button"
        class="px-2.5 py-1 rounded font-bold border border-[#b84a30] bg-[#d96c40] text-[#fff8e6] hover:bg-[#c25830] transition cursor-pointer">
        &gt; ENTER NEWSROOM
      </button>
    </div>

    <!-- Compact 3-Field Copy-to-Chat Intake Panel (standalone fallback when MCP App is unavailable) -->
    <div id="intakePanel" class="hidden pt-2 border-t border-[var(--card-border)] space-y-2 text-xs select-text font-sans">
      <div class="space-y-1">
        <div class="flex items-center justify-between gap-2">
          <label for="intakeDocInput" class="font-semibold text-[var(--foreground)]">1. Document to update</label>
          <button id="intakeBrowseBtn" type="button"
            class="px-2 py-0.5 text-xs rounded border border-[var(--card-border)] bg-[var(--card)] text-[var(--foreground)] hover:border-[#d96c40] transition cursor-pointer">
            Browse file
          </button>
        </div>
        <div id="intakeDropZone" class="rounded border border-dashed border-[var(--card-border)] bg-[var(--card)] p-2 space-y-1 transition">
          <input id="intakeFilePicker" type="file" accept=".md,.txt,.docx,.pdf,.html" class="hidden" />
          <div id="intakeFilePill" class="hidden items-center justify-between gap-2 px-2 py-1 rounded bg-[var(--background)] border border-[#c2833c]/60">
            <span id="intakeFileLabel" class="truncate font-medium text-[var(--foreground)]"></span>
            <button id="intakeClearFileBtn" type="button"
              class="px-1.5 py-0.5 text-xs rounded border border-[var(--card-border)] text-[var(--muted-foreground)] hover:text-[var(--foreground)] cursor-pointer shrink-0">
              Remove
            </button>
          </div>
          <input id="intakeDocInput" type="text" autocomplete="off"
            placeholder="Drag a file here, or paste a Google Doc URL or draft text..."
            class="w-full px-2 py-1 text-xs rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)] placeholder:text-[var(--placeholder)]" />
        </div>
      </div>

      <div class="grid grid-cols-1 sm:grid-cols-12 gap-2">
        <fieldset class="sm:col-span-7 space-y-1">
          <legend class="font-semibold text-[var(--foreground)]">2. Writing voice</legend>
          <div id="intakeVoiceGroup" role="radiogroup" aria-label="Writing voice" class="grid grid-cols-3 gap-1">
            <button type="button" role="radio" aria-checked="true" data-voice="executive" class="intake-seg px-2 py-1 text-xs rounded border cursor-pointer transition">Executive</button>
            <button type="button" role="radio" aria-checked="false" data-voice="technical" class="intake-seg px-2 py-1 text-xs rounded border cursor-pointer transition">Technical</button>
            <button type="button" role="radio" aria-checked="false" data-voice="blend" class="intake-seg px-2 py-1 text-xs rounded border cursor-pointer transition">50/50 Blend</button>
          </div>
        </fieldset>
        <fieldset class="sm:col-span-5 space-y-1">
          <legend class="font-semibold text-[var(--foreground)]">3. New Glowworm tab?</legend>
          <div id="intakeTabGroup" role="radiogroup" aria-label="Create a new Glowworm tab" class="grid grid-cols-2 gap-1">
            <button type="button" role="radio" aria-checked="true" data-tab="yes" class="intake-seg px-2 py-1 text-xs rounded border cursor-pointer transition">Yes</button>
            <button type="button" role="radio" aria-checked="false" data-tab="no" class="intake-seg px-2 py-1 text-xs rounded border cursor-pointer transition">No</button>
          </div>
        </fieldset>
      </div>

      <div class="flex items-center justify-end gap-2 pt-1">
        <span id="intakeStatus" class="hidden mr-auto text-[var(--gw-fail)] font-semibold" role="alert"></span>
        <button id="intakeCopyBtn" type="button"
          class="px-2.5 py-1 rounded font-mono font-bold border border-[#b84a30] bg-[#d96c40] text-[#fff8e6] hover:bg-[#c25830] transition cursor-pointer shrink-0">
          Copy for Chat
        </button>
      </div>
    </div>
  </div>

  <script id="newsroom-state" type="application/json">{state_json}</script>
  <script>
    (function () {{
      'use strict';
      const initialState = JSON.parse(document.getElementById('newsroom-state').textContent || '{{}}');
      const hqImg = document.getElementById('hqImg');
      const canvas = document.getElementById('scene');
      const ctx = canvas.getContext('2d');
      ctx.imageSmoothingEnabled = false;

      const W = 240;
      const H = 84;
      const reducedMotionQuery = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)');
      let prefersReducedMotion = Boolean(reducedMotionQuery && reducedMotionQuery.matches);

      const VOICES = [
        {{ id: 'executive', label: 'Executive', floor: 0.28, target: '7-Beat executive launch style · 10–45% bullets' }},
        {{ id: 'technical', label: 'Technical', floor: 0.34, target: 'Prose-first engineering guide · 0–45% bullets' }},
        {{ id: 'blend', label: '50/50 Blend', floor: 0.31, target: 'Hybrid Executive + Technical style' }}
      ];

      const artSlug = initialState.article_id || '<article-id>';
      function stationCommand(stationIdx) {{
        const voiceId = VOICES[voiceIdx] ? VOICES[voiceIdx].id : 'executive';
        if (stationIdx === initialStation && initialState.next_command) return initialState.next_command;
        if (stationIdx === 1) return 'bin/glowworm cuts init ' + artSlug + ' --voice ' + voiceId;
        if (stationIdx === 2) return 'bin/glowworm lint <draft.md> --cuts ' + artSlug;
        if (stationIdx === 3) return 'bin/glowworm critic packet <draft.md> --cuts ' + artSlug + ' --out /tmp/' + artSlug + '_packet.json --json';
        if (stationIdx === 4) return 'bin/glowworm critic grade <draft.md> --cuts ' + artSlug + ' --verdict /tmp/' + artSlug + '_verdict.json --json';
        return 'bin/glowworm evolve survival --before <pre.md> --after <final.md> --cuts ' + artSlug + ' --json';
      }}

      const STATIONS = [
        {{
          tag: 'HQ // GLOWWORM NEWSROOM',
          stamp: 'DOORS OPEN',
          speaker: 'FRONT STEPS>',
          actionLabel: '> ENTER NEWSROOM',
          msg: 'Welcome to Glowworm Newsroom! Drop a document to update, pick your voice, and tell me whether to create a new Glowworm tab in your Google Doc.',
          leftMsg: 'Stepped back out onto the sunny sidewalk. Your notes are saved — say "Load the Glowworm Newsroom" anytime to walk right back in.'
        }},
        {{
          tag: '01 // WIRE DESK',
          stamp: 'INTAKE OPEN',
          speaker: 'WIRE DESK>',
          actionLabel: '> NEXT COMMAND',
          msg: 'Drop your Google Doc or notes on the wire — every metric, qualifier, and quote gets saved verbatim so nothing drifts during drafting.',
          actionPrefix: 'Wire command: '
        }},
        {{
          tag: '02 // DRAFTING DESK',
          stamp: 'DRAFTING',
          speaker: 'DRAFTING DESK>',
          actionLabel: '> CHECK CADENCE',
          msg: 'Sunlit corner desk is yours. Mix crisp short claims with technical detail — leave the metronome cadence outside.',
          actionPrefix: 'Desk command: '
        }},
        {{
          tag: '03 // COPY DESK',
          stamp: 'B+ TRUST CHECK',
          speaker: 'COPY DESK>',
          actionLabel: '> PACKET STEP',
          msg: 'Green visor on. Deterministic verification checks privacy leaks, bias, AI tics, qualifiers, and sentence pacing.',
          actionPrefix: 'Copy desk command: '
        }},
        {{
          tag: '04 // BLIND CRITIC BOOTH',
          stamp: 'SEALED PACKET',
          speaker: 'CRITIC BOOTH>',
          actionLabel: '> GRADE STEP',
          msg: 'No drafting history crosses the frosted glass. A clean, blind copy slides through the brass slot to your chosen reviewer.',
          actionPrefix: 'Critic command: '
        }},
        {{
          tag: '05 // THE PRESS',
          stamp: initialState.publish_ready ? 'READY FOR PRINT' : 'PRESS CHECK',
          speaker: 'CITY EDITOR>',
          actionLabel: '> PUBLISH STEP',
          msg: 'Both B+ Trust and B+ Writing cleared. Comment anchors and default Google Docs styles stay intact when rolling the press.',
          actionPrefix: 'Post-publish step: '
        }}
      ];

      let currentStation = typeof initialState.station === 'number' ? initialState.station : 0;
      let steppedOut = Boolean(initialState.stepped_out);
      let voiceIdx = Math.max(0, VOICES.findIndex((v) => v.id === initialState.voice));
      const cutsCount = typeof initialState.cuts_count === 'number' ? initialState.cuts_count : 0;
      const initialStation = currentStation;
      let frame = 0;
      let actionAnim = 0;
      let typingTimer = null;

      function px(x, y, w, h, color) {{
        ctx.fillStyle = color;
        ctx.fillRect(Math.round(x), Math.round(y), Math.round(w), Math.round(h));
      }}

      const C = {{
        sky: '#47b5eb',
        cloudHi: '#fff8d6',
        cloudSh: '#b8e0d2',
        skyline: '#89b3d1',
        wall: '#f5e6c8',
        wallSh: '#e2cea7',
        brick: '#d4633b',
        brickHi: '#e6844e',
        brickSh: '#9c3a26',
        stone: '#f5cb73',
        stoneSh: '#cf9642',
        wood: '#9c5c2d',
        woodHi: '#bd763e',
        woodDark: '#613619',
        teal: '#1e5c4a',
        tealHi: '#2f7d64',
        leafHi: '#7cd64a',
        leaf: '#3da644',
        leafDark: '#1f6b3b',
        paper: '#fffdf2',
        paperDim: '#d9d0b8',
        red: '#d9483b',
        gold: '#ffd257',
        ink: '#2b1e16',
        glass: '#bfe8e8',
        glassHi: '#e8fafa'
      }};

      function drawGlowworm(x, y, pulse, visor) {{
        const tail = pulse > 0.5 ? '#fff280' : '#ffd257';
        const body = pulse > 0.5 ? '#8be858' : '#5cc447';
        ctx.fillStyle = 'rgba(255, 210, 87, 0.28)';
        ctx.fillRect(x - 2, y - 2, 17, 9);
        px(x, y + 3, 3, 3, tail);
        px(x + 3, y + 2, 3, 4, body);
        px(x + 6, y + 2, 3, 4, C.leaf);
        px(x + 9, y + 1, 4, 4, body);
        px(x + 10, y - 1, 1, 2, C.wood);
        px(x + 12, y - 1, 1, 2, C.wood);
        px(x + 11, y + 2, 1, 1, C.ink);
        if (visor) {{
          px(x + 8, y, 6, 1, C.tealHi);
          px(x + 12, y + 1, 3, 1, C.teal);
        }}
      }}

      function drawHQOverlay() {{
        ctx.clearRect(0, 0, W, H);
        const glowAlpha = steppedOut ? 0.06 : (0.14 + Math.sin(frame * 0.1) * 0.08);
        ctx.fillStyle = 'rgba(255, 232, 130, ' + glowAlpha.toFixed(2) + ')';
        ctx.fillRect(119, 12, 10, 6);
        if (!steppedOut && (prefersReducedMotion || frame % 36 < 18)) {{
          px(123, 14, 2, 1, '#fffbe0');
        }}
        if (!prefersReducedMotion) {{
          const b1x = (frame * 0.35) % (W + 20) - 10;
          const b2x = ((frame * 0.25) + 150) % (W + 20) - 10;
          const flap1 = (frame % 24) < 12 ? 0 : 1;
          const flap2 = ((frame + 8) % 24) < 12 ? 0 : 1;
          px(b1x, 12 + flap1, 2, 1, '#fffdf2');
          px(b1x + 2, 13, 2, 1, '#fffdf2');
          px(b1x + 4, 12 + flap1, 2, 1, '#fffdf2');
          px(b2x, 20 + flap2, 2, 1, '#e6f5e4');
          px(b2x + 2, 21, 1, 1, '#e6f5e4');
          px(b2x + 3, 20 + flap2, 2, 1, '#e6f5e4');
        }}
      }}

      function drawSunlitInteriorShell() {{
        px(0, 0, W, 56, C.wall);
        px(0, 0, 26, 56, C.brick);
        for (let by = 4; by < 56; by += 6) {{
          px(0, by, 26, 1, C.brickSh);
          px((by % 12 === 4) ? 8 : 16, by - 5, 1, 5, C.brickSh);
          px(2, by - 4, 5, 2, C.brickHi);
        }}
        px(26, 52, W - 26, 4, C.stoneSh);
        px(0, 56, W, 28, C.woodDark);
        for (let fy = 60; fy < 84; fy += 6) {{
          px(0, fy, W, 1, '#4d2a12');
        }}
        px(34, 8, 34, 34, C.teal);
        px(36, 10, 30, 30, C.sky);
        const drift = prefersReducedMotion ? 4 : (Math.floor(frame / 28) % 12);
        px(36 + drift, 22, 14, 8, C.cloudHi);
        px(42 + drift, 18, 12, 10, C.cloudHi);
        px(36 + drift, 28, 18, 6, C.cloudSh);
        px(36, 32, 8, 8, C.skyline);
        px(50, 30, 10, 10, C.skyline);
        px(36, 36, 30, 4, C.leaf);
        px(38, 35, 10, 3, C.leafHi);
        px(50, 10, 2, 30, C.teal);
        px(36, 24, 30, 2, C.teal);
        px(32, 41, 38, 3, C.stone);
        px(10, 44, 10, 12, C.brickSh);
        px(8, 36, 14, 9, C.leafDark);
        px(10, 33, 10, 7, C.leaf);
        px(12, 32, 6, 4, C.leafHi);
      }}

      function drawDeskBase() {{
        px(42, 52, 174, 5, C.woodHi);
        px(42, 57, 174, 21, C.wood);
        px(48, 60, 40, 14, C.woodDark);
        px(170, 60, 40, 14, C.woodDark);
        px(64, 66, 8, 2, C.stone);
        px(186, 66, 8, 2, C.stone);
        px(108, 63, 42, 7, C.woodDark);
        px(110, 65, 38, 3, C.stone);
      }}

      function drawRoom1Wire() {{
        px(80, 8, 92, 34, C.wood);
        px(82, 10, 88, 30, '#c78c4e');
        const notes = [
          [86, 13, 18, 11, C.paper],
          [108, 12, 20, 12, '#fff4b8'],
          [132, 14, 16, 10, C.paper],
          [151, 13, 15, 12, '#d4f4f7'],
          [94, 26, 22, 11, '#fff4b8'],
          [122, 26, 24, 11, C.paper]
        ];
        const showCount = Math.min(notes.length, Math.max(1, cutsCount || 3));
        for (let i = 0; i < showCount; i++) {{
          const n = notes[i];
          const pop = (actionAnim > 0 && i === showCount - 1) ? -2 : 0;
          px(n[0], n[1] + pop, n[2], n[3], n[4]);
          px(n[0] + Math.floor(n[2] / 2), n[1] + pop + 1, 2, 2, C.red);
          px(n[0] + 2, n[1] + pop + 5, n[2] - 5, 1, C.ink);
          px(n[0] + 2, n[1] + pop + 8, n[2] - 7, 1, C.paperDim);
        }}
        drawDeskBase();
        px(154, 36, 44, 16, C.teal);
        px(156, 38, 40, 10, C.tealHi);
        const feed = (!prefersReducedMotion && (frame % 16) < 8) ? 0 : 1;
        px(162, 26 - feed, 28, 12 + feed, C.paper);
        for (let y = 28 - feed; y < 36; y += 3) {{
          px(165, y, 18 + ((y + frame) % 5), 1, C.ink);
        }}
        px(190, 42, 3, 2, (frame % 20 < 10) ? C.gold : C.woodDark);
        px(56, 45, 28, 7, C.woodDark);
        px(59, 41, 22, 4, C.paper);
        drawGlowworm(104, 45, (Math.sin(frame * 0.14) + 1) / 2, false);
      }}

      function drawRoom2Draft() {{
        px(84, 16, 86, 4, C.wood);
        const spines = [C.teal, C.brick, C.stoneSh, C.leafDark, C.tealHi, C.brickSh, C.stoneSh];
        spines.forEach((col, i) => {{
          px(88 + i * 11, 6, 8, 10, col);
          px(90 + i * 11, 8, 4, 1, C.paper);
        }});
        px(186, 10, 20, 20, C.wood);
        px(188, 12, 16, 16, C.paper);
        px(195, 15, 2, 6, C.ink);
        px(196, 19, 5, 2, C.red);
        drawDeskBase();
        px(98, 25, 58, 27, '#d9d0b8');
        px(102, 28, 50, 19, '#17382e');
        [28, 38, 22, 40, 18].forEach((len, idx) => {{
          const activeLen = (idx === 4 && !prefersReducedMotion) ? ((frame * 2) % 34) : len;
          px(105, 31 + idx * 3, Math.min(44, activeLen), 1, idx === 0 ? C.gold : '#8ef5b0');
        }});
        px(100, 50, 54, 4, '#ede5cf');
        px(62, 42, 11, 10, C.brick);
        px(73, 44, 3, 5, C.brick);
        px(64, 43, 7, 2, C.woodDark);
        const steamShift = prefersReducedMotion ? 0 : (Math.floor(frame / 10) % 3);
        px(65, 37 - steamShift, 1, 3, C.cloudHi);
        px(69, 36 - ((steamShift + 1) % 3), 1, 3, C.cloudHi);
        drawGlowworm(168, 45, (Math.sin(frame * 0.16) + 1) / 2, false);
      }}

      function drawRoom3CopyDesk() {{
        px(84, 8, 116, 32, C.wood);
        px(86, 10, 112, 28, C.teal);
        px(92, 14, 100, 2, C.stone);
        const trustOk = initialState.trust_passed !== false;
        const cutsOk = (initialState.contested_cuts_count || 0) === 0 && (initialState.stale_cuts_count || 0) === 0;
        [
          ['PRIVACY', trustOk],
          ['AI TICS', trustOk],
          ['PACING', trustOk],
          ['CUTS', cutsOk]
        ].forEach((row, idx) => {{
          const ry = 20 + idx * 4;
          px(92, ry, 42, 2, C.paper);
          px(142, ry, 28, 2, C.paperDim);
          px(178, ry - 1, 12, 3, row[1] ? C.leafHi : C.red);
        }});
        drawDeskBase();
        px(74, 38, 34, 14, C.paper);
        for (let y = 41; y < 50; y += 3) {{
          px(77, y, 24, 1, C.ink);
        }}
        const sweepX = prefersReducedMotion ? 84 : (76 + Math.floor((frame * 0.6) % 24));
        px(sweepX, 39, 8, 8, C.gold);
        px(sweepX + 2, 41, 4, 4, C.glassHi);
        px(164, 30, 16, 4, C.leafDark);
        px(166, 28, 12, 2, C.leaf);
        px(171, 34, 2, 16, C.stone);
        px(166, 49, 12, 3, C.stoneSh);
        drawGlowworm(124, 45, (Math.sin(frame * 0.15) + 1) / 2, true);
      }}

      function drawRoom4Critic() {{
        px(86, 6, 118, 46, C.wood);
        px(89, 9, 112, 40, C.glass);
        for (let gx = 96; gx < 196; gx += 18) {{
          px(gx, 9, 4, 40, C.glassHi);
        }}
        px(138, 20, 14, 12, '#6c9c9c');
        px(132, 32, 26, 17, '#588282');
        px(141, 25, 3, 2, C.gold);
        px(147, 25, 3, 2, C.gold);
        drawDeskBase();
        px(116, 48, 42, 4, C.stone);
        px(118, 49, 38, 2, C.ink);
        const slideY = actionAnim > 0 ? Math.max(0, Math.floor((30 - actionAnim) / 3)) : 0;
        px(124, 44 - Math.min(5, slideY), 26, 6, C.paper);
        px(134, 45 - Math.min(5, slideY), 6, 4, C.red);
        drawGlowworm(72, 45, (Math.sin(frame * 0.12) + 1) / 2, false);
      }}

      function drawRoom5Press() {{
        px(88, 10, 116, 42, C.teal);
        px(90, 12, 112, 38, C.tealHi);
        px(94, 16, 104, 14, C.woodDark);
        const spin = prefersReducedMotion ? 0 : (frame % 12);
        px(100, 18, 24, 10, C.stone);
        px(100 + spin, 18, 3, 10, C.stoneSh);
        px(136, 18, 24, 10, C.stone);
        px(136 + spin, 18, 3, 10, C.stoneSh);
        px(174, 18, 18, 10, C.brick);
        px(102, 33, 46, 14, C.paper);
        px(106, 36, 36, 2, C.ink);
        px(106, 40, 28, 1, C.paperDim);
        px(106, 43, 32, 1, C.paperDim);
        drawDeskBase();
        const bounce = actionAnim > 0 ? -Math.min(8, Math.floor(actionAnim / 3)) : 0;
        px(144, 36 + bounce, 24, 13, C.leaf);
        px(146, 38 + bounce, 20, 9, C.teal);
        px(149, 41 + bounce, 14, 3, C.gold);
        const hop = (!prefersReducedMotion && (frame % 18) < 9) ? 0 : -2;
        drawGlowworm(62, 44 + hop, 1, true);
      }}

      function draw() {{
        if (currentStation === 0) {{
          hqImg.style.display = 'block';
          drawHQOverlay();
        }} else {{
          hqImg.style.display = 'none';
          drawSunlitInteriorShell();
          if (currentStation === 1) drawRoom1Wire();
          else if (currentStation === 2) drawRoom2Draft();
          else if (currentStation === 3) drawRoom3CopyDesk();
          else if (currentStation === 4) drawRoom4Critic();
          else drawRoom5Press();
        }}
      }}

      function setDispatch(text) {{
        if (typingTimer) {{
          clearInterval(typingTimer);
          typingTimer = null;
        }}
        const el = document.getElementById('dispatchText');
        if (prefersReducedMotion) {{
          el.textContent = text;
          return;
        }}
        el.textContent = '';
        let i = 0;
        typingTimer = setInterval(() => {{
          i += 4;
          el.textContent = text.slice(0, i);
          if (i >= text.length) {{
            el.textContent = text;
            clearInterval(typingTimer);
            typingTimer = null;
          }}
        }}, 15);
      }}

      function applyGateTone(tileEl, valueEl, tone) {{
        let borderCls = 'border-l-[#c2833c]';
        let textCls = 'text-[var(--foreground)]';
        if (tone === 'pass') {{
          borderCls = 'border-l-[var(--success)]';
          textCls = 'text-[var(--success)]';
        }} else if (tone === 'fail') {{
          borderCls = 'border-l-[var(--gw-fail)]';
          textCls = 'text-[var(--gw-fail)]';
        }} else if (tone === 'warn') {{
          borderCls = 'border-l-[var(--gw-warn)]';
          textCls = 'text-[var(--gw-warn)]';
        }}
        tileEl.className = 'px-2 py-1 rounded border border-[var(--card-border)] border-l-2 ' + borderCls + ' bg-[var(--card)]';
        valueEl.className = 'font-bold tabular-nums ' + textCls;
      }}

      function applyValueTone(valueEl, tone) {{
        let textCls = 'text-[var(--foreground)]';
        if (tone === 'pass') textCls = 'text-[var(--success)]';
        else if (tone === 'fail') textCls = 'text-[var(--gw-fail)]';
        else if (tone === 'warn') textCls = 'text-[var(--gw-warn)]';
        valueEl.className = 'font-bold tabular-nums ' + textCls;
      }}

      function renderUI(useActionMsg) {{
        const st = STATIONS[currentStation];
        const v = VOICES[voiceIdx];
        const isOutside = currentStation === 0;
        const isStepped = isOutside && steppedOut;

        document.getElementById('articleBadge').textContent = initialState.article_id
          ? ('• ' + initialState.article_id.toUpperCase())
          : ('• ' + (initialState.office_rules_count || 0) + ' OFFICE RULES');

        document.getElementById('roomTag').textContent = isStepped ? 'HQ // STEPPED OUT' : st.tag;
        document.getElementById('statusStamp').textContent = isStepped ? 'NOTES SAVED' : st.stamp;
        document.getElementById('dispatchSpeaker').textContent = st.speaker + ' ';
        document.getElementById('actionBtn').textContent = isStepped ? '> RE-ENTER NEWSROOM' : st.actionLabel;
        document.getElementById('doorBtn').textContent = isOutside ? 'ENTER HQ' : 'LEAVE';

        const trustEl = document.getElementById('mTrust');
        const writingEl = document.getElementById('mWriting');
        const voiceEl = document.getElementById('mVoice');
        const voiceTile = document.getElementById('voiceTile');
        const factsEl = document.getElementById('mFacts');
        const reviewEl = document.getElementById('mReview');

        const rawTrust = initialState.trust_display === 'Saved' ? 'Ready' : (initialState.trust_display || 'Ready');
        trustEl.textContent = isStepped ? 'Saved' : rawTrust;
        const trustTone = isStepped ? 'neutral' : (
          initialState.trust_passed === true ? 'pass' : (initialState.trust_passed === false ? 'fail' : 'neutral')
        );
        applyGateTone(document.getElementById('trustTile'), trustEl, trustTone);

        const rawWriting = initialState.writing_display === 'Saved' ? 'Standby' : (initialState.writing_display || 'Standby');
        const writingText = isStepped ? 'Saved' : rawWriting;
        writingEl.textContent = writingText;
        const writingTone = isStepped ? 'neutral' : (
          writingText === 'Stale' ? 'warn' : (
            initialState.writing_passed === true ? 'pass' : (initialState.writing_passed === false ? 'fail' : 'neutral')
          )
        );
        applyGateTone(document.getElementById('writingTile'), writingEl, writingTone);

        voiceEl.textContent = v.label;
        let pacingNote = 'Sentence rhythm checked on draft';
        if (Number.isFinite(initialState.burstiness_cv)) {{
          const cv = initialState.burstiness_cv;
          const rhythmWord = cv < v.floor ? 'Too Flat' : (cv >= v.floor + 0.12 ? 'Lively' : 'Natural');
          pacingNote = 'Sentence rhythm: ' + rhythmWord + ' (' + cv.toFixed(2) + ', target ' + v.floor.toFixed(2) + '+)';
        }}
        voiceTile.setAttribute('title', 'Grading against ' + v.label + ' voice (' + v.target + ') — ' + pacingNote);

        const conflictsCount = (initialState.contested_cuts_count || 0) + (initialState.stale_cuts_count || 0);
        const factsText = conflictsCount > 0
          ? (conflictsCount === 1 ? '1 conflict' : (conflictsCount + ' conflicts'))
          : (cutsCount + ' saved');
        factsEl.textContent = factsText;
        applyValueTone(factsEl, (!isStepped && conflictsCount > 0) ? 'warn' : 'neutral');

        let liveReviewText = initialState.critic_display || 'Not Started';
        if (initialState.critic_display === 'Paused') {{
          if (initialState.publish_ready) liveReviewText = 'Approved';
          else if (initialState.escalate_to_human) liveReviewText = 'Needs You';
          else if ((initialState.critic_round || 0) > 0) liveReviewText = 'Round ' + initialState.critic_round;
          else liveReviewText = 'Not Started';
        }}
        const reviewText = isStepped ? 'Paused' : liveReviewText;
        reviewEl.textContent = reviewText;
        let reviewTone = 'neutral';
        if (!isStepped) {{
          if (reviewText === 'Approved') reviewTone = 'pass';
          else if (reviewText === 'Needs You' || reviewText === 'Fix Trust') reviewTone = 'fail';
          else if (reviewText.indexOf('Round ') === 0 || reviewText === 'Re-check') reviewTone = 'warn';
        }}
        applyValueTone(reviewEl, reviewTone);

        document.querySelectorAll('.station-btn').forEach((btn, idx) => {{
          const activeBtn = idx === currentStation;
          btn.setAttribute('aria-selected', activeBtn ? 'true' : 'false');
          if (activeBtn) {{
            btn.className = 'station-btn px-2 py-1 rounded border font-bold border-[#b84a30] bg-[#d96c40] text-[#fff8e6] cursor-pointer transition';
          }} else {{
            btn.className = 'station-btn px-2 py-1 rounded border border-[var(--card-border)] bg-[var(--card)] text-[var(--muted-foreground)] hover:text-[var(--foreground)] cursor-pointer transition';
          }}
        }});

        if (isOutside && steppedOut) {{
          setDispatch(initialState.stepped_out ? (initialState.dispatch_note || st.leftMsg) : st.leftMsg);
        }} else if (!useActionMsg && currentStation === initialStation && initialState.dispatch_note) {{
          setDispatch(initialState.dispatch_note);
        }} else {{
          setDispatch(useActionMsg ? ((st.actionPrefix || '') + stationCommand(currentStation)) : st.msg);
        }}
        draw();
      }}

      document.querySelectorAll('.station-btn').forEach((btn) => {{
        btn.addEventListener('click', () => {{
          const next = Number(btn.dataset.station);
          steppedOut = (next === 0 && currentStation !== 0);
          currentStation = next;
          actionAnim = 0;
          renderUI(false);
        }});
      }});

      document.getElementById('actionBtn').addEventListener('click', () => {{
        if (currentStation === 0) {{
          steppedOut = false;
          currentStation = initialStation > 0 ? initialStation : 1;
          actionAnim = 0;
          renderUI(false);
          return;
        }}
        actionAnim = 30;
        renderUI(true);
      }});

      document.getElementById('doorBtn').addEventListener('click', () => {{
        if (currentStation === 0) {{
          steppedOut = false;
          currentStation = initialStation > 0 ? initialStation : 1;
        }} else {{
          steppedOut = true;
          currentStation = 0;
        }}
        actionAnim = 0;
        renderUI(false);
      }});

      let onExternalVoiceChange = null;
      document.getElementById('voiceBtn').addEventListener('click', () => {{
        voiceIdx = (voiceIdx + 1) % VOICES.length;
        const v = VOICES[voiceIdx];
        if (typeof onExternalVoiceChange === 'function') {{
          onExternalVoiceChange(v.id);
        }}
        renderUI(false);
        setDispatch('Previewing ' + v.label + ' voice (' + v.target + ').');
      }});

      window.addEventListener('keydown', (e) => {{
        if (e.metaKey || e.ctrlKey || e.altKey) return;
        if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA')) return;
        if (e.key === 'Escape') {{
          if (currentStation !== 0) {{
            steppedOut = true;
            currentStation = 0;
            renderUI(false);
          }}
        }} else if (e.key >= '0' && e.key <= '5') {{
          const next = Number(e.key);
          steppedOut = (next === 0 && currentStation !== 0);
          currentStation = next;
          actionAnim = 0;
          renderUI(false);
        }}
      }});

      // Standalone 3-field Copy-to-Chat intake panel wiring (visible on fresh HQ entry)
      (function initStaticIntakePanel() {{
        const panel = document.getElementById('intakePanel');
        if (!panel) return;
        const showIntake = (initialState.station === 0 && !initialState.article_id && !initialState.stepped_out);
        if (showIntake) {{
          panel.classList.remove('hidden');
        }}
        const docInput = document.getElementById('intakeDocInput');
        const dropZone = document.getElementById('intakeDropZone');
        const filePicker = document.getElementById('intakeFilePicker');
        const browseBtn = document.getElementById('intakeBrowseBtn');
        const filePill = document.getElementById('intakeFilePill');
        const fileLabel = document.getElementById('intakeFileLabel');
        const clearBtn = document.getElementById('intakeClearFileBtn');
        const statusEl = document.getElementById('intakeStatus');
        const copyBtn = document.getElementById('intakeCopyBtn');
        const voiceRadios = Array.from(document.querySelectorAll('#intakeVoiceGroup [role="radio"]'));
        const tabRadios = Array.from(document.querySelectorAll('#intakeTabGroup [role="radio"]'));
        const voiceLabels = {{ executive: 'Executive', technical: 'Technical', blend: '50/50 Blend' }};

        let intakeVoice = VOICES[voiceIdx] ? VOICES[voiceIdx].id : 'executive';
        let intakeTab = 'yes';
        let intakeFileName = '';

        function syncVoiceRadios(vId) {{
          intakeVoice = vId;
          voiceRadios.forEach((b) => b.setAttribute('aria-checked', String(b.dataset.voice === vId)));
          const foundIdx = VOICES.findIndex((item) => item.id === vId);
          if (foundIdx >= 0 && foundIdx !== voiceIdx) {{
            voiceIdx = foundIdx;
            renderUI(false);
          }}
        }}
        function syncTabRadios(val) {{
          intakeTab = val;
          tabRadios.forEach((b) => b.setAttribute('aria-checked', String(b.dataset.tab === val)));
        }}
        let copyResetTimer = null;
        function showIntakeError(msg) {{
          statusEl.textContent = msg;
          statusEl.classList.remove('hidden');
        }}
        function clearIntakeError() {{
          statusEl.textContent = '';
          statusEl.classList.add('hidden');
        }}
        function flashCopyLabel(text) {{
          if (copyResetTimer) {{
            clearTimeout(copyResetTimer);
            copyResetTimer = null;
          }}
          copyBtn.textContent = text;
          copyResetTimer = setTimeout(() => {{
            copyResetTimer = null;
            copyBtn.textContent = 'Copy for Chat';
          }}, 2200);
        }}
        function setFile(file) {{
          if (!file) return;
          intakeFileName = file.name;
          fileLabel.textContent = file.name;
          filePill.classList.remove('hidden');
          filePill.classList.add('flex');
          docInput.classList.add('hidden');
          clearIntakeError();
        }}
        function clearFile() {{
          intakeFileName = '';
          filePicker.value = '';
          filePill.classList.add('hidden');
          filePill.classList.remove('flex');
          docInput.classList.remove('hidden');
          clearIntakeError();
        }}

        syncVoiceRadios(intakeVoice);
        onExternalVoiceChange = (vId) => {{
          intakeVoice = vId;
          voiceRadios.forEach((b) => b.setAttribute('aria-checked', String(b.dataset.voice === vId)));
        }};
        voiceRadios.forEach((b) => b.addEventListener('click', () => syncVoiceRadios(b.dataset.voice)));
        tabRadios.forEach((b) => b.addEventListener('click', () => syncTabRadios(b.dataset.tab)));
        browseBtn.addEventListener('click', () => filePicker.click());
        filePicker.addEventListener('change', () => {{
          if (filePicker.files && filePicker.files[0]) setFile(filePicker.files[0]);
        }});
        clearBtn.addEventListener('click', clearFile);
        docInput.addEventListener('input', clearIntakeError);
        docInput.addEventListener('keydown', (e) => {{
          if (e.key === 'Enter') {{
            e.preventDefault();
            copyBtn.click();
          }}
        }});

        ['dragenter', 'dragover'].forEach((evt) => {{
          dropZone.addEventListener(evt, (e) => {{
            e.preventDefault();
            e.stopPropagation();
            dropZone.classList.add('intake-drop-active');
          }});
        }});
        ['dragleave', 'drop'].forEach((evt) => {{
          dropZone.addEventListener(evt, (e) => {{
            e.preventDefault();
            e.stopPropagation();
            dropZone.classList.remove('intake-drop-active');
          }});
        }});
        dropZone.addEventListener('drop', (e) => {{
          const dt = e.dataTransfer;
          if (dt && dt.files && dt.files.length > 0) {{
            setFile(dt.files[0]);
          }} else if (dt) {{
            const txt = dt.getData('text/uri-list') || dt.getData('text/plain');
            if (txt && txt.trim()) {{
              clearFile();
              docInput.value = txt.trim();
            }}
          }}
        }});

        copyBtn.addEventListener('click', () => {{
          const rawDoc = intakeFileName ? ('Attached file: ' + intakeFileName) : docInput.value.trim();
          if (!rawDoc) {{
            showIntakeError('Add a Google Doc link, file, or draft text first.');
            docInput.focus();
            return;
          }}
          clearIntakeError();
          const tabLine = intakeTab === 'yes' ? 'Yes (create <Source Tab> (glowworm))' : 'No (chat/Markdown only)';
          const summary = [
            'Start Glowworm Newsroom with:',
            '- Document: ' + rawDoc,
            '- Voice: ' + (voiceLabels[intakeVoice] || 'Executive'),
            '- Create new Glowworm tab: ' + tabLine
          ].join('\\n');
          if (navigator.clipboard && navigator.clipboard.writeText) {{
            navigator.clipboard.writeText(summary).then(() => {{
              flashCopyLabel('Copied \\u2713');
            }}).catch(() => {{
              showIntakeError('Clipboard blocked — paste your selection into chat.');
            }});
          }} else {{
            showIntakeError('Clipboard unavailable — paste your selection into chat.');
          }}
        }});
      }})();

      let animRunning = false;
      function tick() {{
        if (prefersReducedMotion) {{
          animRunning = false;
          return;
        }}
        animRunning = true;
        frame++;
        if (actionAnim > 0) actionAnim--;
        draw();
        requestAnimationFrame(tick);
      }}

      if (reducedMotionQuery && typeof reducedMotionQuery.addEventListener === 'function') {{
        reducedMotionQuery.addEventListener('change', (ev) => {{
          prefersReducedMotion = Boolean(ev.matches);
          draw();
          if (!prefersReducedMotion && !animRunning) {{
            requestAnimationFrame(tick);
          }}
        }});
      }}
      window.addEventListener('themechange', draw);

      renderUI(false);
      if (!prefersReducedMotion) {{
        requestAnimationFrame(tick);
      }}
    }})();
  </script>
</body>
</html>
"""


def enter_newsroom(
    *,
    article_id: Optional[str] = None,
    draft_path: Optional[Path] = None,
    voice: Optional[str] = None,
    station: Optional[int] = None,
    fresh: bool = False,
    memory_dir: Optional[Path] = None,
    out_path: Optional[Path] = None,
    office_rules_path: Optional[Path] = None,
    use_default_office_rules: bool = True,
    asset_path: Optional[Path] = None,
) -> Tuple[NewsroomState, Path]:
    """Enter the Glowworm Newsroom workshop, persist session state, and render the live pixel-art HTML view."""
    target_html = _resolve_html_out_path(out_path, memory_dir=memory_dir)
    state = collect_newsroom_state(
        article_id=article_id,
        draft_path=draft_path,
        voice=voice,
        station=station,
        fresh=fresh,
        memory_dir=memory_dir,
        office_rules_path=office_rules_path,
        use_default_office_rules=use_default_office_rules,
        active_override=True,
        stepped_out_override=False,
    )
    now = utc_now_iso()
    state.entered_at = now
    state.updated_at = now

    session_payload = {
        "schema_version": NEWSROOM_SESSION_SCHEMA_VERSION,
        "active": True,
        "stepped_out": False,
        "article_id": state.article_id,
        "voice": state.voice,
        "station": state.station,
        "entered_at": state.entered_at,
        "left_at": state.left_at,
        "updated_at": state.updated_at,
    }
    _save_session(session_payload, memory_dir=memory_dir)

    html = render_newsroom_html(state, asset_path=asset_path)
    _atomic_write_text(target_html, html, prefix=".newsroom_view.", suffix=".tmp")
    return state, target_html


def leave_newsroom(
    *,
    article_id: Optional[str] = None,
    voice: Optional[str] = None,
    memory_dir: Optional[Path] = None,
    out_path: Optional[Path] = None,
    office_rules_path: Optional[Path] = None,
    use_default_office_rules: bool = True,
    asset_path: Optional[Path] = None,
) -> Tuple[NewsroomState, Path]:
    """Step out of the Glowworm Newsroom cleanly while preserving all article ledgers and critic histories."""
    target_html = _resolve_html_out_path(out_path, memory_dir=memory_dir)
    state = collect_newsroom_state(
        article_id=article_id,
        draft_path=None,
        voice=voice,
        station=0,
        memory_dir=memory_dir,
        office_rules_path=office_rules_path,
        use_default_office_rules=use_default_office_rules,
        active_override=False,
        stepped_out_override=True,
    )
    now = utc_now_iso()
    state.left_at = now
    state.updated_at = now

    session_payload = {
        "schema_version": NEWSROOM_SESSION_SCHEMA_VERSION,
        "active": False,
        "stepped_out": True,
        "article_id": state.article_id,
        "voice": state.voice,
        "station": 0,
        "entered_at": state.entered_at,
        "left_at": state.left_at,
        "updated_at": state.updated_at,
    }
    _save_session(session_payload, memory_dir=memory_dir)

    html = render_newsroom_html(state, asset_path=asset_path)
    _atomic_write_text(target_html, html, prefix=".newsroom_view.", suffix=".tmp")
    return state, target_html


def format_newsroom_status_text(state: NewsroomState, *, html_path: Optional[Path] = None) -> str:
    """Format a concise terminal-friendly Glowworm Newsroom summary."""
    presence = "IN NEWSROOM" if state.active else ("STEPPED OUT" if state.stepped_out else "STANDBY")
    art = state.article_id or "(none)"
    lines = [
        f"Glowworm Newsroom [{presence}] — {state.station_name}",
        f"  Article: {art} | Voice: {state.voice_display} | Facts: {state.facts_display} | Office Rules: {state.office_rules_count}",
        f"  Trust (B+): {state.trust_display} | Writing (B+): {state.writing_display} | Review: {state.critic_display} | Pacing: {state.pacing_display}",
        f"  Dispatch: {state.dispatch_note}",
        f"  Next: {state.next_command}",
    ]
    if html_path is not None:
        lines.append(f"  View: {html_path}")
    return "\n".join(lines)
