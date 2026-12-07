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
"""Writer-blind Editorial Critic packet builder and deterministic WritingScore engine."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .analyzer import AnalysisResult, analyze_markdown
from .cuts import ARTICLE_ID_RE, CutLedger, build_brief, resolve_memory_dir, utc_now_iso
from .scoring import PASSING_TRUST_GRADE, PASSING_TRUST_SCORE, score_to_grade


CRITIC_PACKET_SCHEMA_VERSION = "1.0"
CRITIC_HISTORY_SCHEMA_VERSION = "1.0"

CRITIC_GATES: Tuple[str, ...] = (
    "gate_1_hook_and_thesis",
    "gate_2_structure_and_scannability",
    "gate_3_voice_and_concision",
    "gate_4_proof_and_ecosystem",
    "gate_5_trust_and_close",
)

CRITIC_CHAIRS: Tuple[str, ...] = ("combined", "technical", "writing")

TECHNICAL_CHAIR_GATES: Tuple[str, ...] = (
    "gate_4_proof_and_ecosystem",
    "gate_5_trust_and_close",
)

WRITING_CHAIR_GATES: Tuple[str, ...] = (
    "gate_1_hook_and_thesis",
    "gate_2_structure_and_scannability",
    "gate_3_voice_and_concision",
)

CHAIR_GATES: Dict[str, Tuple[str, ...]] = {
    "combined": CRITIC_GATES,
    "technical": TECHNICAL_CHAIR_GATES,
    "writing": WRITING_CHAIR_GATES,
}

GATE_LABELS: Dict[str, str] = {
    "gate_1_hook_and_thesis": "Gate 1: Opening Hook & Thesis Clarity (Beat 1)",
    "gate_2_structure_and_scannability": "Gate 2: Architectural Scannability, Cadence & Non-Repetition (Beats 2 & 3)",
    "gate_3_voice_and_concision": "Gate 3: Voice Integrity, Human Rhythm & Anti-AI Craft (Zero Slop)",
    "gate_4_proof_and_ecosystem": "Gate 4: Grounded Proof, Technical Accuracy & Open Ecosystem (Beats 4 & 5)",
    "gate_5_trust_and_close": "Gate 5: Trust Foundation & Practical Close (Beats 6 & 7)",
}

GATE_MAX_SCORE = 20
GATE_PASS_MIN = 14
CHAIR_PASS_FLOORS: Dict[str, int] = {
    "technical": 34,
    "writing": 51,
}
CRITIC_GATE_HARD_FAIL_CAP = 79
PASSING_WRITING_SCORE = PASSING_TRUST_SCORE
PASSING_WRITING_GRADE = PASSING_TRUST_GRADE
DEFAULT_MAX_ITERATIONS = 3

DEFAULT_RUBRIC_PATH = Path(__file__).resolve().parent.parent / "references" / "critic-rubric.md"

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL | re.IGNORECASE)
_EMBEDDED_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n\s*```", re.DOTALL | re.IGNORECASE)
_TOOL_TIMESTAMP_LINE_RE = re.compile(r"^(?:Created At|Completed At):[^\n]*\n?", re.IGNORECASE)
_BOARD_MENTION_PREFIX_RE = re.compile(r"^\s*@[A-Za-z0-9._-]+(?:\s+\[[^\]\n]+\])?\s*:?\s*")
_OPENAI_O_SERIES_RE = re.compile(r"(?:^|[-_/])o[134](?:[-_.]|$)")


class CriticError(ValueError):
    """Structured error raised on critic packet, verdict, or history failures."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass
class GateVerdict:
    gate: str
    score: int
    status: str  # "pass" | "fail"
    rationale: str
    evidence_quotes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BlockingFinding:
    gate: str
    severity: str  # "error" | "warning"
    issue: str
    fix: str
    excerpt: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class WritingScore:
    score: int
    raw_score: int
    grade: str
    passing_grade: str
    passing_score: int
    passed: bool
    failed_gates: List[str]
    grade_cap: Optional[int]
    gate_scores: Dict[str, int]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CriticPacket:
    schema_version: str
    article_id: Optional[str]
    iteration: int
    draft_sha256: str
    builder_model: Optional[str]
    critic_model: Optional[str]
    blind_instructions: str
    draft_text: str
    lint_summary: Dict[str, Any]
    cuts_brief: Optional[Dict[str, Any]]
    rubric_text: str
    verdict_schema: Dict[str, Any]
    chair: str = "combined"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _trim_compact_text(text: str, limit: int = 220) -> str:
    cleaned = " ".join(text.strip().split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 3)].rstrip() + "..."


