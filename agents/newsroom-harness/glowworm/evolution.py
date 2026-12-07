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
"""Rule evolution engine for Glowworm V2: survival tracking, mining, FGSE probes, and GUARD regret."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import difflib
import json
import math
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .analyzer import _parse_markdown_blocks, analyze_markdown
from .critic import CriticError, load_critic_history
from .cuts import (
    CutLedger,
    CutValidationError,
    evaluate_ledger,
    load_ledger,
    resolve_memory_dir,
)
from .office_rules import (
    ALLOWED_PROFILE_OVERRIDE_FIELDS,
    OFFICE_RULE_ID_RE,
    OFFICE_RULE_KINDS,
    OFFICE_RULE_SEVERITIES,
    OfficeRule,
    OfficeRulesError,
    OfficeRulesRegistry,
    VOICE_SCOPES,
    _utc_now_iso,
    apply_office_profile_overrides,
    load_office_rules,
    save_office_rules,
    validate_office_rule_value,
)
from .profiles import VoiceProfile, resolve_voice_profile
from .trust import _strip_quoted_spans, _term_in_text


BINDING_PROMOTION_AUTHORITIES = frozenset({"publisher_policy", "author_directive"})


class EvolutionError(ValueError):
    """Structured error raised on invalid hypotheses, probes, or blocked promotions."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _slugify_rule_id(prefix: str, raw: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    slug = slug or "rule"
    candidate = f"{prefix}-{slug}"[:64].rstrip("-")
    if len(candidate) < 2:
        candidate = f"{candidate}-1"
    return candidate


@dataclass
class RuleHypothesis:
    """FGSE 4-tuple candidate rule hypothesis (condition/scope, rule action, expected effect, provenance)."""

    id: str
    kind: str
    voice_scope: str
    value: Any
    severity: str = "error"
    rationale: str = ""
    expected_effect: str = "flag_violation"
    evidence_articles: List[str] = field(default_factory=list)
    survival_rate: Optional[float] = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not OFFICE_RULE_ID_RE.match(self.id):
            raise EvolutionError(
                "INVALID_HYPOTHESIS",
                f"Invalid hypothesis id '{self.id}'. Must match {OFFICE_RULE_ID_RE.pattern}.",
            )
        if self.kind not in OFFICE_RULE_KINDS:
            raise EvolutionError(
                "INVALID_HYPOTHESIS",
                f"Invalid hypothesis kind '{self.kind}'. Expected one of: {', '.join(OFFICE_RULE_KINDS)}.",
            )
        if self.voice_scope not in VOICE_SCOPES:
            raise EvolutionError(
                "INVALID_HYPOTHESIS",
                f"Invalid voice_scope '{self.voice_scope}'. Expected one of: {', '.join(VOICE_SCOPES)}.",
            )
        if self.severity not in OFFICE_RULE_SEVERITIES:
            raise EvolutionError(
                "INVALID_HYPOTHESIS",
                f"Invalid severity '{self.severity}'. Expected 'error' or 'warning'.",
            )
        if not isinstance(self.rationale, str):
            raise EvolutionError("INVALID_HYPOTHESIS", "Hypothesis 'rationale' must be a string.")
        if not isinstance(self.expected_effect, str) or not self.expected_effect.strip():
            raise EvolutionError("INVALID_HYPOTHESIS", "Hypothesis 'expected_effect' must be a non-empty string.")
        if not isinstance(self.evidence_articles, list) or not all(
            isinstance(a, str) and a.strip() for a in self.evidence_articles
        ):
            raise EvolutionError("INVALID_HYPOTHESIS", "'evidence_articles' must be a list of non-empty strings.")
        if self.survival_rate is not None:
            if (
                not isinstance(self.survival_rate, (int, float))
                or isinstance(self.survival_rate, bool)
                or not math.isfinite(self.survival_rate)
                or not (0.0 <= float(self.survival_rate) <= 1.0)
            ):
                raise EvolutionError(
                    "INVALID_HYPOTHESIS",
                    f"'survival_rate' must be a finite number between 0.0 and 1.0 (got {self.survival_rate!r}).",
                )
            self.survival_rate = float(self.survival_rate)
        try:
            self.value = validate_office_rule_value(self.kind, self.value)
        except OfficeRulesError as exc:
            raise EvolutionError("INVALID_HYPOTHESIS", exc.message) from exc

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "RuleHypothesis":
        if not isinstance(data, dict):
            raise EvolutionError("INVALID_HYPOTHESIS", "Rule hypothesis JSON must be an object.")
        return cls(
            id=data.get("id"),
            kind=data.get("kind"),
            voice_scope=data.get("voice_scope", "all"),
            value=data.get("value"),
            severity=data.get("severity", "error"),
            rationale=data.get("rationale", ""),
            expected_effect=data.get("expected_effect", "flag_violation"),
            evidence_articles=data.get("evidence_articles", []),
            survival_rate=data.get("survival_rate"),
        )

    def to_office_rule(self, *, provenance: Optional[Dict[str, Any]] = None) -> OfficeRule:
        return OfficeRule(
            id=self.id,
            kind=self.kind,
            voice_scope=self.voice_scope,
            value=self.value,
            severity=self.severity,
            rationale=self.rationale,
            status="active",
            provenance=dict(provenance) if provenance is not None else {},
        )


@dataclass
class CutSurvivalItem:
    cut_id: str
    kind: str
    authority: str
    target: str
    survived: bool
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SurvivalReport:
    lines_added: int
    lines_removed: int
    before_trust_score: Dict[str, Any]
    after_trust_score: Dict[str, Any]
    survived_cuts: List[CutSurvivalItem]
    reverted_cuts: List[CutSurvivalItem]
    overall_survival_rate: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "lines_added": self.lines_added,
            "lines_removed": self.lines_removed,
            "before_trust_score": self.before_trust_score,
            "after_trust_score": self.after_trust_score,
            "survived_cuts": [c.to_dict() for c in self.survived_cuts],
            "reverted_cuts": [c.to_dict() for c in self.reverted_cuts],
            "overall_survival_rate": self.overall_survival_rate,
        }


@dataclass
class CriticSignal:
    gate: str
    issue: str
    article_count: int
    evidence_articles: List[str]
    sample_fix: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MiningReport:
    memory_dir: str
    scanned_ledgers: int
    scanned_critic_histories: int
    min_articles: int
    hypotheses: List[RuleHypothesis]
    critic_signals: List[CriticSignal]
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "memory_dir": self.memory_dir,
            "scanned_ledgers": self.scanned_ledgers,
            "scanned_critic_histories": self.scanned_critic_histories,
            "min_articles": self.min_articles,
            "hypotheses": [h.to_dict() for h in self.hypotheses],
            "critic_signals": [s.to_dict() for s in self.critic_signals],
            "warnings": list(self.warnings),
        }


_PROFILE_FIELD_ISSUE_CODES: Dict[str, str] = {
    "allow_first_person_singular": "FIRST_PERSON_SINGULAR",
    "allow_exclamation_marks": "EXCLAMATION_MARK",
    "allow_emojis": "EMOJI_NOT_ALLOWED",
    "min_collective_pronouns_count": "LOW_COLLECTIVE_AUTHORITY",
    "max_sentence_words": "LONG_SENTENCE",
}


def _check_profile_override_survival(
    after_text: str,
    after_table_lines: List[int],
    after_metrics: Any,
    voice: str,
    field_name: str,
    target_value: Any,
) -> Tuple[bool, str]:
    if field_name == "allow_markdown_tables":
        ok = bool(target_value) or (len(after_table_lines) == 0)
        return ok, "No markdown tables present in final draft." if ok else "Human re-introduced markdown table(s)."
    if field_name == "require_commitment_closing":
        ok = (not bool(target_value)) or bool(after_metrics.has_commitment_closing)
        return (
            ok,
            "Commitment closing retained in final draft." if ok else "Commitment closing missing in final draft.",
        )

    max_metric_map: Dict[str, Tuple[str, Any]] = {
        "max_para_words": ("max_para_words", after_metrics.max_para_words),
        "max_avg_para_words": ("avg_para_words", after_metrics.avg_para_words),
        "max_avg_sentence_words": ("avg_sentence_words", after_metrics.avg_sentence_words),
        "max_bullet_block_ratio": ("bullet_block_ratio", after_metrics.bullet_block_ratio),
        "soft_max_words": ("total_words", after_metrics.total_words),
        "ideal_max_fk_grade": ("fk_grade", after_metrics.fk_grade),
        "max_fk_grade": ("fk_grade", after_metrics.fk_grade),
    }
    if field_name in max_metric_map:
        metric_label, actual = max_metric_map[field_name]
        ok = actual <= target_value
        op = "<=" if ok else ">"
        return ok, f"{metric_label}={actual} {op} {target_value}."

    min_metric_map: Dict[str, Tuple[str, Any]] = {
        "min_avg_para_words": ("avg_para_words", after_metrics.avg_para_words),
        "min_avg_sentence_words": ("avg_sentence_words", after_metrics.avg_sentence_words),
        "min_bullet_block_ratio": ("bullet_block_ratio", after_metrics.bullet_block_ratio),
        "min_bold_lead_bullet_ratio": ("bold_lead_bullet_ratio", after_metrics.bold_lead_bullet_ratio),
        "min_enterprise_pronouns_per_1k": ("enterprise_pronouns_per_1k", after_metrics.enterprise_pronouns_per_1k),
        "min_numbers_per_1k": ("numbers_per_1k", after_metrics.numbers_per_1k),
        "min_trust_pillar_hits": ("trust_pillar_hits", after_metrics.trust_pillar_hits),
        "min_fk_grade": ("fk_grade", after_metrics.fk_grade),
        "min_sentence_length_cv": ("sentence_length_cv", after_metrics.sentence_length_cv),
    }
    if field_name in min_metric_map:
        metric_label, actual = min_metric_map[field_name]
        ok = actual >= target_value
        op = ">=" if ok else "<"
        return ok, f"{metric_label}={actual} {op} {target_value}."

    # Targeted issue-code check for boolean lexical switches and collective pronoun counts
    probe_rule = OfficeRule(
        id="tmp-survival-probe",
        kind="profile_override",
        voice_scope="all",
        value={"field": field_name, "value": target_value},
        severity="error",
    )
    probe_res = analyze_markdown(
        after_text,
        voice=voice,
        office_rules=OfficeRulesRegistry.empty().with_candidate_rule(probe_rule),
    )
    target_code = _PROFILE_FIELD_ISSUE_CODES.get(field_name)
    if target_code is not None:
        hit = any(i.code == target_code for i in probe_res.issues)
        ok = not hit
        return (
            ok,
            f"No {target_code} violation in final draft." if ok else f"Final draft triggered {target_code}.",
        )

    base_res = analyze_markdown(after_text, voice=voice, use_default_office_rules=False)
    ok = len(probe_res.issues) <= len(base_res.issues)
    return ok, f"Evaluated profile override {field_name}={target_value} on final draft."