def _compact_findings_fields(
    findings: List[BlockingFinding],
    *,
    passed: bool,
    full_report_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Budget findings for --compact stdout (< ~4.5 KB) while linking full_report_path for read_file (46 KB)."""
    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity != "error"]

    out: Dict[str, Any] = {}
    if passed and not errors:
        max_warn_summary = 5
        out["blocking_findings"] = []
        out["warnings_count"] = len(warnings)
        out["warnings_summary"] = [
            f"{w.gate}: {_trim_compact_text(w.issue, 140)}" for w in warnings[:max_warn_summary]
        ]
        omitted = max(0, len(warnings) - max_warn_summary)
        out["warnings_omitted_count"] = omitted
    else:
        max_warn_objects = 3
        trimmed_warnings = [
            {
                "gate": w.gate,
                "severity": w.severity,
                "issue": _trim_compact_text(w.issue, 200),
                "fix": _trim_compact_text(w.fix, 200),
                "excerpt": _trim_compact_text(w.excerpt, 120) if w.excerpt is not None else None,
            }
            for w in warnings[:max_warn_objects]
        ]
        out["blocking_findings"] = [*[e.to_dict() for e in errors], *trimmed_warnings]
        out["warnings_count"] = len(warnings)
        omitted = max(0, len(warnings) - max_warn_objects)
        out["warnings_omitted_count"] = omitted

    if full_report_path:
        out["full_report_path"] = full_report_path
        if out["warnings_omitted_count"] > 0 or len(warnings) > 0:
            out["read_file_hint"] = (
                f"Full untruncated findings saved at {full_report_path}; "
                "use read_file (46 KB limit) to inspect every warning verbatim."
            )
    return out


@dataclass
class ChairCheckResult:
    chair: str
    chair_passed: bool
    chair_score: int
    chair_max: int
    chair_pass_floor: int
    failed_gates: List[str]
    error_findings_count: int
    recommended_action: str
    draft_sha256: str
    critic_model: Optional[str]
    gates: Dict[str, GateVerdict]
    blocking_findings: List[BlockingFinding]
    summary: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "chair": self.chair,
            "chair_passed": self.chair_passed,
            "chair_score": self.chair_score,
            "chair_max": self.chair_max,
            "chair_pass_floor": self.chair_pass_floor,
            "failed_gates": list(self.failed_gates),
            "error_findings_count": self.error_findings_count,
            "recommended_action": self.recommended_action,
            "blocking_findings": [f.to_dict() for f in self.blocking_findings],
            "summary": self.summary,
            "draft_sha256": self.draft_sha256,
            "critic_model": self.critic_model,
            "gates": {gid: g.to_dict() for gid, g in self.gates.items()},
        }

    def to_compact_dict(self, *, full_report_path: Optional[str] = None) -> Dict[str, Any]:
        base = self.to_dict()
        base["summary"] = _trim_compact_text(self.summary, 280)
        compact_gates: Dict[str, Any] = {}
        for gid, g in self.gates.items():
            if g.status == "pass" and g.score >= GATE_PASS_MIN:
                compact_gates[gid] = {
                    "gate": g.gate,
                    "score": g.score,
                    "status": g.status,
                    "rationale": _trim_compact_text(g.rationale, 200),
                }
            else:
                compact_gates[gid] = g.to_dict()
        base["gates"] = compact_gates
        base.update(
            _compact_findings_fields(
                self.blocking_findings,
                passed=self.chair_passed,
                full_report_path=full_report_path,
            )
        )
        return base


@dataclass
class CriticGradeResult:
    publish_ready: bool
    lint_passed: bool
    trust_score: Dict[str, Any]
    writing_score: WritingScore
    draft_sha256: str
    article_id: Optional[str]
    iteration: int
    max_iterations: int
    escalate_to_human: bool
    builder_model: Optional[str]
    critic_model: Optional[str]
    cross_family: Optional[bool]
    gates: Dict[str, GateVerdict]
    blocking_findings: List[BlockingFinding]
    summary: str
    previous_writing_score: Optional[int] = None
    score_delta_from_previous: Optional[int] = None
    best_iteration: int = 1
    best_writing_score: int = 0
    best_draft_sha256: str = ""
    score_regressed: bool = False
    all_gates_passed: bool = False
    chair_mode: str = "combined"
    tech_critic_model: Optional[str] = None
    writing_critic_model: Optional[str] = None
    tech_chair_score: Optional[int] = None
    writing_chair_score: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "publish_ready": self.publish_ready,
            "lint_passed": self.lint_passed,
            "trust_score": self.trust_score,
            "writing_score": self.writing_score.to_dict(),
            "tech_chair_score": self.tech_chair_score,
            "writing_chair_score": self.writing_chair_score,
            "blocking_findings": [f.to_dict() for f in self.blocking_findings],
            "summary": self.summary,
            "draft_sha256": self.draft_sha256,
            "article_id": self.article_id,
            "iteration": self.iteration,
            "max_iterations": self.max_iterations,
            "escalate_to_human": self.escalate_to_human,
            "previous_writing_score": self.previous_writing_score,
            "score_delta_from_previous": self.score_delta_from_previous,
            "best_iteration": self.best_iteration,
            "best_writing_score": self.best_writing_score,
            "best_draft_sha256": self.best_draft_sha256,
            "score_regressed": self.score_regressed,
            "all_gates_passed": self.all_gates_passed,
            "chair_mode": self.chair_mode,
            "builder_model": self.builder_model,
            "critic_model": self.critic_model,
            "tech_critic_model": self.tech_critic_model,
            "writing_critic_model": self.writing_critic_model,
            "cross_family": self.cross_family,
            "gates": {gid: g.to_dict() for gid, g in self.gates.items()},
        }

    def to_compact_dict(self, *, full_report_path: Optional[str] = None) -> Dict[str, Any]:
        """Return a concise JSON dict budgeted for shell output while linking full_report_path for read_file."""
        base = self.to_dict()
        base["trust_score"] = {
            "score": self.trust_score.get("score"),
            "grade": self.trust_score.get("grade"),
            "passed": self.trust_score.get("passed"),
            "hard_fail_codes": self.trust_score.get("hard_fail_codes", []),
            "grade_cap": self.trust_score.get("grade_cap"),
        }
        ws = self.writing_score.to_dict()
        base["writing_score"] = {
            "score": ws["score"],
            "grade": ws["grade"],
            "passed": ws["passed"],
            "failed_gates": ws["failed_gates"],
            "grade_cap": ws["grade_cap"],
            "gate_scores": ws["gate_scores"],
        }
        base["summary"] = _trim_compact_text(self.summary, 280)
        compact_gates: Dict[str, Any] = {}
        for gid, g in self.gates.items():
            if g.status == "pass" and g.score >= GATE_PASS_MIN:
                compact_gates[gid] = {
                    "gate": g.gate,
                    "score": g.score,
                    "status": g.status,
                    "rationale": _trim_compact_text(g.rationale, 200),
                }
            else:
                compact_gates[gid] = g.to_dict()
        base["gates"] = compact_gates
        base.update(
            _compact_findings_fields(
                self.blocking_findings,
                passed=self.publish_ready,
                full_report_path=full_report_path,
            )
        )
        return base


@dataclass
class CriticRound:
    iteration: int
    recorded_at: str
    draft_sha256: str
    builder_model: Optional[str]
    critic_model: Optional[str]
    cross_family: Optional[bool]
    lint_passed: bool
    trust_score: Dict[str, Any]
    writing_score: Dict[str, Any]
    publish_ready: bool
    escalate_to_human: bool
    blocking_findings: List[Dict[str, Any]] = field(default_factory=list)
    summary: str = ""
    chair_mode: str = "combined"
    tech_critic_model: Optional[str] = None
    writing_critic_model: Optional[str] = None
    tech_chair_score: Optional[int] = None
    writing_chair_score: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "CriticRound":
        if not isinstance(data, dict):
            raise CriticError("CORRUPT_CRITIC_HISTORY", "Each critic round entry must be a JSON object.")
        iteration = data.get("iteration")
        if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration < 1:
            raise CriticError("CORRUPT_CRITIC_HISTORY", f"Invalid critic round iteration: {iteration!r}")
        for req_str in ("recorded_at", "draft_sha256"):
            if not isinstance(data.get(req_str), str) or not data[req_str]:
                raise CriticError("CORRUPT_CRITIC_HISTORY", f"Missing or invalid '{req_str}' in critic round.")
        for req_dict in ("trust_score", "writing_score"):
            if not isinstance(data.get(req_dict), dict):
                raise CriticError("CORRUPT_CRITIC_HISTORY", f"Missing or invalid '{req_dict}' in critic round.")
        findings = data.get("blocking_findings", [])
        if not isinstance(findings, list):
            raise CriticError("CORRUPT_CRITIC_HISTORY", "'blocking_findings' in critic round must be a list.")
        raw_chair_mode = data.get("chair_mode")
        if raw_chair_mode is None:
            chair_mode = "combined"
        elif isinstance(raw_chair_mode, str) and raw_chair_mode in ("combined", "dual"):
            chair_mode = raw_chair_mode
        else:
            raise CriticError(
                "CORRUPT_CRITIC_HISTORY",
                f"Invalid 'chair_mode' in critic round: {raw_chair_mode!r} (expected 'combined' or 'dual').",
            )
        for score_field in ("tech_chair_score", "writing_chair_score"):
            val = data.get(score_field)
            if val is not None and (not isinstance(val, int) or isinstance(val, bool)):
                raise CriticError(
                    "CORRUPT_CRITIC_HISTORY",
                    f"Invalid '{score_field}' in critic round: {val!r} (expected int or null).",
                )
        return cls(
            iteration=iteration,
            recorded_at=data["recorded_at"],
            draft_sha256=data["draft_sha256"],
            builder_model=data.get("builder_model"),
            critic_model=data.get("critic_model"),
            cross_family=data.get("cross_family"),
            lint_passed=bool(data.get("lint_passed", False)),
            trust_score=data["trust_score"],
            writing_score=data["writing_score"],
            publish_ready=bool(data.get("publish_ready", False)),
            escalate_to_human=bool(data.get("escalate_to_human", False)),
            blocking_findings=findings,
            summary=str(data.get("summary", "")),
            chair_mode=chair_mode,
            tech_critic_model=data.get("tech_critic_model"),
            writing_critic_model=data.get("writing_critic_model"),
            tech_chair_score=data.get("tech_chair_score"),
            writing_chair_score=data.get("writing_chair_score"),
        )


@dataclass
class CriticHistory:
    schema_version: str
    article_id: str
    updated_at: str
    rounds: List[CriticRound] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "article_id": self.article_id,
            "updated_at": self.updated_at,
            "rounds": [r.to_dict() for r in self.rounds],
        }

    @classmethod
    def new(cls, article_id: str) -> "CriticHistory":
        return cls(
            schema_version=CRITIC_HISTORY_SCHEMA_VERSION,
            article_id=article_id,
            updated_at=utc_now_iso(),
            rounds=[],
        )

    @classmethod
    def from_dict(cls, data: Any) -> "CriticHistory":
        if not isinstance(data, dict):
            raise CriticError("CORRUPT_CRITIC_HISTORY", "Critic history JSON must be an object.")
        sv = data.get("schema_version")
        if sv != CRITIC_HISTORY_SCHEMA_VERSION:
            raise CriticError(
                "CORRUPT_CRITIC_HISTORY",
                f"Unsupported critic history schema_version '{sv}' (expected '{CRITIC_HISTORY_SCHEMA_VERSION}').",
            )
        article_id = data.get("article_id")
        if not isinstance(article_id, str) or not ARTICLE_ID_RE.match(article_id):
            raise CriticError("CORRUPT_CRITIC_HISTORY", f"Invalid article_id '{article_id}' in critic history.")
        rounds_raw = data.get("rounds")
        if not isinstance(rounds_raw, list):
            raise CriticError("CORRUPT_CRITIC_HISTORY", "'rounds' in critic history must be a list.")
        return cls(
            schema_version=sv,
            article_id=article_id,
            updated_at=str(data.get("updated_at") or ""),
            rounds=[CriticRound.from_dict(r) for r in rounds_raw],
        )


def critic_history_path(article_id: str, memory_dir: Optional[Path] = None) -> Path:
    """Validate article_id slug and verify path containment for <article_id>.critic.json."""
    if not isinstance(article_id, str) or not ARTICLE_ID_RE.match(article_id):
        raise CriticError(
            "INVALID_ARTICLE_ID",
            f"Invalid article_id '{article_id}'. Must match {ARTICLE_ID_RE.pattern}.",
        )
    base_dir = resolve_memory_dir(memory_dir)
    base_resolved = base_dir.resolve()
    target = base_dir / f"{article_id}.critic.json"
    target_resolved = target.resolve()
    if not target_resolved.is_relative_to(base_resolved) or target_resolved == base_resolved:
        raise CriticError(
            "INVALID_ARTICLE_ID",
            f"Resolved critic history path escapes memory directory for article_id '{article_id}'.",
        )
    return target


def load_critic_history(article_id: str, memory_dir: Optional[Path] = None) -> CriticHistory:
    """Load per-article critic round history, returning an empty history if none exists yet."""
    target = critic_history_path(article_id, memory_dir=memory_dir)
    if not target.exists():
        return CriticHistory.new(article_id)
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CriticError("CORRUPT_CRITIC_HISTORY", f"Failed to load critic history '{target}': {exc}") from exc
    history = CriticHistory.from_dict(data)
    if history.article_id != article_id:
        raise CriticError(
            "CORRUPT_CRITIC_HISTORY",
            f"Critic history article_id '{history.article_id}' does not match expected '{article_id}'.",
        )
    return history


def save_critic_history(history: CriticHistory, memory_dir: Optional[Path] = None) -> Path:
    """Atomically persist critic round history via sibling temp file + fsync + os.replace."""
    target = critic_history_path(history.article_id, memory_dir=memory_dir)

    history.updated_at = utc_now_iso()
    serialized = json.dumps(history.to_dict(), indent=2, ensure_ascii=False) + "\n"

    tmp_path: Optional[Path] = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        critic_history_path(history.article_id, memory_dir=memory_dir)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{history.article_id}.critic.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError as exc:
        raise CriticError("HISTORY_SAVE_ERROR", f"Failed to save critic history '{target}': {exc}") from exc
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return target


def compute_draft_sha256(text: str) -> str:
    """Compute canonical SHA-256 hex digest of a Markdown draft."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def classify_model_family(model: Optional[str]) -> Optional[str]:
    """Classify a model name into its provider family for cross-family verification."""
    if not model or not model.strip():
        return None
    low = model.strip().lower()
    if any(tok in low for tok in ("gemini", "gemma")):
        return "google"
    if any(tok in low for tok in ("claude", "opus", "sonnet", "haiku")):
        return "anthropic"
    if "gpt" in low or "openai" in low or _OPENAI_O_SERIES_RE.search(low):
        return "openai"
    return "other"


def is_cross_family(builder_model: Optional[str], critic_model: Optional[str]) -> Optional[bool]:
    """Return True if builder and critic belong to distinct known model families."""
    f_builder = classify_model_family(builder_model)
    f_critic = classify_model_family(critic_model)
    if f_builder is None or f_critic is None or f_builder == "other" or f_critic == "other":
        return None
    return f_builder != f_critic


def _default_rubric_text() -> str:
    if DEFAULT_RUBRIC_PATH.exists():
        return DEFAULT_RUBRIC_PATH.read_text(encoding="utf-8")
    return "\n".join(f"- {GATE_LABELS[g]}" for g in CRITIC_GATES)


def _verdict_schema_contract(draft_sha256: str, *, chair: str = "combined") -> Dict[str, Any]:
    required_gates = list(CHAIR_GATES[chair])
    return {
        "chair": chair,
        "required_top_level_keys": ["draft_sha256", "critic_model", "gates", "blocking_findings", "summary"],
        "expected_draft_sha256": draft_sha256,
        "required_gates": required_gates,
        "chair_max_score": len(required_gates) * GATE_MAX_SCORE,
        "gate_score_range": [0, GATE_MAX_SCORE],
        "gate_pass_min": GATE_PASS_MIN,
        "passing_writing_score": PASSING_WRITING_SCORE,
        "passing_writing_grade": PASSING_WRITING_GRADE,
        "gate_entry_fields": {
            "score": "integer 0..20",
            "status": "'pass' or 'fail'",
            "rationale": "concise non-empty string",
            "evidence_quotes": "list of exact draft excerpts supporting the score (required when passing)",
        },
        "blocking_finding_fields": {
            "gate": "one of required_gates",
            "severity": "'error' or 'warning'",
            "excerpt": "optional draft excerpt",
            "issue": "concrete editorial/technical problem",
            "fix": "specific, actionable rewrite directive",
        },
    }


def _chair_blind_instructions(chair: str) -> str:
    if chair == "technical":
        return (
            "You are Chair 1 — an independent, blind Technical & Sourcing Verifier for Glowworm "
            "(Gates 4 & 5 ONLY; 40 points total). "
            "Grade ONLY gate_4_proof_and_ecosystem and gate_5_trust_and_close against draft_text, rubric_text, "
            "lint_summary.metrics.voice_profile, and cuts_brief (if present). "
            "Audit factual and technical accuracy strictly: API/model/runtime stack reality, benchmark scoping, "
            "cuts_brief evidence/qualifier fidelity, inline primary-source URLs, default vs. opt-in governance/audit "
            "controls, pricing/Spot VM caveats, physical/operational safety guardrails, and terms accuracy. "
            "You are EXPLICITLY FORBIDDEN from policing prose style, rhythm, sentence cadence, voice phrasing, "
            "or suggesting narrative/structural reshuffles — leave all editorial craft to Chair 2. "
            f"Score each of your 2 gates from 0 to {GATE_MAX_SCORE} (minimum passing gate score: {GATE_PASS_MIN}/{GATE_MAX_SCORE}). "
            "Return ONLY valid JSON matching verdict_schema (containing ONLY your 2 gates) with no surrounding commentary."
        )
    if chair == "writing":
        return (
            "You are Chair 2 — an independent, blind Human-Grade Writing Editor for Glowworm "
            "(Gates 1, 2 & 3 ONLY; 60 points total). "
            "Grade ONLY gate_1_hook_and_thesis, gate_2_structure_and_scannability, and gate_3_voice_and_concision "
            "against draft_text, rubric_text, lint_summary.metrics.voice_profile, and cuts_brief.binding.voice_anchors (if present). "
            "Judge whether a smart human reader would genuinely want to read this: opening hook impact, crisp thesis pivot, "
            "prose-majority flow, non-repetition, natural lead-ins ('**Intro.** Deep dive' / 'Intro. Deep dive'), "
            "Beat 7 outro fit, human rhythm/burstiness, Author DNA (voice_anchors) preservation, and cutting corporate/AI brochure-speak. "
            "You are EXPLICITLY FORBIDDEN from inventing technical claims, adding ungrounded metrics, or second-guessing "
            "verified architecture/pricing — leave technical verification to Chair 1. "
            f"Score each of your 3 gates from 0 to {GATE_MAX_SCORE} (minimum passing gate score: {GATE_PASS_MIN}/{GATE_MAX_SCORE}). "
            "Return ONLY valid JSON matching verdict_schema (containing ONLY your 3 gates) with no surrounding commentary."
        )
    return (
        "You are an independent, blind 5-Gate Editorial Critic for Glowworm. "
        "Grade ONLY the draft_text below against rubric_text, lint_summary.metrics.voice_profile "
        "(executive, technical, or blend), and cuts_brief (if present). "
        "Do not assume writer intent or excuse factual inaccuracy, default-behavior overclaims, unresolved placeholders, "
        "missing primary-source proof, or severe cross-section repetition. "
        "At the same time, distinguish substantive flaws (severity 'error') from minor optional polish ('warning'), "
        "and do not penalize a hands-on guide or research walkthrough for lacking external customer deployments. "
        f"Score each of the 5 gates from 0 to {GATE_MAX_SCORE} (minimum passing gate score: {GATE_PASS_MIN}/{GATE_MAX_SCORE}; "
        f"overall passing floor: {PASSING_WRITING_SCORE}/100 ({PASSING_WRITING_GRADE})). "
        "Return ONLY valid JSON matching verdict_schema with no surrounding commentary."
    )


def _chair_rubric_banner(chair: str) -> str:
    if chair == "technical":
        return (
            "=== CHAIR 1 SCOPE: TECHNICAL & SOURCING VERIFIER (GATES 4 & 5 ONLY — 40 PTS) ===\n"
            "Return ONLY `gate_4_proof_and_ecosystem` and `gate_5_trust_and_close` in `gates` and `blocking_findings`.\n"
            "Focus strictly on technical accuracy, stack/API reality, benchmark scoping, inline source URLs, "
            "default vs. opt-in governance/audit mechanics, pricing caveats, safety guardrails, and terms accuracy.\n"
            "DO NOT grade Gates 1–3 or police prose voice, cadence, or narrative flow.\n\n"
        )
    if chair == "writing":
        return (
            "=== CHAIR 2 SCOPE: HUMAN-GRADE WRITING EDITOR (GATES 1, 2 & 3 ONLY — 60 PTS) ===\n"
            "Return ONLY `gate_1_hook_and_thesis`, `gate_2_structure_and_scannability`, and "
            "`gate_3_voice_and_concision` in `gates` and `blocking_findings`.\n"
            "Focus on human readability, hook & thesis impact, prose-majority flow, non-repetition, "
            "Beat 7 outro craft, Author DNA (`voice_anchors`) preservation, and killing AI/corporate brochure-speak.\n"
            "DO NOT grade Gates 4–5 or second-guess verified technical architecture/pricing.\n\n"
        )
    return ""


def _slim_cut_for_critic(item: Dict[str, Any]) -> Dict[str, Any]:
    """Strip internal cryptographic hashes and null metadata from an evaluated cut dict for blind critics."""
    kind = str(item.get("kind") or "")
    payload = item.get("payload") or {}
    slim: Dict[str, Any] = {
        "id": item.get("id"),
        "authority": item.get("authority"),
        "payload": payload,
    }
    if item.get("core"):
        slim["core"] = True
    src = item.get("source")
    if isinstance(src, dict):
        uri = src.get("uri")
        if uri:
            slim["source_uri"] = uri
        # Only carry source excerpt for quotes or cuts that lack a primary claim/text payload.
        has_primary = isinstance(payload, dict) and bool(
            payload.get("quote") or payload.get("text") or payload.get("claim")
        )
        excerpt = str(src.get("excerpt") or "").strip()
        if excerpt and (kind == "quote" or not has_primary):
            slim["excerpt"] = _trim_compact_text(excerpt, limit=220)
    return slim


def _slim_cuts_brief_for_critic(ledger: CutLedger, *, chair: str = "combined") -> Dict[str, Any]:
    """Build a compact, chair-scoped cuts brief so Critic Packets fit cleanly inside a single 46 KB read_file call."""
    full = build_brief(ledger)
    binding_full = full.get("binding") or {}

    if chair == "writing":
        # Chair 2 owns Gates 1-3 (hook, structure, voice/Author DNA); omit bulky evidence/source hashes.
        binding_slim: Dict[str, Any] = {
            "rules": [_slim_cut_for_critic(c) for c in (binding_full.get("rules") or [])],
            "prohibitions": [_slim_cut_for_critic(c) for c in (binding_full.get("prohibitions") or [])],
            "deltas": [_slim_cut_for_critic(c) for c in (binding_full.get("deltas") or [])],
            "voice_anchors": [_slim_cut_for_critic(c) for c in (binding_full.get("voice_anchors") or [])],
            "evidence_count": len(binding_full.get("evidence") or []),
            "quotes_count": len(binding_full.get("quotes") or []),
        }
    elif chair == "technical":
        # Chair 1 owns Gates 4-5 (proof, accuracy, governance); omit prose voice_anchors.
        binding_slim = {
            "rules": [_slim_cut_for_critic(c) for c in (binding_full.get("rules") or [])],
            "evidence": [_slim_cut_for_critic(c) for c in (binding_full.get("evidence") or [])],
            "quotes": [_slim_cut_for_critic(c) for c in (binding_full.get("quotes") or [])],
            "prohibitions": [_slim_cut_for_critic(c) for c in (binding_full.get("prohibitions") or [])],
            "deltas": [_slim_cut_for_critic(c) for c in (binding_full.get("deltas") or [])],
            "voice_anchors_count": len(binding_full.get("voice_anchors") or []),
        }
    else:
        binding_slim = {
            k: [_slim_cut_for_critic(c) for c in (v or [])]
            for k, v in binding_full.items()
        }

    slim_brief: Dict[str, Any] = {
        "ok": True,
        "article_id": full.get("article_id"),
        "has_blockers": bool(full.get("has_blockers", False)),
        "binding": binding_slim,
        "contested": [_slim_cut_for_critic(c) for c in (full.get("contested") or [])],
        "stale": [_slim_cut_for_critic(c) for c in (full.get("stale") or [])],
    }
    if chair != "writing":
        sources = full.get("sources") or {}
        if isinstance(sources, dict) and sources:
            slim_brief["source_uris"] = {
                uri: meta.get("role")
                for uri, meta in sources.items()
                if isinstance(meta, dict)
            }
    return slim_brief


_RUBRIC_GATE_SECTION_RE = re.compile(
    r"(?m)^## Gate ([1-5]) \(`[^`]+`\):.*?(?=^## (?:Gate [1-5]|Required JSON)|\Z)",
    re.DOTALL,
)


def _filter_rubric_for_chair(base_rubric: str, chair: str) -> str:
    """Keep only owned Gate sections in single-chair packets to reduce token/byte bloat."""
    if chair == "combined":
        return base_rubric
    allowed_nums = {"4", "5"} if chair == "technical" else {"1", "2", "3"}

    def _keep_or_drop(match: re.Match[str]) -> str:
        return match.group(0) if match.group(1) in allowed_nums else ""

    return _RUBRIC_GATE_SECTION_RE.sub(_keep_or_drop, base_rubric)


def build_critic_packet(
    draft_text: str,
    *,
    article_id: Optional[str] = None,
    ledger: Optional[CutLedger] = None,
    memory_dir: Optional[Path] = None,
    reference_texts: Optional[Dict[str, str]] = None,
    voice: str = "executive",
    executive_weight: Optional[float] = None,
    technical_weight: Optional[float] = None,
    mix: Optional[Dict[str, str]] = None,
    iteration: Optional[int] = None,
    builder_model: Optional[str] = None,
    critic_model: Optional[str] = None,
    rubric_text: Optional[str] = None,
    allow_unverified: bool = False,
    chair: str = "combined",
) -> CriticPacket:
    """Build a self-contained, writer-blind CriticPacket for combined or single-chair grading."""
    if chair not in CRITIC_CHAIRS:
        raise CriticError(
            "INVALID_ARGUMENTS",
            f"Unsupported critic chair '{chair}'. Expected one of: {', '.join(CRITIC_CHAIRS)}.",
        )
    resolved_article_id = article_id if article_id is not None else (ledger.article_id if ledger is not None else None)
    if iteration is None:
        if resolved_article_id is not None:
            history = load_critic_history(resolved_article_id, memory_dir=memory_dir)
            resolved_iteration = len(history.rounds) + 1
        else:
            resolved_iteration = 1
    else:
        if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration < 1:
            raise CriticError("INVALID_ARGUMENTS", "iteration must be a positive integer.")
        resolved_iteration = iteration

    analysis: AnalysisResult = analyze_markdown(
        draft_text,
        voice=voice,
        executive_weight=executive_weight,
        technical_weight=technical_weight,
        mix=mix,
        ledger=ledger,
        reference_texts=reference_texts,
    )
    if not analysis.passed and not allow_unverified:
        ts = analysis.trust_score
        raise CriticError(
            "LINT_NOT_PASSED",
            (
                f"Draft failed deterministic lint before Blind Critic grading "
                f"(Trust Score: {ts.score}/100 ({ts.grade}), issues: {len(analysis.issues)}). "
                "Fix deterministic errors until Trust Score >= B+ (87), or pass allow_unverified=True."
            ),
        )

    draft_sha256 = compute_draft_sha256(draft_text)
    cuts_brief = _slim_cuts_brief_for_critic(ledger, chair=chair) if ledger is not None else None
    base_rubric = rubric_text if rubric_text is not None else _default_rubric_text()
    resolved_rubric = _chair_rubric_banner(chair) + _filter_rubric_for_chair(base_rubric, chair)

    return CriticPacket(
        schema_version=CRITIC_PACKET_SCHEMA_VERSION,
        article_id=resolved_article_id,
        iteration=resolved_iteration,
        draft_sha256=draft_sha256,
        builder_model=builder_model,
        critic_model=critic_model,
        blind_instructions=_chair_blind_instructions(chair),
        draft_text=draft_text,
        lint_summary=analysis.to_dict(),
        cuts_brief=cuts_brief,
        rubric_text=resolved_rubric,
        verdict_schema=_verdict_schema_contract(draft_sha256, chair=chair),
        chair=chair,
    )


def _strip_verdict_wrappers(raw: str) -> str:
    """Strip tool-output timestamp lines, leading `@mention` prefixes, and ```json fences."""
    cleaned = raw.strip()
    while True:
        m = _TOOL_TIMESTAMP_LINE_RE.match(cleaned)
        if not m:
            break
        cleaned = cleaned[m.end() :].lstrip()
    while True:
        updated = _BOARD_MENTION_PREFIX_RE.sub("", cleaned, count=1).strip()
        if updated == cleaned:
            break
        cleaned = updated
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    return cleaned


def _extract_json_object_from_text(cleaned: str) -> Optional[Dict[str, Any]]:
    """Extract a JSON object from prose-wrapped, fenced, or commentary-suffixed critic output."""
    fenced_fallback: Optional[Dict[str, Any]] = None
    for m in _EMBEDDED_CODE_FENCE_RE.finditer(cleaned):
        block = m.group(1).strip()
        if not block:
            continue
        try:
            obj = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            if "gates" in obj or "messages" in obj:
                return obj
            if fenced_fallback is None:
                fenced_fallback = obj
    if fenced_fallback is not None:
        return fenced_fallback

    decoder = json.JSONDecoder()
    first_dict: Optional[Dict[str, Any]] = None
    pos = 0
    while True:
        idx = cleaned.find("{", pos)
        if idx == -1:
            break
        try:
            obj, end = decoder.raw_decode(cleaned, idx)
        except json.JSONDecodeError:
            pos = idx + 1
            continue
        if isinstance(obj, dict):
            if "gates" in obj or "messages" in obj:
                return obj
            if first_dict is None:
                first_dict = obj
        pos = max(end, idx + 1)
    return first_dict


def _try_parse_json_object(raw: str) -> Optional[Dict[str, Any]]:
    cleaned = _strip_verdict_wrappers(raw)
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        return _extract_json_object_from_text(cleaned)
    return parsed if isinstance(parsed, dict) else None


def parse_verdict_json(
    raw: str,
    *,
    expected_gates: Optional[Sequence[str]] = None,
    expected_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """Parse raw critic output (including Swarm `read_board` envelopes, headers, mentions, and fences)."""
    if not isinstance(raw, str) or not raw.strip():
        raise CriticError("INVALID_VERDICT", "Critic verdict input is empty.")
    cleaned = _strip_verdict_wrappers(raw)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        extracted = _extract_json_object_from_text(cleaned)
        if extracted is None:
            raise CriticError("INVALID_VERDICT", f"Critic verdict is not valid JSON: {exc}") from exc
        parsed = extracted
    if not isinstance(parsed, dict):
        raise CriticError("INVALID_VERDICT", "Critic verdict top-level JSON must be an object.")

    # Auto-unwrap raw `read_board` JSON envelope: {"messages": [{"text": "@coordinator [done] {...}"}], ...}
    if isinstance(parsed.get("messages"), list) and "gates" not in parsed:
        expected_set = set(expected_gates) if expected_gates is not None else None
        norm_sha = expected_sha256.strip().lower() if isinstance(expected_sha256, str) and expected_sha256.strip() else None
        gate_match_candidate: Optional[Dict[str, Any]] = None
        sha_match_candidate: Optional[Dict[str, Any]] = None
        fallback_candidate: Optional[Dict[str, Any]] = None
        for msg in reversed(parsed["messages"]):
            if not isinstance(msg, dict) or not isinstance(msg.get("text"), str):
                continue
            cand = _try_parse_json_object(msg["text"])
            if cand is None or not isinstance(cand.get("gates"), dict):
                continue
            cand_gates_ok = expected_set is not None and set(cand["gates"].keys()) == expected_set
            cand_sha = cand.get("draft_sha256")
            cand_sha_ok = (
                norm_sha is not None
                and isinstance(cand_sha, str)
                and cand_sha.strip().lower() == norm_sha
            )
            if cand_gates_ok and cand_sha_ok:
                return cand
            if cand_gates_ok and gate_match_candidate is None:
                gate_match_candidate = cand
            if expected_set is None and cand_sha_ok and sha_match_candidate is None:
                sha_match_candidate = cand
            if fallback_candidate is None:
                fallback_candidate = cand
        if gate_match_candidate is not None:
            return gate_match_candidate
        if sha_match_candidate is not None:
            return sha_match_candidate
        if fallback_candidate is not None:
            return fallback_candidate
        raise CriticError(
            "INVALID_VERDICT",
            "Swarm board payload contained no valid critic verdict JSON message.",
        )

    return parsed


def _validate_verdict_dict(
    data: Dict[str, Any],
    *,
    expected_sha256: str,
    expected_gates: Sequence[str] = CRITIC_GATES,
) -> Tuple[Dict[str, GateVerdict], List[BlockingFinding], str, Optional[str]]:
    """Strictly validate critic verdict fields for the expected gate set and return typed objects."""
    verdict_sha = data.get("draft_sha256")
    if verdict_sha is not None:
        if not isinstance(verdict_sha, str) or not verdict_sha.strip():
            raise CriticError("INVALID_VERDICT", "'draft_sha256' must be a non-empty string when provided.")
        if verdict_sha.strip().lower() != expected_sha256:
            raise CriticError(
                "STALE_VERDICT",
                (
                    f"Verdict draft_sha256 '{verdict_sha.strip()}' does not match current draft "
                    f"'{expected_sha256}'. Re-run the Blind Critic on the latest draft."
                ),
            )

    gates_raw = data.get("gates")
    if not isinstance(gates_raw, dict):
        raise CriticError(
            "INVALID_VERDICT",
            f"'gates' must be a JSON object mapping all {len(expected_gates)} required gate(s).",
        )

    expected_keys = set(expected_gates)
    actual_keys = set(gates_raw.keys())
    if actual_keys != expected_keys:
        missing = sorted(expected_keys - actual_keys)
        extra = sorted(actual_keys - expected_keys)
        raise CriticError(
            "INVALID_VERDICT",
            f"'gates' keys mismatch (missing={missing}, unexpected={extra}).",
        )

    gates: Dict[str, GateVerdict] = {}
    for gid in expected_gates:
        entry = gates_raw[gid]
        if not isinstance(entry, dict):
            raise CriticError("INVALID_VERDICT", f"Gate '{gid}' must be a JSON object.")

        score = entry.get("score")
        if not isinstance(score, int) or isinstance(score, bool) or not (0 <= score <= GATE_MAX_SCORE):
            raise CriticError(
                "INVALID_VERDICT",
                f"Gate '{gid}' score must be an integer between 0 and {GATE_MAX_SCORE} (got {score!r}).",
            )

        status_raw = entry.get("status")
        if not isinstance(status_raw, str) or status_raw.strip().lower() not in ("pass", "fail"):
            raise CriticError(
                "INVALID_VERDICT",
                f"Gate '{gid}' status must be 'pass' or 'fail' (got {status_raw!r}).",
            )
        status = status_raw.strip().lower()

        rationale = entry.get("rationale")
        if not isinstance(rationale, str) or not rationale.strip():
            raise CriticError("INVALID_VERDICT", f"Gate '{gid}' rationale must be a non-empty string.")

        quotes_raw = entry.get("evidence_quotes")
        if not isinstance(quotes_raw, list) or not all(isinstance(q, str) and q.strip() for q in quotes_raw):
            raise CriticError(
                "INVALID_VERDICT",
                f"Gate '{gid}' evidence_quotes must be a list of non-empty strings.",
            )
        quotes = [q.strip() for q in quotes_raw]
        if status == "pass" and score >= GATE_PASS_MIN and not quotes:
            raise CriticError(
                "INVALID_VERDICT",
                f"Gate '{gid}' marked pass must include at least one draft excerpt in evidence_quotes.",
            )

        gates[gid] = GateVerdict(
            gate=gid,
            score=score,
            status=status,
            rationale=rationale.strip(),
            evidence_quotes=quotes,
        )

    findings_raw = data.get("blocking_findings", [])
    if not isinstance(findings_raw, list):
        raise CriticError("INVALID_VERDICT", "'blocking_findings' must be a list.")

    findings: List[BlockingFinding] = []
    for idx, f_item in enumerate(findings_raw):
        if not isinstance(f_item, dict):
            raise CriticError("INVALID_VERDICT", f"blocking_findings[{idx}] must be an object.")
        f_gate = f_item.get("gate")
        if f_gate not in expected_keys:
            raise CriticError(
                "INVALID_VERDICT",
                f"blocking_findings[{idx}].gate '{f_gate}' is not an allowed gate for this chair (expected one of {sorted(expected_keys)}).",
            )
        f_sev = f_item.get("severity")
        if not isinstance(f_sev, str) or f_sev.strip().lower() not in ("error", "warning"):
            raise CriticError(
                "INVALID_VERDICT",
                f"blocking_findings[{idx}].severity must be 'error' or 'warning'.",
            )
        f_issue = f_item.get("issue")
        f_fix = f_item.get("fix")
        if not isinstance(f_issue, str) or not f_issue.strip():
            raise CriticError("INVALID_VERDICT", f"blocking_findings[{idx}].issue must be a non-empty string.")
        if not isinstance(f_fix, str) or not f_fix.strip():
            raise CriticError("INVALID_VERDICT", f"blocking_findings[{idx}].fix must be a non-empty string.")
        f_excerpt = f_item.get("excerpt")
        if f_excerpt is not None and not isinstance(f_excerpt, str):
            raise CriticError("INVALID_VERDICT", f"blocking_findings[{idx}].excerpt must be a string when present.")
        findings.append(
            BlockingFinding(
                gate=f_gate,
                severity=f_sev.strip().lower(),
                issue=f_issue.strip(),
                fix=f_fix.strip(),
                excerpt=f_excerpt.strip() if isinstance(f_excerpt, str) and f_excerpt.strip() else None,
            )
        )

    summary_raw = data.get("summary", "")
    if not isinstance(summary_raw, str):
        raise CriticError("INVALID_VERDICT", "'summary' must be a string.")

    verdict_model_raw = data.get("critic_model")
    if verdict_model_raw is not None and not isinstance(verdict_model_raw, str):
        raise CriticError("INVALID_VERDICT", "'critic_model' must be a string when provided.")
    verdict_model = verdict_model_raw.strip() if isinstance(verdict_model_raw, str) and verdict_model_raw.strip() else None

    return gates, findings, summary_raw.strip(), verdict_model


def compute_writing_score(gates: Dict[str, GateVerdict]) -> WritingScore:
    """Compute deterministic 0-100 WritingScore with B+/87 floor and 79/C+ single-gate hard-fail cap."""
    gate_scores = {gid: gates[gid].score for gid in CRITIC_GATES}
    raw_score = sum(gate_scores.values())
    failed_gates = [
        gid
        for gid in CRITIC_GATES
        if gates[gid].score < GATE_PASS_MIN or gates[gid].status == "fail"
    ]
    grade_cap: Optional[int] = CRITIC_GATE_HARD_FAIL_CAP if failed_gates else None
    score = min(raw_score, grade_cap) if grade_cap is not None else raw_score
    grade = score_to_grade(score)
    passed = (len(failed_gates) == 0) and (score >= PASSING_WRITING_SCORE)

    return WritingScore(
        score=score,
        raw_score=raw_score,
        grade=grade,
        passing_grade=PASSING_WRITING_GRADE,
        passing_score=PASSING_WRITING_SCORE,
        passed=passed,
        failed_gates=failed_gates,
        grade_cap=grade_cap,
        gate_scores=gate_scores,
    )


def _safe_score_int(value: Any, default: int = -1) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return default


def summarize_critic_history(rounds: Sequence[CriticRound]) -> Dict[str, Any]:
    """Compute best-round high-water mark and latest regression status across critic rounds."""
    if not rounds:
        return {
            "best_iteration": None,
            "best_writing_score": None,
            "best_writing_grade": None,
            "best_draft_sha256": None,
            "latest_regressed": False,
        }

    best = max(
        rounds,
        key=lambda r: (
            _safe_score_int(r.writing_score.get("score"), -1),
            1 if r.lint_passed else 0,
            _safe_score_int(r.trust_score.get("score"), -1),
            r.iteration,
        ),
    )
    best_score = _safe_score_int(best.writing_score.get("score"), 0)
    best_grade = best.writing_score.get("grade") or score_to_grade(best_score)

    latest = rounds[-1]
    latest_score = _safe_score_int(latest.writing_score.get("score"), 0)
    prev_score: Optional[int] = None
    if len(rounds) >= 2:
        raw_prev = rounds[-2].writing_score.get("score")
        if isinstance(raw_prev, int) and not isinstance(raw_prev, bool):
            prev_score = raw_prev
    latest_regressed = (prev_score is not None and latest_score < prev_score) or (latest_score < best_score)

    return {
        "best_iteration": best.iteration,
        "best_writing_score": best_score,
        "best_writing_grade": str(best_grade),
        "best_draft_sha256": best.draft_sha256,
        "latest_regressed": latest_regressed,
    }


def _finalize_critic_grade(
    draft_text: str,
    *,
    draft_sha256: str,
    gates: Dict[str, GateVerdict],
    findings: List[BlockingFinding],
    summary: str,
    resolved_builder_model: Optional[str],
    resolved_critic_model: Optional[str],
    cross_fam: Optional[bool],
    chair_mode: str = "combined",
    tech_critic_model: Optional[str] = None,
    writing_critic_model: Optional[str] = None,
    tech_chair_score: Optional[int] = None,
    writing_chair_score: Optional[int] = None,
    article_id: Optional[str] = None,
    ledger: Optional[CutLedger] = None,
    memory_dir: Optional[Path] = None,
    reference_texts: Optional[Dict[str, str]] = None,
    voice: str = "executive",
    executive_weight: Optional[float] = None,
    technical_weight: Optional[float] = None,
    mix: Optional[Dict[str, str]] = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    persist_history: bool = True,
) -> CriticGradeResult:
    resolved_article_id = article_id if article_id is not None else (ledger.article_id if ledger is not None else None)

    analysis = analyze_markdown(
        draft_text,
        voice=voice,
        executive_weight=executive_weight,
        technical_weight=technical_weight,
        mix=mix,
        ledger=ledger,
        reference_texts=reference_texts,
    )
    writing_score = compute_writing_score(gates)
    publish_ready = analysis.passed and writing_score.passed

    history: Optional[CriticHistory] = None
    prior_rounds: List[CriticRound] = []
    if resolved_article_id is not None:
        history = load_critic_history(resolved_article_id, memory_dir=memory_dir)
        prior_rounds = list(history.rounds)
        iteration = len(prior_rounds) + 1
    else:
        iteration = 1

    escalate_to_human = (not publish_ready) and (iteration >= max_iterations)

    current_round = CriticRound(
        iteration=iteration,
        recorded_at=utc_now_iso(),
        draft_sha256=draft_sha256,
        builder_model=resolved_builder_model,
        critic_model=resolved_critic_model,
        cross_family=cross_fam,
        lint_passed=analysis.passed,
        trust_score=analysis.trust_score.to_dict(),
        writing_score=writing_score.to_dict(),
        publish_ready=publish_ready,
        escalate_to_human=escalate_to_human,
        blocking_findings=[f.to_dict() for f in findings],
        summary=summary,
        chair_mode=chair_mode,
        tech_critic_model=tech_critic_model,
        writing_critic_model=writing_critic_model,
        tech_chair_score=tech_chair_score,
        writing_chair_score=writing_chair_score,
    )

    previous_writing_score: Optional[int] = None
    score_delta_from_previous: Optional[int] = None
    if prior_rounds:
        raw_prev = prior_rounds[-1].writing_score.get("score")
        if isinstance(raw_prev, int) and not isinstance(raw_prev, bool):
            previous_writing_score = raw_prev
            score_delta_from_previous = writing_score.score - previous_writing_score

    trajectory = summarize_critic_history(prior_rounds + [current_round])
    best_iteration = int(trajectory["best_iteration"] or iteration)
    best_writing_score = int(
        trajectory["best_writing_score"] if trajectory["best_writing_score"] is not None else writing_score.score
    )
    best_draft_sha256 = str(trajectory["best_draft_sha256"] or draft_sha256)
    score_regressed = bool(trajectory["latest_regressed"])
    all_gates_passed = len(writing_score.failed_gates) == 0

    if history is not None and persist_history:
        history.rounds.append(current_round)
        save_critic_history(history, memory_dir=memory_dir)

    return CriticGradeResult(
        publish_ready=publish_ready,
        lint_passed=analysis.passed,
        trust_score=analysis.trust_score.to_dict(),
        writing_score=writing_score,
        draft_sha256=draft_sha256,
        article_id=resolved_article_id,
        iteration=iteration,
        max_iterations=max_iterations,
        escalate_to_human=escalate_to_human,
        builder_model=resolved_builder_model,
        critic_model=resolved_critic_model,
        cross_family=cross_fam,
        gates=gates,
        blocking_findings=findings,
        summary=summary,
        previous_writing_score=previous_writing_score,
        score_delta_from_previous=score_delta_from_previous,
        best_iteration=best_iteration,
        best_writing_score=best_writing_score,
        best_draft_sha256=best_draft_sha256,
        score_regressed=score_regressed,
        all_gates_passed=all_gates_passed,
        chair_mode=chair_mode,
        tech_critic_model=tech_critic_model,
        writing_critic_model=writing_critic_model,
        tech_chair_score=tech_chair_score,
        writing_chair_score=writing_chair_score,
    )


def check_chair_verdict(
    draft_text: str,
    raw_verdict: str,
    *,
    chair: str,
) -> ChairCheckResult:
    """Read-only validation of a single staggered chair verdict (technical or writing) against the exact draft."""
    if chair not in ("technical", "writing"):
        raise CriticError(
            "INVALID_ARGUMENTS",
            f"check_chair_verdict requires chair 'technical' or 'writing' (got {chair!r}).",
        )
    expected_gates = CHAIR_GATES[chair]
    draft_sha256 = compute_draft_sha256(draft_text)
    verdict_dict = parse_verdict_json(
        raw_verdict,
        expected_gates=expected_gates,
        expected_sha256=draft_sha256,
    )
    gates, findings, summary, parsed_model = _validate_verdict_dict(
        verdict_dict,
        expected_sha256=draft_sha256,
        expected_gates=expected_gates,
    )
    chair_score = sum(gates[gid].score for gid in expected_gates)
    chair_max = len(expected_gates) * GATE_MAX_SCORE
    chair_pass_floor = CHAIR_PASS_FLOORS[chair]
    failed_gates = [
        gid
        for gid in expected_gates
        if gates[gid].score < GATE_PASS_MIN or gates[gid].status == "fail"
    ]
    error_findings_count = sum(1 for f in findings if f.severity == "error")
    chair_passed = (len(failed_gates) == 0) and (error_findings_count == 0) and (chair_score >= chair_pass_floor)
    if chair_passed:
        recommended_action = "proceed_to_writing_chair" if chair == "technical" else "merge_and_grade"
    else:
        recommended_action = "revise_before_next_chair"

    return ChairCheckResult(
        chair=chair,
        chair_passed=chair_passed,
        chair_score=chair_score,
        chair_max=chair_max,
        chair_pass_floor=chair_pass_floor,
        failed_gates=failed_gates,
        error_findings_count=error_findings_count,
        recommended_action=recommended_action,
        draft_sha256=draft_sha256,
        critic_model=parsed_model,
        gates=gates,
        blocking_findings=findings,
        summary=summary,
    )


def grade_critic_verdict(
    draft_text: str,
    raw_verdict: str,
    *,
    article_id: Optional[str] = None,
    ledger: Optional[CutLedger] = None,
    memory_dir: Optional[Path] = None,
    reference_texts: Optional[Dict[str, str]] = None,
    voice: str = "executive",
    executive_weight: Optional[float] = None,
    technical_weight: Optional[float] = None,
    mix: Optional[Dict[str, str]] = None,
    builder_model: Optional[str] = None,
    critic_model: Optional[str] = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    persist_history: bool = True,
) -> CriticGradeResult:
    """Validate a combined 5-Gate Blind Critic verdict against the exact draft."""
    if not isinstance(max_iterations, int) or isinstance(max_iterations, bool) or max_iterations < 1:
        raise CriticError("INVALID_ARGUMENTS", "max_iterations must be a positive integer.")

    draft_sha256 = compute_draft_sha256(draft_text)
    verdict_dict = parse_verdict_json(raw_verdict, expected_gates=CRITIC_GATES, expected_sha256=draft_sha256)
    gates, findings, summary, verdict_critic_model = _validate_verdict_dict(
        verdict_dict,
        expected_sha256=draft_sha256,
        expected_gates=CRITIC_GATES,
    )

    resolved_critic_model = (critic_model.strip() if critic_model and critic_model.strip() else None) or verdict_critic_model
    resolved_builder_model = builder_model.strip() if builder_model and builder_model.strip() else None
    cross_fam = is_cross_family(resolved_builder_model, resolved_critic_model)

    return _finalize_critic_grade(
        draft_text,
        draft_sha256=draft_sha256,
        gates=gates,
        findings=findings,
        summary=summary,
        resolved_builder_model=resolved_builder_model,
        resolved_critic_model=resolved_critic_model,
        cross_fam=cross_fam,
        chair_mode="combined",
        article_id=article_id,
        ledger=ledger,
        memory_dir=memory_dir,
        reference_texts=reference_texts,
        voice=voice,
        executive_weight=executive_weight,
        technical_weight=technical_weight,
        mix=mix,
        max_iterations=max_iterations,
        persist_history=persist_history,
    )


def grade_dual_chair_verdicts(
    draft_text: str,
    raw_tech_verdict: str,
    raw_writing_verdict: str,
    *,
    article_id: Optional[str] = None,
    ledger: Optional[CutLedger] = None,
    memory_dir: Optional[Path] = None,
    reference_texts: Optional[Dict[str, str]] = None,
    voice: str = "executive",
    executive_weight: Optional[float] = None,
    technical_weight: Optional[float] = None,
    mix: Optional[Dict[str, str]] = None,
    builder_model: Optional[str] = None,
    tech_critic_model: Optional[str] = None,
    writing_critic_model: Optional[str] = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    persist_history: bool = True,
) -> CriticGradeResult:
    """Validate and merge Chair 1 (Technical, 40 pts) + Chair 2 (Writing, 60 pts) verdicts."""
    if not isinstance(max_iterations, int) or isinstance(max_iterations, bool) or max_iterations < 1:
        raise CriticError("INVALID_ARGUMENTS", "max_iterations must be a positive integer.")

    draft_sha256 = compute_draft_sha256(draft_text)
    tech_dict = parse_verdict_json(
        raw_tech_verdict,
        expected_gates=TECHNICAL_CHAIR_GATES,
        expected_sha256=draft_sha256,
    )
    writing_dict = parse_verdict_json(
        raw_writing_verdict,
        expected_gates=WRITING_CHAIR_GATES,
        expected_sha256=draft_sha256,
    )

    tech_gates, tech_findings, tech_summary, parsed_tech_model = _validate_verdict_dict(
        tech_dict,
        expected_sha256=draft_sha256,
        expected_gates=TECHNICAL_CHAIR_GATES,
    )
    writing_gates, writing_findings, writing_summary, parsed_writing_model = _validate_verdict_dict(
        writing_dict,
        expected_sha256=draft_sha256,
        expected_gates=WRITING_CHAIR_GATES,
    )

    merged_gates: Dict[str, GateVerdict] = {**writing_gates, **tech_gates}
    # Surface technical findings first so factual bugs are resolved before prose polish
    merged_findings: List[BlockingFinding] = [*tech_findings, *writing_findings]
    tech_score = sum(tech_gates[g].score for g in TECHNICAL_CHAIR_GATES)
    writing_part_score = sum(writing_gates[g].score for g in WRITING_CHAIR_GATES)

    summary_parts: List[str] = []
    if tech_summary:
        summary_parts.append(f"[Tech {tech_score}/40] {tech_summary}")
    if writing_summary:
        summary_parts.append(f"[Writing {writing_part_score}/60] {writing_summary}")
    merged_summary = " | ".join(summary_parts)

    resolved_builder = builder_model.strip() if builder_model and builder_model.strip() else None
    resolved_tech = (tech_critic_model.strip() if tech_critic_model and tech_critic_model.strip() else None) or parsed_tech_model
    resolved_writing = (
        (writing_critic_model.strip() if writing_critic_model and writing_critic_model.strip() else None)
        or parsed_writing_model
    )
    combined_critic_label = f"Tech: {resolved_tech or 'unspecified'} | Writing: {resolved_writing or 'unspecified'}"

    cf_tech = is_cross_family(resolved_builder, resolved_tech)
    cf_writing = is_cross_family(resolved_builder, resolved_writing)
    if cf_tech is True or cf_writing is True:
        cross_fam: Optional[bool] = True
    elif cf_tech is False and cf_writing is False:
        cross_fam = False
    elif cf_tech is False and cf_writing is None:
        cross_fam = False
    elif cf_writing is False and cf_tech is None:
        cross_fam = False
    else:
        cross_fam = None

    return _finalize_critic_grade(
        draft_text,
        draft_sha256=draft_sha256,
        gates=merged_gates,
        findings=merged_findings,
        summary=merged_summary,
        resolved_builder_model=resolved_builder,
        resolved_critic_model=combined_critic_label,
        cross_fam=cross_fam,
        chair_mode="dual",
        tech_critic_model=resolved_tech,
        writing_critic_model=resolved_writing,
        tech_chair_score=tech_score,
        writing_chair_score=writing_part_score,
        article_id=article_id,
        ledger=ledger,
        memory_dir=memory_dir,
        reference_texts=reference_texts,
        voice=voice,
        executive_weight=executive_weight,
        technical_weight=technical_weight,
        mix=mix,
        max_iterations=max_iterations,
        persist_history=persist_history,
    )