def measure_edit_survival(
    before_text: str,
    after_text: str,
    *,
    ledger: Optional[CutLedger] = None,
    voice: str = "executive",
) -> SurvivalReport:
    """Measure which binding ledger rules/deltas survived human edits between before_text and after_text."""
    diff_lines = list(
        difflib.unified_diff(
            before_text.splitlines(),
            after_text.splitlines(),
            lineterm="",
            n=0,
        )
    )
    lines_added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    lines_removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))

    before_res = analyze_markdown(before_text, voice=voice, use_default_office_rules=False)
    after_res = analyze_markdown(after_text, voice=voice, use_default_office_rules=False)

    survived: List[CutSurvivalItem] = []
    reverted: List[CutSurvivalItem] = []

    if ledger is not None:
        ev_report = evaluate_ledger(ledger)
        after_blocks, after_table_lines = _parse_markdown_blocks(after_text)
        full_after_text = "\n".join(b[3] for b in after_blocks)
        unquoted_after_blocks = [_strip_quoted_spans(b[3]) for b in after_blocks]

        for ev in ev_report.binding:
            leaf = ev.leaf
            if leaf.authority not in BINDING_PROMOTION_AUTHORITIES:
                continue
            p = leaf.payload
            if leaf.kind == "delta":
                fld = p.get("field")
                val = p.get("value")
                if fld == "banned_terms" and isinstance(val, list):
                    for term in val:
                        hit = any(_term_in_text(term, ub) for ub in unquoted_after_blocks)
                        item = CutSurvivalItem(
                            cut_id=leaf.id,
                            kind="banned_term",
                            authority=leaf.authority,
                            target=str(term),
                            survived=not hit,
                            detail="Remained absent in final draft." if not hit else "Re-introduced by human edit.",
                        )
                        (survived if item.survived else reverted).append(item)
                elif fld == "required_terms" and isinstance(val, list):
                    for term in val:
                        present = _term_in_text(term, full_after_text)
                        item = CutSurvivalItem(
                            cut_id=leaf.id,
                            kind="required_term",
                            authority=leaf.authority,
                            target=str(term),
                            survived=present,
                            detail="Retained in final draft." if present else "Removed by human edit.",
                        )
                        (survived if item.survived else reverted).append(item)
                elif isinstance(fld, str) and fld in ALLOWED_PROFILE_OVERRIDE_FIELDS:
                    ok, detail = _check_profile_override_survival(
                        after_text,
                        after_table_lines,
                        after_res.metrics,
                        voice,
                        fld,
                        val,
                    )
                    item = CutSurvivalItem(
                        cut_id=leaf.id,
                        kind="profile_override",
                        authority=leaf.authority,
                        target=f"{fld}={val}",
                        survived=ok,
                        detail=detail,
                    )
                    (survived if item.survived else reverted).append(item)
            elif leaf.kind == "rule":
                for term in p.get("must_avoid", []):
                    hit = any(_term_in_text(term, ub) for ub in unquoted_after_blocks)
                    item = CutSurvivalItem(
                        cut_id=leaf.id,
                        kind="banned_term",
                        authority=leaf.authority,
                        target=str(term),
                        survived=not hit,
                        detail="Remained absent in final draft." if not hit else "Re-introduced by human edit.",
                    )
                    (survived if item.survived else reverted).append(item)
                for term in p.get("must_include", []):
                    present = _term_in_text(term, full_after_text)
                    item = CutSurvivalItem(
                        cut_id=leaf.id,
                        kind="required_term",
                        authority=leaf.authority,
                        target=str(term),
                        survived=present,
                        detail="Retained in final draft." if present else "Removed by human edit.",
                    )
                    (survived if item.survived else reverted).append(item)

    total = len(survived) + len(reverted)
    rate = round(len(survived) / total, 4) if total > 0 else None

    return SurvivalReport(
        lines_added=lines_added,
        lines_removed=lines_removed,
        before_trust_score=before_res.trust_score.to_dict(),
        after_trust_score=after_res.trust_score.to_dict(),
        survived_cuts=survived,
        reverted_cuts=reverted,
        overall_survival_rate=rate,
    )


def mine_rule_candidates(
    memory_dir: Optional[Path] = None,
    *,
    min_articles: int = 2,
) -> MiningReport:
    """Mine recurring binding cuts across *.cuts.json and recurring findings across *.critic.json."""
    if not isinstance(min_articles, int) or isinstance(min_articles, bool) or min_articles < 1:
        raise EvolutionError("INVALID_ARGUMENTS", "min_articles must be a positive integer.")

    base_dir = resolve_memory_dir(memory_dir)
    warnings: List[str] = []
    scanned_ledgers = 0
    scanned_histories = 0

    # Key: (kind, canonical_json_value) -> metadata dict
    buckets: Dict[Tuple[str, str], Dict[str, Any]] = {}
    # Key: (gate, normalized_issue) -> metadata dict
    critic_buckets: Dict[Tuple[str, str], Dict[str, Any]] = {}

    if base_dir.exists() and base_dir.is_dir():
        for cut_path in sorted(base_dir.glob("*.cuts.json")):
            article_id = cut_path.name[: -len(".cuts.json")]
            try:
                ledger = load_ledger(article_id, memory_dir=base_dir)
            except CutValidationError as exc:
                warnings.append(f"Skipped ledger '{cut_path.name}': {exc.message}")
                continue
            scanned_ledgers += 1
            ev_report = evaluate_ledger(ledger)
            voice_name = ledger.base_voice.voice if ledger.base_voice else "executive"

            def _record(kind: str, value: Any, rationale: str, authority: str) -> None:
                try:
                    valid_val = validate_office_rule_value(kind, value)
                except OfficeRulesError:
                    return
                canon_val = valid_val.lower() if isinstance(valid_val, str) else valid_val
                key = (kind, json.dumps(canon_val, sort_keys=True))
                entry = buckets.setdefault(
                    key,
                    {
                        "kind": kind,
                        "value": valid_val,
                        "articles": set(),
                        "voices": set(),
                        "authorities": set(),
                        "rationales": [],
                    },
                )
                entry["articles"].add(ledger.article_id)
                entry["voices"].add(voice_name)
                entry["authorities"].add(authority)
                if rationale and rationale not in entry["rationales"]:
                    entry["rationales"].append(rationale)

            for ev in ev_report.binding:
                leaf = ev.leaf
                if leaf.authority not in BINDING_PROMOTION_AUTHORITIES:
                    continue
                p = leaf.payload
                if leaf.kind == "delta":
                    fld = p.get("field")
                    val = p.get("value")
                    if fld == "banned_terms" and isinstance(val, list):
                        for term in val:
                            _record("banned_term", term, f"Mined recurring banned term '{term}'.", leaf.authority)
                    elif fld == "required_terms" and isinstance(val, list):
                        for term in val:
                            _record("required_term", term, f"Mined recurring required term '{term}'.", leaf.authority)
                    elif isinstance(fld, str) and fld in ALLOWED_PROFILE_OVERRIDE_FIELDS:
                        _record(
                            "profile_override",
                            {"field": fld, "value": val},
                            f"Mined recurring profile override {fld}={val}.",
                            leaf.authority,
                        )
                elif leaf.kind == "rule":
                    instr = str(p.get("instruction") or "").strip()
                    for term in p.get("must_avoid", []):
                        _record("banned_term", term, instr or f"Mined recurring must_avoid '{term}'.", leaf.authority)
                    for term in p.get("must_include", []):
                        _record("required_term", term, instr or f"Mined recurring must_include '{term}'.", leaf.authority)

        for hist_path in sorted(base_dir.glob("*.critic.json")):
            article_id = hist_path.name[: -len(".critic.json")]
            try:
                hist = load_critic_history(article_id, memory_dir=base_dir)
            except CriticError as exc:
                warnings.append(f"Skipped critic history '{hist_path.name}': {exc.message}")
                continue
            scanned_histories += 1
            seen_for_article: Set[Tuple[str, str]] = set()
            for rnd in hist.rounds:
                for f in rnd.blocking_findings:
                    if not isinstance(f, dict):
                        continue
                    gate = str(f.get("gate") or "").strip()
                    issue = str(f.get("issue") or "").strip()
                    fix = str(f.get("fix") or "").strip()
                    if not gate or not issue:
                        continue
                    norm_issue = " ".join(issue.lower().split())
                    ckey = (gate, norm_issue)
                    if ckey in seen_for_article:
                        continue
                    seen_for_article.add(ckey)
                    centry = critic_buckets.setdefault(
                        ckey,
                        {"gate": gate, "issue": issue, "articles": set(), "sample_fix": fix},
                    )
                    centry["articles"].add(hist.article_id)

    hypotheses: List[RuleHypothesis] = []
    used_ids: Set[str] = set()
    for _, entry in sorted(buckets.items(), key=lambda kv: (-len(kv[1]["articles"]), kv[0])):
        articles = sorted(entry["articles"])
        if len(articles) < min_articles:
            continue
        voices = entry["voices"]
        if voices == {"executive"}:
            scope = "executive"
        elif voices == {"technical"}:
            scope = "technical"
        else:
            scope = "all"

        kind = entry["kind"]
        val = entry["value"]
        if kind == "banned_term":
            base_id = _slugify_rule_id("office-ban", str(val))
        elif kind == "required_term":
            base_id = _slugify_rule_id("office-req", str(val))
        elif kind == "profile_override":
            base_id = _slugify_rule_id("office-override", f"{val['field']}-{val['value']}")
        else:
            base_id = _slugify_rule_id("office-rule", str(val))

        rule_id = base_id
        suffix = 2
        while rule_id in used_ids:
            rule_id = f"{base_id[:58]}-{suffix}"
            suffix += 1
        used_ids.add(rule_id)

        severity = "error" if "publisher_policy" in entry["authorities"] else "warning"
        hypotheses.append(
            RuleHypothesis(
                id=rule_id,
                kind=kind,
                voice_scope=scope,
                value=val,
                severity=severity,
                rationale=entry["rationales"][0] if entry["rationales"] else "",
                expected_effect="flag_violation",
                evidence_articles=articles,
                survival_rate=None,
            )
        )

    critic_signals: List[CriticSignal] = []
    for _, centry in sorted(critic_buckets.items(), key=lambda kv: (-len(kv[1]["articles"]), kv[0])):
        articles = sorted(centry["articles"])
        if len(articles) < min_articles:
            continue
        critic_signals.append(
            CriticSignal(
                gate=centry["gate"],
                issue=centry["issue"],
                article_count=len(articles),
                evidence_articles=articles,
                sample_fix=centry["sample_fix"],
            )
        )

    return MiningReport(
        memory_dir=str(base_dir),
        scanned_ledgers=scanned_ledgers,
        scanned_critic_histories=scanned_histories,
        min_articles=min_articles,
        hypotheses=hypotheses,
        critic_signals=critic_signals,
        warnings=warnings,
    )


DEFAULT_MAX_ALLOWED_REGRET = 3
DEFAULT_MIN_SURVIVAL_RATE = 0.75

_ARCHIVE_VOICE_COMMENT_RE = re.compile(r"^\s*<!--\s*glowworm-voice:\s*(executive|technical)\s*-->", re.IGNORECASE)

_BUILTIN_EXECUTIVE_ARCHIVE = """# Detect silent agent persona drift across production models

Security and engineering teams now rely on autonomous agents to decode software, audit systems, and triage incidents. Yet a recent event showed how quickly that trust can break when a model locks down behind the scenes.

A fixed model version no longer guarantees stable agent behavior tomorrow.

Unannounced updates can flip a cautious model into an overly compliant one. To help you understand agent personas and spot drift early, we built an open personality test running on managed serverless containers.

## Five capabilities for continuous persona visibility

We built this workflow as an open base for daily agent checks:

* **Open-ended scenarios.** Agents write short paragraphs across 15 realistic tasks instead of multiple-choice tests.
* **Single-pass scoring.** Our scoring model grades all answers in one pass while generating zero text tokens.
* OCEAN persona profiles. Each run scores 5 traits from 0 to 4 across 32 persona types.
* Hooks for daily alerts. Released under Apache 2.0, the tool lets teams add daily checks and alert engineers.

A built-in container lets you host tests and logs inside a managed serverless runtime so deployment stays repeatable across environments.

## Catching persona shifts before attackers exploit them

Relying on a fixed version assumes identical behavior every day. Put a three-step loop around your agents to catch silent updates early.

Run the 15-prompt check every 24 hours so shifts show up fast. When scores leave your baseline, notify engineers immediately so they can wrap the endpoint in a guardrail or switch to another model family.

Setup takes about 5 minutes with a low-latency model, and your agents can edit the source code to fit your needs.

## Open multi-model checks and enterprise security

Our protocol avoids vendor lock-in across frontier and open-weights models, plugging into existing systems of record in place without data migrations.

Pipelines score via 1 API call or stage UI tests in 2 HTTP requests. Our container runs as a non-root user on port 8080 with IAM permissions and audit logs, and under standard enterprise API terms your customer data stays private.

## Starting small before scaling

Your AI pipelines are only as reliable as the personas inside them. Start with one staging agent and run a 24-hour baseline check today using our open repository and container quickstart documentation.
"""

_BUILTIN_TECHNICAL_ARCHIVE = """# Profiling serverless container cold starts for deterministic verification tools

Cold starts hurt. When I benchmarked our zero-dependency verification CLI on managed serverless containers across 3 regions, the first container build took 210 ms just to print a help line. Most of that latency came from eager module imports rather than actual parsing work.

We needed predictable latency in CI. Teams running deterministic checks on every pull request notice when a lightweight linter behaves like a bloated web server.

## Measuring where startup milliseconds actually go

Before touching code, I profiled Python import timings across 500 cold-start invocations on two minimal container images:

| Image Variant | Cold Start Median | Memory Footprint |
| --- | --- | --- |
| Python 3.12 Slim | 118 ms | 42 MB |
| Distroless Base | 94 ms | 36 MB |

The numbers were blunt. Python spent 68 ms loading optional libraries that our command-line parser never executed during a normal lint pass. Swapping the base image helped, yet cutting unused imports delivered a bigger win on both variants.

```bash
python3 -X importtime -m glowworm lint draft.md 2>&1 | sort -k3 -n | tail -n 10
```

Running `-X importtime` surfaced two culprits right away. First, loading JSON schema helpers at module import time slowed every invocation even when `--json` was disabled. Second, compiling large regex tables dynamically added steady CPU overhead during startup.

## Keeping the verification binary fast by default

We moved optional subcommand imports behind lazy dispatch and kept the entire package strictly on the Python standard library. Image size dropped by 45%. Better still, your CI runners no longer chase transitive package updates or broken wheel builds when a minor runtime patch ships.

Small runtime trade-offs stay worth it here. You give up third-party formatting helpers, and in return every contributor can run the exact same verification command locally in under 100 ms.
"""


@dataclass
class ArchiveArticle:
    article_id: str
    voice: str  # "executive" | "technical"
    text: str


@dataclass
class TargetTransferResult:
    passed: bool
    tested_count: int
    triggered_count: int
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class FalsificationResult:
    passed: bool
    checks_run: List[str]
    failures: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ArticleRegressionItem:
    article_id: str
    voice: str
    baseline_score: int
    candidate_score: int
    baseline_passed: bool
    candidate_passed: bool
    regret: int
    flipped_to_fail: bool
    new_issue_codes: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ArchivedRegressionResult:
    total_articles: int
    regression_count: int
    total_regret: int
    max_single_regret: int
    by_voice: Dict[str, Dict[str, int]]
    articles: List[ArticleRegressionItem]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_articles": self.total_articles,
            "regression_count": self.regression_count,
            "total_regret": self.total_regret,
            "max_single_regret": self.max_single_regret,
            "by_voice": self.by_voice,
            "articles": [a.to_dict() for a in self.articles],
        }


@dataclass
class HypothesisEvaluation:
    hypothesis: RuleHypothesis
    verdict: str  # "PROMOTE_READY" | "NARROW_SCOPE" | "REJECT"
    recommended_scope: Optional[str]
    reasons: List[str]
    target_transfer: TargetTransferResult
    falsification: FalsificationResult
    archived_regression: ArchivedRegressionResult

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "verdict": self.verdict,
            "recommended_scope": self.recommended_scope,
            "reasons": list(self.reasons),
            "hypothesis": self.hypothesis.to_dict(),
            "target_transfer": self.target_transfer.to_dict(),
            "falsification": self.falsification.to_dict(),
            "archived_regression": self.archived_regression.to_dict(),
        }


@dataclass
class PromotionResult:
    rule: OfficeRule
    registry_path: str
    evaluation: HypothesisEvaluation

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "registry_path": self.registry_path,
            "rule": self.rule.to_dict(),
            "evaluation": self.evaluation.to_dict(),
        }


def default_archive_articles() -> List[ArchiveArticle]:
    """Return built-in passing benchmark articles spanning executive and technical voices."""
    return [
        ArchiveArticle(article_id="builtin-executive-concise", voice="executive", text=_BUILTIN_EXECUTIVE_ARCHIVE),
        ArchiveArticle(article_id="builtin-technical-walkthrough", voice="technical", text=_BUILTIN_TECHNICAL_ARCHIVE),
    ]


def load_archive_dir(archive_dir: Path) -> List[ArchiveArticle]:
    """Load archived passing Markdown articles from a directory for FGSE/GUARD regression probing."""
    path = Path(archive_dir)
    if not path.exists() or not path.is_dir():
        raise EvolutionError("ARCHIVE_DIR_NOT_FOUND", f"Archive directory not found: {path}")
    articles: List[ArchiveArticle] = []
    for md_path in sorted(path.glob("*.md")):
        try:
            text = md_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise EvolutionError("ARCHIVE_READ_ERROR", f"Failed to read archive file '{md_path}': {exc}") from exc
        voice = "executive"
        first_line = text.splitlines()[0] if text.splitlines() else ""
        m = _ARCHIVE_VOICE_COMMENT_RE.match(first_line)
        if m:
            voice = m.group(1).lower()
        elif md_path.name.lower().endswith(".technical.md"):
            voice = "technical"
        articles.append(ArchiveArticle(article_id=md_path.stem, voice=voice, text=text))
    if not articles:
        raise EvolutionError("ARCHIVE_EMPTY", f"No .md archive files found in: {path}")
    return articles


def _build_word_count_paragraphs(total_words: int, *, para_size: int = 40) -> str:
    """Build deterministic short-sentence paragraphs summing to exactly `total_words` body words."""
    vocab = ["we", "build", "clear", "cloud", "tools", "for", "your", "team", "scale", "today"]
    paragraphs: List[str] = []
    remaining = max(1, total_words)
    while remaining > 0:
        p_len = min(para_size, remaining)
        sents: List[str] = []
        p_rem = p_len
        while p_rem > 0:
            s_len = min(10, p_rem)
            words = [vocab[i % len(vocab)] for i in range(s_len)]
            words[0] = words[0].capitalize()
            sents.append(" ".join(words) + ".")
            p_rem -= s_len
        paragraphs.append(" ".join(sents))
        remaining -= p_len
    return "# Target Probe\n\n" + "\n\n".join(paragraphs) + "\n"


def _synthesize_target_probe_text(
    hypothesis: RuleHypothesis,
    *,
    baseline_profile: Optional[VoiceProfile] = None,
) -> str:
    """Construct a minimal deterministic draft placed in the (candidate, baseline] band so baseline passes and candidate flags."""
    if hypothesis.kind in ("banned_term", "modern_ai_tic", "wordy_phrase"):
        return f"# Target Probe\n\nOur platform teams evaluated {hypothesis.value} across production workloads.\n"
    if hypothesis.kind == "required_term":
        base = "# Target Probe\n\nOur platform teams deployed resilient container pipelines across regions.\n"
        if _term_in_text(str(hypothesis.value), base):
            return "# Target Probe\n\nAlpha beta gamma delta epsilon zeta.\n"
        return base
    if hypothesis.kind == "profile_override":
        fld = hypothesis.value["field"]
        val = hypothesis.value["value"]
        base_val = getattr(baseline_profile, fld, None) if baseline_profile is not None else None

        if fld == "allow_markdown_tables" and val is False:
            return "# Target Probe\n\n| ColA | ColB |\n| --- | --- |\n| 1 | 2 |\n"
        if fld == "allow_first_person_singular" and val is False:
            return "# Target Probe\n\nI measured container latency across three cloud regions.\n"
        if fld == "allow_exclamation_marks" and val is False:
            return "# Target Probe\n\nLatency dropped fast across regions!\n"
        if fld == "allow_emojis" and val is False:
            return "# Target Probe\n\nDeployment completed cleanly 🚀\n"
        if fld == "max_para_words":
            cand_int = int(val)
            if isinstance(base_val, int) and cand_int < base_val:
                target_w = cand_int + max(1, (base_val - cand_int) // 2)
            else:
                target_w = cand_int + 15
            return "# Target Probe\n\n" + " ".join(["cloud"] * target_w) + ".\n"
        if fld == "max_sentence_words":
            cand_int = int(val)
            if isinstance(base_val, int) and cand_int < base_val:
                target_s = cand_int + max(1, (base_val - cand_int) // 2)
            else:
                target_s = cand_int + 6
            sent = "We " + " ".join(["scale"] * max(1, target_s - 1)) + "."
            return f"# Target Probe\n\n{sent}\n"
        if fld == "soft_max_words":
            cand_int = int(val)
            if isinstance(base_val, int) and cand_int < base_val:
                target_w = cand_int + max(1, (base_val - cand_int) // 2)
                if target_w < 185 and base_val >= 185:
                    target_w = min(base_val, max(185, cand_int + 1))
            else:
                target_w = max(190, cand_int + 40)
            return _build_word_count_paragraphs(target_w)
        if fld == "max_avg_sentence_words":
            cand_f = float(val)
            if isinstance(base_val, (int, float)) and cand_f < float(base_val):
                target_s = min(int(base_val), int(cand_f) + max(1, int((float(base_val) - cand_f) // 2)))
            else:
                target_s = max(25, int(cand_f) + 6)
            sent = "We " + " ".join(["scale"] * max(1, target_s - 1)) + "."
            count = max(10, (190 // max(1, target_s)) + 1)
            return "# Target Probe\n\n" + "\n\n".join([sent] * count) + "\n"
        if fld == "max_avg_para_words":
            cand_f = float(val)
            if isinstance(base_val, (int, float)) and cand_f < float(base_val):
                target_p = min(int(base_val), int(cand_f) + max(1, int((float(base_val) - cand_f) // 2)))
            else:
                target_p = max(25, int(cand_f) + 10)
            count = max(5, (190 // max(1, target_p)) + 1)
            return _build_word_count_paragraphs(target_p * count, para_size=target_p)
        if fld == "max_bullet_block_ratio":
            cand_f = float(val)
            if isinstance(base_val, (int, float)) and cand_f < float(base_val):
                gap = float(base_val) - cand_f
                n_blocks = max(20, min(200, int(math.ceil(2.0 / max(0.005, gap)))))
                n_bullets = max(1, min(n_blocks, int(math.floor(cand_f * n_blocks)) + 1))
                # Ensure rounded bullet_block_ratio (3 decimals) stays strictly in (cand_f, base_val]
                if round(n_bullets / n_blocks, 3) > float(base_val) and n_bullets > 1:
                    n_bullets -= 1
            else:
                n_blocks = 20
                target_r = min(1.0, cand_f + 0.15)
                n_bullets = max(1, min(n_blocks, int(math.ceil(target_r * n_blocks))))
                if round(n_bullets / n_blocks, 3) <= cand_f and n_bullets < n_blocks:
                    n_bullets += 1
            n_paras = n_blocks - n_bullets
            parts = ["# Target Probe"]
            for idx in range(n_paras):
                parts.append(
                    f"Paragraph {idx + 1} explains how our cloud verification service checks production "
                    "deployment latency across multiple regions every morning cleanly."
                )
            for idx in range(n_bullets):
                parts.append(
                    f"* Check {idx + 1}. Verify container startup latency stays predictable across "
                    "multiple production regions during automated rollout windows every day."
                )
            return "\n\n".join(parts) + "\n"
        if fld == "min_sentence_length_cv":
            cand_f = float(val)
            if isinstance(base_val, (int, float)) and cand_f > float(base_val):
                target_cv = (float(base_val) + cand_f) / 2.0
            else:
                target_cv = max(0.0, cand_f - 0.10)
            mean_len = 18
            half_spread = max(0, min(mean_len - 4, int(round(target_cv * mean_len / 1.044))))
            short_len = mean_len - half_spread
            long_len = mean_len + half_spread
            vocab = ["we", "build", "clear", "cloud", "tools", "for", "your", "team", "scale", "today"]
            sents: List[str] = []
            for idx in range(12):
                slen = short_len if idx % 2 == 0 else long_len
                words = [vocab[(j + idx) % len(vocab)] for j in range(slen)]
                words[0] = words[0].capitalize()
                sents.append(" ".join(words) + ".")
            paras = [" ".join(sents[i : i + 3]) for i in range(0, len(sents), 3)]
            return "# Target Probe\n\n" + "\n\n".join(paras) + "\n"
    return _BUILTIN_EXECUTIVE_ARCHIVE


def _applicable_voices(voice_scope: str) -> Tuple[str, ...]:
    if voice_scope == "executive":
        return ("executive",)
    if voice_scope == "technical":
        return ("technical",)
    return ("executive", "technical")


def _run_target_transfer_probe(
    hypothesis: RuleHypothesis,
    baseline_reg: OfficeRulesRegistry,
    candidate_reg: OfficeRulesRegistry,
    target_texts: Optional[List[str]] = None,
) -> TargetTransferResult:
    voices = _applicable_voices(hypothesis.voice_scope)
    triggered = 0
    tested = 0
    total_probes = len(target_texts) if target_texts else 1

    if target_texts:
        for text in target_texts:
            fired_on_text = False
            for v in voices:
                tested += 1
                base_res = analyze_markdown(text, voice=v, office_rules=baseline_reg)
                cand_res = analyze_markdown(text, voice=v, office_rules=candidate_reg)
                if (
                    len(cand_res.issues) > len(base_res.issues)
                    or cand_res.trust_score.score < base_res.trust_score.score
                    or (base_res.passed and not cand_res.passed)
                ):
                    fired_on_text = True
                    break
            if fired_on_text:
                triggered += 1
    else:
        fired = False
        for v in voices:
            tested += 1
            base_prof = apply_office_profile_overrides(resolve_voice_profile(voice=v), baseline_reg)
            text = _synthesize_target_probe_text(hypothesis, baseline_profile=base_prof)
            base_res = analyze_markdown(text, voice=v, office_rules=baseline_reg)
            cand_res = analyze_markdown(text, voice=v, office_rules=candidate_reg)
            if (
                len(cand_res.issues) > len(base_res.issues)
                or cand_res.trust_score.score < base_res.trust_score.score
                or (base_res.passed and not cand_res.passed)
            ):
                fired = True
                break
        if fired:
            triggered = 1

    passed = triggered > 0
    detail = (
        f"Rule fired on {triggered}/{total_probes} target probe(s)."
        if passed
        else "Rule produced no new issue or score delta on any target probe."
    )
    return TargetTransferResult(passed=passed, tested_count=tested, triggered_count=triggered, detail=detail)


def _run_falsification_probe(
    hypothesis: RuleHypothesis,
    baseline_reg: OfficeRulesRegistry,
    candidate_reg: OfficeRulesRegistry,
) -> FalsificationResult:
    checks: List[str] = []
    failures: List[str] = []
    probe_voice = "technical" if hypothesis.voice_scope == "technical" else "executive"

    if hypothesis.kind in ("banned_term", "modern_ai_tic", "wordy_phrase"):
        term = str(hypothesis.value).strip()
        checks.append("min_length_safety")
        if " " not in term and len(term) < 3:
            failures.append(f"Single-token term '{term}' is shorter than 3 characters (high false-positive hazard).")

        checks.append("direct_quote_exemption")
        quoted_doc = f'# Quote Control\n\n"Teams cited {term} in the briefing," said Maria Silva.\n'
        base_q = analyze_markdown(quoted_doc, voice=probe_voice, office_rules=baseline_reg)
        cand_q = analyze_markdown(quoted_doc, voice=probe_voice, office_rules=candidate_reg)
        if len(cand_q.issues) > len(base_q.issues):
            failures.append(f"Rule falsely triggered inside direct double quotes for '{term}'.")

        if term.isalnum():
            checks.append("word_boundary_safety")
            embedded_doc = f"# Boundary Control\n\nTeams built pre{term}ing pipelines cleanly.\n"
            base_b = analyze_markdown(embedded_doc, voice=probe_voice, office_rules=baseline_reg)
            cand_b = analyze_markdown(embedded_doc, voice=probe_voice, office_rules=candidate_reg)
            if len(cand_b.issues) > len(base_b.issues):
                failures.append(f"Rule falsely matched substring inside 'pre{term}ing'.")

    if hypothesis.voice_scope in ("executive", "technical"):
        checks.append("voice_scope_isolation")
        other_voice = "technical" if hypothesis.voice_scope == "executive" else "executive"
        target_doc = _synthesize_target_probe_text(hypothesis)
        base_iso = analyze_markdown(target_doc, voice=other_voice, office_rules=baseline_reg)
        cand_iso = analyze_markdown(target_doc, voice=other_voice, office_rules=candidate_reg)
        if len(cand_iso.issues) != len(base_iso.issues) or cand_iso.trust_score.score != base_iso.trust_score.score:
            failures.append(
                f"Rule scoped to '{hypothesis.voice_scope}' leaked into '{other_voice}' mode."
            )

    return FalsificationResult(passed=(len(failures) == 0), checks_run=checks, failures=failures)


def _run_archived_regression_probe(
    archives: List[ArchiveArticle],
    baseline_reg: OfficeRulesRegistry,
    candidate_reg: OfficeRulesRegistry,
) -> ArchivedRegressionResult:
    items: List[ArticleRegressionItem] = []
    by_voice: Dict[str, Dict[str, int]] = {}

    for art in archives:
        base_res = analyze_markdown(art.text, voice=art.voice, office_rules=baseline_reg)
        cand_res = analyze_markdown(art.text, voice=art.voice, office_rules=candidate_reg)
        base_score = base_res.trust_score.score
        cand_score = cand_res.trust_score.score
        regret = max(0, base_score - cand_score)
        flipped = base_res.passed and (not cand_res.passed)
        base_codes = [i.code for i in base_res.issues]
        new_codes: List[str] = []
        remaining_base = list(base_codes)
        for iss in cand_res.issues:
            if iss.code in remaining_base:
                remaining_base.remove(iss.code)
            else:
                new_codes.append(iss.code)

        items.append(
            ArticleRegressionItem(
                article_id=art.article_id,
                voice=art.voice,
                baseline_score=base_score,
                candidate_score=cand_score,
                baseline_passed=base_res.passed,
                candidate_passed=cand_res.passed,
                regret=regret,
                flipped_to_fail=flipped,
                new_issue_codes=new_codes,
            )
        )

        vs = by_voice.setdefault(
            art.voice,
            {"articles": 0, "regressions": 0, "total_regret": 0, "max_regret": 0},
        )
        vs["articles"] += 1
        if flipped:
            vs["regressions"] += 1
        vs["total_regret"] += regret
        vs["max_regret"] = max(vs["max_regret"], regret)

    return ArchivedRegressionResult(
        total_articles=len(items),
        regression_count=sum(1 for i in items if i.flipped_to_fail),
        total_regret=sum(i.regret for i in items),
        max_single_regret=max((i.regret for i in items), default=0),
        by_voice=by_voice,
        articles=items,
    )


def evaluate_hypothesis(
    hypothesis: RuleHypothesis,
    *,
    archive_articles: Optional[List[ArchiveArticle]] = None,
    target_texts: Optional[List[str]] = None,
    baseline_registry: Optional[OfficeRulesRegistry] = None,
    max_allowed_regret: int = DEFAULT_MAX_ALLOWED_REGRET,
    min_survival_rate: float = DEFAULT_MIN_SURVIVAL_RATE,
) -> HypothesisEvaluation:
    """Evaluate a RuleHypothesis through FGSE target-transfer, falsification, and GUARD archived-regression probes."""
    if not isinstance(max_allowed_regret, int) or isinstance(max_allowed_regret, bool) or max_allowed_regret < 0:
        raise EvolutionError("INVALID_ARGUMENTS", "max_allowed_regret must be a non-negative integer.")
    if (
        not isinstance(min_survival_rate, (int, float))
        or isinstance(min_survival_rate, bool)
        or not math.isfinite(min_survival_rate)
        or not (0.0 <= float(min_survival_rate) <= 1.0)
    ):
        raise EvolutionError("INVALID_ARGUMENTS", "min_survival_rate must be a finite number between 0.0 and 1.0.")

    archives = archive_articles if archive_articles is not None else default_archive_articles()
    if not archives:
        raise EvolutionError("ARCHIVE_EMPTY", "At least one archived article is required for regression probing.")

    base_reg = baseline_registry if baseline_registry is not None else OfficeRulesRegistry.empty()
    cand_rule = hypothesis.to_office_rule()
    cand_reg = base_reg.with_candidate_rule(cand_rule)

    target_res = _run_target_transfer_probe(hypothesis, base_reg, cand_reg, target_texts=target_texts)
    falsif_res = _run_falsification_probe(hypothesis, base_reg, cand_reg)
    arch_res = _run_archived_regression_probe(archives, base_reg, cand_reg)

    reasons: List[str] = []
    if not target_res.passed:
        reasons.append("NO_TARGET_EFFECT")
    if not falsif_res.passed:
        reasons.append("FALSIFIED")
    if hypothesis.survival_rate is not None and hypothesis.survival_rate < min_survival_rate:
        reasons.append("LOW_SURVIVAL_RATE")
    if arch_res.regression_count > 0:
        reasons.append("ARCHIVED_REGRESSION")
    if arch_res.max_single_regret > max_allowed_regret:
        reasons.append("EXCESS_REGRET")

    recommended_scope: Optional[str] = None
    if (
        hypothesis.voice_scope == "all"
        and target_res.passed
        and falsif_res.passed
        and "LOW_SURVIVAL_RATE" not in reasons
        and (arch_res.regression_count > 0 or arch_res.max_single_regret > max_allowed_regret)
    ):
        # GUARD scope rescue: check if narrowing to executive or technical eliminates all regressions
        clean_scopes: List[str] = []
        for candidate_scope in ("executive", "technical"):
            stats = arch_res.by_voice.get(candidate_scope)
            if (
                stats is not None
                and stats["articles"] > 0
                and stats["regressions"] == 0
                and stats["max_regret"] <= max_allowed_regret
            ):
                clean_scopes.append(candidate_scope)
        if len(clean_scopes) == 1:
            recommended_scope = clean_scopes[0]

    if not reasons:
        verdict = "PROMOTE_READY"
    elif recommended_scope is not None:
        verdict = "NARROW_SCOPE"
    else:
        verdict = "REJECT"

    return HypothesisEvaluation(
        hypothesis=hypothesis,
        verdict=verdict,
        recommended_scope=recommended_scope,
        reasons=reasons,
        target_transfer=target_res,
        falsification=falsif_res,
        archived_regression=arch_res,
    )


def promote_hypothesis(
    hypothesis: RuleHypothesis,
    *,
    approved: bool = False,
    registry_path: Optional[Path] = None,
    archive_articles: Optional[List[ArchiveArticle]] = None,
    target_texts: Optional[List[str]] = None,
    max_allowed_regret: int = DEFAULT_MAX_ALLOWED_REGRET,
    min_survival_rate: float = DEFAULT_MIN_SURVIVAL_RATE,
) -> PromotionResult:
    """Re-verify all FGSE + GUARD probes and persist an approved rule to office_rules.json."""
    if not approved:
        raise EvolutionError(
            "APPROVAL_REQUIRED",
            "Promoting a permanent office rule requires explicit human approval (approved=True / --approve).",
        )

    registry = load_office_rules(path=registry_path)
    prior_rollbacks: List[Dict[str, Any]] = []
    for existing in registry.rules:
        if existing.id == hypothesis.id:
            if existing.status == "active":
                raise EvolutionError(
                    "DUPLICATE_RULE_ID",
                    f"Active office rule '{hypothesis.id}' already exists in registry.",
                )
            # Preserve prior rollback audit records if a rolled-back ID is re-promoted
            prior_rollbacks.extend(existing.provenance.get("prior_rollbacks", []))
            prior_rollbacks.append(
                {
                    "promoted_at": existing.provenance.get("promoted_at"),
                    "rolled_back_at": existing.provenance.get("rolled_back_at"),
                    "rollback_reason": existing.provenance.get("rollback_reason"),
                }
            )

    evaluation = evaluate_hypothesis(
        hypothesis,
        archive_articles=archive_articles,
        target_texts=target_texts,
        baseline_registry=registry,
        max_allowed_regret=max_allowed_regret,
        min_survival_rate=min_survival_rate,
    )
    if evaluation.verdict != "PROMOTE_READY":
        scope_hint = (
            f" Recommended scope narrowing: '{evaluation.recommended_scope}'."
            if evaluation.recommended_scope
            else ""
        )
        raise EvolutionError(
            "PROMOTION_BLOCKED",
            (
                f"Hypothesis '{hypothesis.id}' did not pass FGSE/GUARD gates "
                f"(verdict={evaluation.verdict}, reasons={evaluation.reasons}).{scope_hint}"
            ),
        )

    provenance: Dict[str, Any] = {
        "hypothesis_id": hypothesis.id,
        "evidence_articles": list(hypothesis.evidence_articles),
        "survival_rate": hypothesis.survival_rate,
        "total_regret": evaluation.archived_regression.total_regret,
        "max_single_regret": evaluation.archived_regression.max_single_regret,
        "archive_count": evaluation.archived_regression.total_articles,
        "promoted_at": _utc_now_iso(),
    }
    if prior_rollbacks:
        provenance["prior_rollbacks"] = prior_rollbacks
    new_rule = hypothesis.to_office_rule(provenance=provenance)
    updated_registry = registry.with_candidate_rule(new_rule)
    saved_path = save_office_rules(updated_registry, path=registry_path)

    return PromotionResult(
        rule=new_rule,
        registry_path=str(saved_path),
        evaluation=evaluation,
    )


def rollback_office_rule(
    rule_id: str,
    *,
    registry_path: Optional[Path] = None,
    reason: Optional[str] = None,
) -> OfficeRule:
    """Deactivate a promoted office rule while preserving full audit provenance."""
    registry = load_office_rules(path=registry_path)
    target_rule: Optional[OfficeRule] = None
    for r in registry.rules:
        if r.id == rule_id:
            target_rule = r
            break
    if target_rule is None:
        raise EvolutionError("RULE_NOT_FOUND", f"Office rule '{rule_id}' not found in registry.")
    if target_rule.status == "rolled_back":
        raise EvolutionError("ALREADY_ROLLED_BACK", f"Office rule '{rule_id}' is already rolled back.")

    target_rule.status = "rolled_back"
    target_rule.provenance["rolled_back_at"] = _utc_now_iso()
    if reason and reason.strip():
        target_rule.provenance["rollback_reason"] = reason.strip()

    save_office_rules(registry, path=registry_path)
    return target_rule

