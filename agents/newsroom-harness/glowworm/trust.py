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
"""Deterministic trust verification engine for Glowworm V2.

Covers standalone trust scans (privacy/secret leaks, high-precision exclusionary bias,
modern AI syntactic tics, cross-section repeated metrics, unattributed source copying)
and Lifted Evidence Cuts ledger verification.
"""

from __future__ import annotations

import math
import re
from typing import Dict, List, Optional, Set, Tuple

from .cuts import CutLedger, EffectiveProfileResult, EvaluationReport, evaluate_ledger, resolve_effective_profile
from .office_rules import OfficeRulesRegistry
from .profiles import VoiceProfile
from .rules import (
    BIAS_EXCLUSIONARY_PATTERNS,
    MAX_AIR_QUOTES_PER_1K,
    MAX_CONSECUTIVE_TRIPLET_PARAGRAPHS,
    MAX_EM_DASHES_PER_1K,
    MAX_TRIPLETS_PER_1K,
    MIN_AIR_QUOTES_FOR_WARNING,
    MIN_EM_DASHES_FOR_WARNING,
    MIN_TRANSITION_CRUTCHES_FOR_WARNING,
    MIN_TRIPLETS_FOR_WARNING,
    MODERN_AI_TIC_PATTERNS,
    PLACEHOLDER_EMAIL_DOMAINS,
    PLACEHOLDER_SECRET_MARKERS,
    PRIVACY_EMAIL_RE,
    PRIVACY_INTERNAL_LINK_PATTERNS,
    PRIVACY_SECRET_PATTERNS,
    PRIVACY_SSN_RE,
    TRANSITION_CRUTCH_RE,
)
from .scoring import LintIssue


COPY_SHINGLE_WORDS = 10

_QUOTED_SPAN_RE = re.compile(r'(?:"[^"]*"|“[^”]*”)')
_SHINGLE_WORD_RE = re.compile(r"[a-z0-9]+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘(\[])")
_INLINE_CODE_RE = re.compile(r"`[^`]+`")
_WORD_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")
_QUOTE_ATTRIBUTION_RE = re.compile(
    r"\b(?:said|says|noted|notes|wrote|explained|explains|argued|argues|"
    r"added|asked|asks|replied|replies|told|quoted|quotes|according to)\b|\b(?:reads|writes)\s*:",
    re.IGNORECASE,
)
_TITLE_CASE_MINOR_WORDS = frozenset({
    "a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "with",
})
_TRIPLET_TOK = r"[A-Za-z0-9]+(?:[.'’\-/][A-Za-z0-9]+)*"
_TRIPLET_RE = re.compile(
    rf"\b{_TRIPLET_TOK}(?:\s+{_TRIPLET_TOK}){{0,4}},\s+"
    rf"{_TRIPLET_TOK}(?:\s+{_TRIPLET_TOK}){{0,4}},\s+"
    rf"(?:and|or)\s+{_TRIPLET_TOK}(?:\s+{_TRIPLET_TOK}){{0,4}}\b",
    re.IGNORECASE,
)

_UNIT_CANONICAL_MAP: Dict[str, str] = {
    "ms": "ms",
    "us": "us",
    "µs": "us",
    "s": "second",
    "sec": "second",
    "secs": "second",
    "second": "second",
    "seconds": "second",
    "min": "minute",
    "mins": "minute",
    "minute": "minute",
    "minutes": "minute",
    "hr": "hour",
    "hrs": "hour",
    "hour": "hour",
    "hours": "hour",
    "day": "day",
    "days": "day",
    "week": "week",
    "weeks": "week",
    "month": "month",
    "months": "month",
    "year": "year",
    "years": "year",
    "token": "token",
    "tokens": "token",
    "pass": "pass",
    "passes": "pass",
    "kb": "kb",
    "mb": "mb",
    "gb": "gb",
    "tb": "tb",
    "pb": "pb",
    "k": "thousand",
    "thousand": "thousand",
    "m": "million",
    "million": "million",
    "b": "billion",
    "billion": "billion",
    "t": "trillion",
    "trillion": "trillion",
}

_NUM_TOKEN = r"\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?"
_PERCENT_RE = re.compile(rf"\b({_NUM_TOKEN})\s*%")
_MULTIPLIER_RE = re.compile(rf"\b({_NUM_TOKEN})\s*x\b", re.IGNORECASE)
_CURRENCY_RE = re.compile(
    rf"\$({_NUM_TOKEN})\s*(k|m|b|t|thousand|million|billion|trillion)?\b",
    re.IGNORECASE,
)
_PORT_RE = re.compile(r"\bport\s+(\d{2,5})\b", re.IGNORECASE)
_UNIT_METRIC_RE = re.compile(
    rf"\b({_NUM_TOKEN})\s*(us|(?i:ms|µs|seconds?|secs?|minutes?|mins?|hours?|hrs?|"
    r"days?|weeks?|months?|years?|tokens?|passes?|kb|mb|gb|tb|pb|million|billion|trillion|thousand))\b"
)


def _strip_quoted_spans(text: str) -> str:
    return _QUOTED_SPAN_RE.sub(" ", text)


def _strip_inline_code_and_markdown(raw_b: str) -> str:
    """Strip inline backtick code spans and markdown links/emphasis while keeping prose text and quotes."""
    s = _INLINE_CODE_RE.sub(" ", raw_b)
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"[*_~]", "", s)
    return s.strip()


def _normalize_number(num_str: str) -> str:
    cleaned = num_str.replace(",", "")
    if "." in cleaned:
        cleaned = cleaned.rstrip("0").rstrip(".")
    return cleaned or "0"


def extract_quantified_metrics(text: str) -> List[Tuple[str, str, str]]:
    """Extract unit-bearing quantified metrics as (normalized_num, canonical_unit, raw_match)."""
    found: List[Tuple[int, str, str, str]] = []
    currency_spans: List[Tuple[int, int]] = []

    for m in _PERCENT_RE.finditer(text):
        found.append((m.start(), _normalize_number(m.group(1)), "%", m.group(0)))
    for m in _MULTIPLIER_RE.finditer(text):
        found.append((m.start(), _normalize_number(m.group(1)), "x", m.group(0)))
    for m in _CURRENCY_RE.finditer(text):
        currency_spans.append(m.span())
        scale = _UNIT_CANONICAL_MAP.get((m.group(2) or "").lower(), "")
        unit = f"${scale}" if scale else "$"
        found.append((m.start(), _normalize_number(m.group(1)), unit, m.group(0)))
    for m in _PORT_RE.finditer(text):
        found.append((m.start(), _normalize_number(m.group(1)), "port", m.group(0)))
    for m in _UNIT_METRIC_RE.finditer(text):
        if any(m.start() < oe and m.end() > os for os, oe in currency_spans):
            continue
        raw_unit = m.group(2).lower()
        unit = _UNIT_CANONICAL_MAP.get(raw_unit, raw_unit)
        found.append((m.start(), _normalize_number(m.group(1)), unit, m.group(0)))

    found.sort(key=lambda item: item[0])
    return [(num, unit, raw) for _, num, unit, raw in found]


def _is_placeholder_secret(token: str) -> bool:
    upper = token.upper()
    return any(marker in upper for marker in PLACEHOLDER_SECRET_MARKERS)


def check_privacy_leaks(raw_text: str) -> List[LintIssue]:
    """Scan all raw draft lines (including code blocks and quotes) for internal links, PII, and secrets."""
    issues: List[LintIssue] = []

    for line_no, line in enumerate(raw_text.splitlines(), start=1):
        matched_spans: List[Tuple[int, int]] = []

        # 1. Internal links & handles
        for pat, label in PRIVACY_INTERNAL_LINK_PATTERNS:
            for m in re.finditer(pat, line):
                s, e = m.span()
                if any(s >= ms and e <= me for ms, me in matched_spans):
                    continue
                matched_spans.append((s, e))
                issues.append(
                    LintIssue(
                        code="PRIVACY_LEAK",
                        severity="error",
                        line=line_no,
                        excerpt=m.group(0),
                        message=f"Potential internal link/handle leak ({label}): '{m.group(0)}'. Remove internal references before publishing.",
                    )
                )

        # 2. Non-placeholder emails
        for m in PRIVACY_EMAIL_RE.finditer(line):
            email = m.group(1)
            domain = m.group(2).lower()
            if domain in PLACEHOLDER_EMAIL_DOMAINS:
                continue
            issues.append(
                LintIssue(
                    code="PRIVACY_LEAK",
                    severity="error",
                    line=line_no,
                    excerpt=email,
                    message=f"Potential email/PII leak: '{email}'. Remove personal or corporate emails (or use an example.com placeholder).",
                )
            )

        # 3. SSN
        for m in PRIVACY_SSN_RE.finditer(line):
            issues.append(
                LintIssue(
                    code="PRIVACY_LEAK",
                    severity="error",
                    line=line_no,
                    excerpt=m.group(0),
                    message="Potential US SSN / PII pattern detected. Remove sensitive identifiers before publishing.",
                )
            )

        # 4. Secrets & API keys
        for pat, label in PRIVACY_SECRET_PATTERNS:
            for m in re.finditer(pat, line):
                token = m.group(0)
                if _is_placeholder_secret(token):
                    continue
                redacted = token[:8] + "..." if len(token) > 12 else token
                issues.append(
                    LintIssue(
                        code="PRIVACY_LEAK",
                        severity="error",
                        line=line_no,
                        excerpt=redacted,
                        message=f"Potential secret/credential leak ({label}) detected. Rotate/remove credentials immediately.",
                    )
                )

    return issues


def check_bias_language(blocks: List[Tuple[int, str, str, str]]) -> List[LintIssue]:
    """Check unquoted body blocks for high-precision exclusionary or biased idioms."""
    issues: List[LintIssue] = []
    for line_no, kind, _, clean_b in blocks:
        if kind == "heading":
            continue
        unquoted = _strip_quoted_spans(clean_b)
        for pat, label in BIAS_EXCLUSIONARY_PATTERNS:
            if re.search(pat, unquoted, flags=re.IGNORECASE):
                issues.append(
                    LintIssue(
                        code="BIAS_OR_EXCLUSIONARY_LANGUAGE",
                        severity="error",
                        line=line_no,
                        excerpt=label,
                        message=f"Exclusionary or biased phrasing '{label}' detected. Replace with inclusive, precise engineering terminology.",
                    )
                )
    return issues


def check_modern_ai_tics(blocks: List[Tuple[int, str, str, str]], total_words: int) -> List[LintIssue]:
    """Flag modern LLM structural/syntactic clichés, transition crutches, and excessive em-dash cadence."""
    issues: List[LintIssue] = []
    em_dash_count = 0
    crutch_hits: List[Tuple[int, str]] = []
    multi_em_dash_hits: List[Tuple[int, str]] = []

    for line_no, kind, raw_b, _ in blocks:
        if kind == "heading":
            continue
        unquoted = _strip_quoted_spans(_strip_inline_code_and_markdown(raw_b))
        em_dash_count += unquoted.count("—")
        for pat, label, case_sensitive in MODERN_AI_TIC_PATTERNS:
            flags = 0 if case_sensitive else re.IGNORECASE
            m = re.search(pat, unquoted, flags=flags)
            if m:
                issues.append(
                    LintIssue(
                        code="MODERN_AI_TIC",
                        severity="warning",
                        line=line_no,
                        excerpt=m.group(0).strip(),
                        message=f"Modern AI syntactic tic detected ({label}). State the concrete point directly.",
                    )
                )

        for sent in _SENTENCE_SPLIT_RE.split(unquoted):
            s_clean = sent.strip()
            if s_clean.count("—") >= 2:
                multi_em_dash_hits.append((line_no, s_clean))

        for cm in TRANSITION_CRUTCH_RE.finditer(unquoted):
            crutch_hits.append((line_no, cm.group(1)))

    if len(crutch_hits) >= MIN_TRANSITION_CRUTCHES_FOR_WARNING:
        samples = ", ".join(dict.fromkeys(label for _, label in crutch_hits))
        issues.append(
            LintIssue(
                code="MODERN_AI_TIC",
                severity="warning",
                line=crutch_hits[0][0],
                excerpt=f"{len(crutch_hits)} transition crutches ({samples})",
                message=(
                    f"Stacked formal transition crutches detected ({len(crutch_hits)} uses: {samples}). "
                    "Connect ideas through concrete logical progression instead of mechanical transitions."
                ),
            )
        )

    em_density_flagged = False
    if total_words > 0 and em_dash_count >= MIN_EM_DASHES_FOR_WARNING:
        em_per_1k = round(em_dash_count / (total_words / 1000.0), 1)
        if em_per_1k > MAX_EM_DASHES_PER_1K:
            em_density_flagged = True
            multi_note = (
                f"; {len(multi_em_dash_hits)} multi-em-dash sentence(s)"
                if multi_em_dash_hits
                else ""
            )
            issues.append(
                LintIssue(
                    code="MODERN_AI_TIC",
                    severity="warning",
                    line=multi_em_dash_hits[0][0] if multi_em_dash_hits else None,
                    excerpt=f"{em_dash_count} em-dashes ({em_per_1k}/1k words)",
                    message=(
                        f"Excessive em-dash cadence ({em_dash_count} em-dashes; {em_per_1k}/1k words, "
                        f"threshold <= {MAX_EM_DASHES_PER_1K}/1k{multi_note}). Use crisp periods or commas."
                    ),
                )
            )

    if not em_density_flagged:
        for line_no, s_clean in multi_em_dash_hits:
            issues.append(
                LintIssue(
                    code="MODERN_AI_TIC",
                    severity="warning",
                    line=line_no,
                    excerpt=s_clean[:80] + ("..." if len(s_clean) > 80 else ""),
                    message=(
                        "Multi-em-dash sentence detected (>= 2 em-dashes in one sentence). "
                        "Break nested asides into crisp sentences or commas."
                    ),
                )
            )
    return issues


def _is_scare_quote_span(span: str) -> bool:
    """Return True if a short quoted span looks like an editorial scare/air quote rather than a char, number, or title."""
    inner = span.strip(" ,.;:!?()[]{}")
    if len(inner) <= 1:
        return False
    words = _WORD_TOKEN_RE.findall(inner)
    if not (1 <= len(words) <= 3):
        return False
    alpha_words = [w for w in words if any(ch.isalpha() for ch in w)]
    if not alpha_words or not any(sum(ch.isalpha() for ch in w) >= 2 for w in alpha_words):
        return False
    if all(w.isupper() for w in alpha_words):
        return False
    if alpha_words[0][0].isupper() and all(
        w[0].isupper() or w.lower() in _TITLE_CASE_MINOR_WORDS for w in alpha_words
    ):
        return False
    return True


def check_air_quote_overuse(
    blocks: List[Tuple[int, str, str, str]],
    total_words: int,
    *,
    pinned_quotes: Optional[List[str]] = None,
) -> List[LintIssue]:
    """Flag saturated unattributed short scare-quote spans while exempting chars, numbers, titles, and attributed/pinned quotes."""
    if total_words <= 0:
        return []
    pinned = pinned_quotes or []
    hits: List[Tuple[int, str]] = []

    for line_no, kind, raw_b, _ in blocks:
        if kind == "heading":
            continue
        prose_without_code = _strip_inline_code_and_markdown(raw_b)
        for m in _DOUBLE_QUOTE_EXTRACT_RE.finditer(prose_without_code):
            val = m.group(1) if m.group(1) is not None else m.group(2)
            span = val.strip() if val else ""
            if not span or not _is_scare_quote_span(span):
                continue
            win_start = max(0, m.start() - 50)
            win_end = min(len(prose_without_code), m.end() + 50)
            local_window = prose_without_code[win_start:m.start()] + " " + prose_without_code[m.end():win_end]
            if _QUOTE_ATTRIBUTION_RE.search(local_window):
                continue
            if pinned and any(_matches_pinned_quote(span, pq) for pq in pinned):
                continue
            hits.append((line_no, span))

    if len(hits) >= MIN_AIR_QUOTES_FOR_WARNING:
        rate_per_1k = round(len(hits) / (total_words / 1000.0), 1)
        if rate_per_1k > MAX_AIR_QUOTES_PER_1K:
            samples = ", ".join(f'"{s}"' for _, s in hits[:4])
            return [
                LintIssue(
                    code="AIR_QUOTE_OVERUSE",
                    severity="warning",
                    line=hits[0][0],
                    excerpt=f"{len(hits)} scare quotes ({rate_per_1k}/1k words): {samples}",
                    message=(
                        f"Excessive unattributed scare/air quotes ({len(hits)} uses; {rate_per_1k}/1k words, "
                        f"threshold <= {MAX_AIR_QUOTES_PER_1K}/1k). Commit to the exact term or define it plainly."
                    ),
                )
            ]
    return []


def check_triplet_overuse(blocks: List[Tuple[int, str, str, str]], total_words: int) -> List[LintIssue]:
    """Flag saturated 'X, Y, and Z' triads or >= 3 consecutive prose paragraphs containing triplets."""
    total_triplets = 0
    first_line: Optional[int] = None
    consec_paras = 0
    max_consec_paras = 0
    streak_start_line: Optional[int] = None
    best_streak_line: Optional[int] = None
    samples: List[str] = []

    for line_no, kind, raw_b, _ in blocks:
        if kind == "heading":
            consec_paras = 0
            streak_start_line = None
            continue
        unquoted = _strip_quoted_spans(_strip_inline_code_and_markdown(raw_b))
        matches = [m.group(0).strip() for m in _TRIPLET_RE.finditer(unquoted)]
        if matches:
            total_triplets += len(matches)
            if first_line is None:
                first_line = line_no
            for ex in matches:
                if len(samples) < 3:
                    samples.append(ex)
        if kind == "paragraph":
            if matches:
                if consec_paras == 0:
                    streak_start_line = line_no
                consec_paras += 1
                if consec_paras > max_consec_paras:
                    max_consec_paras = consec_paras
                    best_streak_line = streak_start_line
            else:
                consec_paras = 0
                streak_start_line = None
        else:
            consec_paras = 0
            streak_start_line = None

    rate_per_1k = round(total_triplets / (total_words / 1000.0), 1) if total_words > 0 else 0.0
    dense_hit = total_words > 0 and total_triplets >= MIN_TRIPLETS_FOR_WARNING and rate_per_1k > MAX_TRIPLETS_PER_1K
    streak_hit = max_consec_paras >= MAX_CONSECUTIVE_TRIPLET_PARAGRAPHS

    if dense_hit or streak_hit:
        line_ref = best_streak_line if (streak_hit and not dense_hit) else first_line
        sample_note = f" (e.g., '{samples[0]}')" if samples else ""
        return [
            LintIssue(
                code="TRIPLET_OVERUSE",
                severity="warning",
                line=line_ref,
                excerpt=f"{total_triplets} triplets ({rate_per_1k}/1k words, max streak {max_consec_paras} paras)",
                message=(
                    f"Formulaic rule-of-three triplet saturation ({total_triplets} triads, {rate_per_1k}/1k words, "
                    f"max consecutive paragraphs: {max_consec_paras}){sample_note}. "
                    "Vary list lengths (two concrete examples or a single focused claim) instead of stacking X, Y, and Z."
                ),
            )
        ]
    return []


MAX_BOLD_COLON_LEADS = 3
_BOLD_COLON_LEAD_RE = re.compile(
    r"^\s*\*\*[^*\n]{1,200}:\*\*\s+\S|^\s*\*\*[^*\n]{1,200}\*\*:\s+\S"
)


def check_bold_colon_lead_overuse(blocks: List[Tuple[int, str, str, str]]) -> List[LintIssue]:
    """Flag repetitive '**intro:** explanation' lead-in blocks across paragraphs and bullets."""
    hits: List[Tuple[int, str]] = []
    for line_no, kind, raw_b, clean_b in blocks:
        if kind == "heading":
            continue
        if _BOLD_COLON_LEAD_RE.match(raw_b):
            hits.append((line_no, clean_b[:70]))
    if len(hits) > MAX_BOLD_COLON_LEADS:
        first_line, sample = hits[0]
        return [
            LintIssue(
                code="BOLD_COLON_LEAD_OVERUSE",
                severity="warning",
                line=first_line,
                excerpt=f"{len(hits)} bold-colon leads (e.g., '{sample}')",
                message=(
                    f"Repetitive '**intro:** explanation' pattern appears {len(hits)} times "
                    f"(max recommended: {MAX_BOLD_COLON_LEADS}). Vary lead-ins using '**Intro.** Deep dive...', "
                    "'Intro. Deep dive...', or flowing narrative paragraphs."
                ),
            )
        ]
    return []


def check_repeated_statistics(blocks: List[Tuple[int, str, str, str]]) -> List[LintIssue]:
    """Flag identical unit-bearing quantified metrics repeated across distinct heading sections."""
    issues: List[LintIssue] = []
    section_idx = 0
    seen: Dict[Tuple[str, str], Tuple[int, int, str]] = {}  # (num, unit) -> (first_section, first_line, raw)
    flagged_keys: Set[Tuple[str, str]] = set()

    for line_no, kind, _, clean_b in blocks:
        if kind == "heading":
            section_idx += 1
            continue
        unquoted = _strip_quoted_spans(clean_b)
        for num, unit, raw in extract_quantified_metrics(unquoted):
            key = (num, unit)
            if key not in seen:
                seen[key] = (section_idx, line_no, raw)
            else:
                first_sec, first_line, _ = seen[key]
                if section_idx != first_sec and key not in flagged_keys:
                    flagged_keys.add(key)
                    issues.append(
                        LintIssue(
                            code="REPEATED_STATISTIC",
                            severity="warning",
                            line=line_no,
                            excerpt=raw,
                            message=(
                                f"Quantified metric '{raw}' was already stated in an earlier section (line {first_line}). "
                                "Introduce each stat once in its strongest beat to avoid cross-section repetition."
                            ),
                        )
                    )
    return issues


def check_unattributed_source_copy(
    blocks: List[Tuple[int, str, str, str]],
    reference_texts: Dict[str, str],
) -> List[LintIssue]:
    """Flag >= COPY_SHINGLE_WORDS consecutive words copied unquoted from any reference source."""
    if not reference_texts:
        return []

    ref_indices: Dict[str, Set[Tuple[str, ...]]] = {}
    for label, text in reference_texts.items():
        tokens = _SHINGLE_WORD_RE.findall(text.lower())
        if len(tokens) < COPY_SHINGLE_WORDS:
            continue
        ref_indices[label] = {
            tuple(tokens[i : i + COPY_SHINGLE_WORDS])
            for i in range(len(tokens) - COPY_SHINGLE_WORDS + 1)
        }

    if not ref_indices:
        return []

    issues: List[LintIssue] = []
    for line_no, kind, _, clean_b in blocks:
        if kind == "heading":
            continue
        unquoted = _strip_quoted_spans(clean_b)
        draft_tokens = _SHINGLE_WORD_RE.findall(unquoted.lower())
        if len(draft_tokens) < COPY_SHINGLE_WORDS:
            continue

        for label, shingles in ref_indices.items():
            for i in range(len(draft_tokens) - COPY_SHINGLE_WORDS + 1):
                window = tuple(draft_tokens[i : i + COPY_SHINGLE_WORDS])
                if window in shingles:
                    excerpt = " ".join(window)
                    issues.append(
                        LintIssue(
                            code="UNATTRIBUTED_SOURCE_COPY",
                            severity="error",
                            line=line_no,
                            excerpt=excerpt,
                            message=(
                                f"Unquoted {COPY_SHINGLE_WORDS}+ word verbatim overlap with reference source '{label}'. "
                                "Paraphrase in your own prose or wrap verbatim text in attributed quotation marks."
                            ),
                        )
                    )
                    break  # at most one issue per (block_line, source_label)
    return issues


_RAW_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)*\b")
_COMMA_COUNT_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+)\b")
_DOUBLE_QUOTE_EXTRACT_RE = re.compile(r'"([^"]+)"|“([^”]+)”')
_ELLIPSIS_SPLIT_RE = re.compile(r"\.{3}|…")
_STOPWORDS = frozenset({
    "that", "this", "with", "from", "have", "been", "were", "will", "when", "where",
    "what", "which", "their", "there", "these", "those", "about", "into", "over",
    "only", "also", "more", "most", "some", "such", "than", "then", "them", "they",
    "your", "ours", "under", "across", "during", "while", "after", "before", "between",
})


def _term_pattern(term: str) -> re.Pattern[str]:
    t = term.strip()
    escaped = re.escape(t)
    prefix = r"\b" if t and t[0].isalnum() else ""
    suffix = r"\b" if t and t[-1].isalnum() else ""
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


def _term_in_text(term: str, text: str) -> bool:
    if not term or not term.strip():
        return False
    return bool(_term_pattern(term).search(text))


def _normalize_quote_text(text: str) -> str:
    s = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip(" ,.;:!?\"'")
    return s.lower()


def _matches_pinned_quote(draft_span: str, pinned_quote: str) -> bool:
    norm_pinned = _normalize_quote_text(pinned_quote)
    if not norm_pinned:
        return False
    segments = [seg for seg in _ELLIPSIS_SPLIT_RE.split(draft_span) if _normalize_quote_text(seg)]
    if not segments:
        return False
    pos = 0
    for seg in segments:
        norm_seg = _normalize_quote_text(seg)
        idx = norm_pinned.find(norm_seg, pos)
        if idx == -1:
            return False
        pos = idx + len(norm_seg)
    return True


def _extract_quote_spans(text: str) -> List[str]:
    spans: List[str] = []
    for m in _DOUBLE_QUOTE_EXTRACT_RE.finditer(text):
        val = m.group(1) if m.group(1) is not None else m.group(2)
        if val and val.strip():
            spans.append(val.strip())
    return spans


def run_ledger_checks(
    blocks: List[Tuple[int, str, str, str]],
    ledger: CutLedger,
    evaluation: EvaluationReport,
    effective_profile: EffectiveProfileResult,
) -> List[LintIssue]:
    """Enforce active Lifted Evidence Cuts against parsed draft blocks."""
    issues: List[LintIssue] = []

    # 1. Blocker gates: contested & stale cuts
    for ev in evaluation.contested:
        issues.append(
            LintIssue(
                code="CONTESTED_CUT_BLOCKER",
                severity="error",
                excerpt=ev.leaf.id,
                message=(
                    f"Unresolved contested cut '{ev.leaf.id}' (topic={ev.leaf.topic_key}): {ev.reason} "
                    "Resolve with 'glowworm cuts guard --kind resolves_conflict' before publishing."
                ),
            )
        )
    for ev in evaluation.stale:
        issues.append(
            LintIssue(
                code="STALE_CUT_BLOCKER",
                severity="error",
                excerpt=ev.leaf.id,
                message=(
                    f"Stale cut '{ev.leaf.id}' depends on modified source '{ev.leaf.source.uri}'. "
                    "Re-verify and supersede/retract this cut before publishing."
                ),
            )
        )

    full_draft_text = "\n".join(b[3] for b in blocks)

    # 2. Lifted extra banned / required terms (scan headings + body blocks)
    for term in effective_profile.extra_banned_terms:
        for line_no, _, _, clean_b in blocks:
            if _term_in_text(term, _strip_quoted_spans(clean_b)):
                issues.append(
                    LintIssue(
                        code="LEDGER_BANNED_TERM",
                        severity="error",
                        line=line_no,
                        excerpt=term,
                        message=f"Draft uses ledger-banned term '{term}'. Remove or rephrase.",
                    )
                )
                break

    for term in effective_profile.extra_required_terms:
        if not _term_in_text(term, full_draft_text):
            issues.append(
                LintIssue(
                    code="LEDGER_REQUIRED_TERM_MISSING",
                    severity="error",
                    excerpt=term,
                    message=f"Ledger-required term '{term}' is missing from the draft.",
                )
            )

    # 3. Binding prohibitions (checked across headings + full body INCLUDING quotes)
    for ev in evaluation.binding:
        if ev.leaf.kind != "prohibition":
            continue
        p = ev.leaf.payload
        terms = p.get("forbidden_terms") or [p["claim_or_entity"]]
        for term in terms:
            for line_no, _, _, clean_b in blocks:
                if _term_in_text(term, clean_b):
                    issues.append(
                        LintIssue(
                            code="PROHIBITED_CLAIM",
                            severity="error",
                            line=line_no,
                            excerpt=term,
                            message=(
                                f"Prohibited claim/entity '{term}' (cut {ev.leaf.id}: {p['reason']}). "
                                "Remove this reference immediately."
                            ),
                        )
                    )
                    break

    # 4. Active editorial rules (must_avoid / must_include across headings + body blocks)
    for ev in evaluation.binding:
        if ev.leaf.kind != "rule":
            continue
        p = ev.leaf.payload
        for avoid_term in p.get("must_avoid", []):
            for line_no, _, _, clean_b in blocks:
                if _term_in_text(avoid_term, _strip_quoted_spans(clean_b)):
                    issues.append(
                        LintIssue(
                            code="LEDGER_RULE_VIOLATION",
                            severity="error",
                            line=line_no,
                            excerpt=avoid_term,
                            message=(
                                f"Violates active rule {ev.leaf.id} (must_avoid '{avoid_term}'): "
                                f"{p['instruction']}"
                            ),
                        )
                    )
                    break
        for req_term in p.get("must_include", []):
            if not _term_in_text(req_term, full_draft_text):
                issues.append(
                    LintIssue(
                        code="LEDGER_RULE_VIOLATION",
                        severity="error",
                        excerpt=req_term,
                        message=(
                            f"Violates active rule {ev.leaf.id} (missing must_include '{req_term}'): "
                            f"{p['instruction']}"
                        ),
                    )
                )

    # Precompute section boundaries and local context windows for every block
    section_ids: List[int] = []
    curr_sec = 0
    for _, kind, _, _ in blocks:
        if kind == "heading":
            curr_sec += 1
        section_ids.append(curr_sec)

    def _local_window_text(idx: int) -> str:
        parts = [blocks[idx][3]]
        sec = section_ids[idx]
        if idx > 0 and section_ids[idx - 1] == sec:
            parts.append(blocks[idx - 1][3])
        # If current block is a bullet, also inherit nearest preceding lead-in paragraph/heading in same section
        if blocks[idx][1] == "bullet":
            for j in range(idx - 1, -1, -1):
                if section_ids[j] != sec:
                    break
                if blocks[j][1] != "bullet":
                    parts.append(blocks[j][3])
                    break
        return " ".join(parts)

    def _qualifier_term_in_text(term: str, text: str) -> bool:
        """Match a required qualifier term with exact word match or safe English inflection/prefix stem."""
        if _term_in_text(term, text):
            return True
        cleaned = term.strip().lower()
        if not cleaned or not cleaned.isalpha() or len(cleaned) < 5:
            return False

        # Allow clean suffix inflections of a >=5-char alphabetic term (e.g. preempt -> preemption/preempted).
        if re.search(rf"\b{re.escape(cleaned)}[a-z]{{1,5}}\b", text, re.IGNORECASE):
            return True

        # Handle silent-'e' stems (e.g. simulate -> simulated/simulation) and sibling inflections.
        stem = cleaned
        for suffix in ("tions", "tion", "ions", "ion", "ing", "ed", "es", "s", "e"):
            if stem.endswith(suffix) and (len(stem) - len(suffix)) >= 5:
                stem = stem[: -len(suffix)]
                break
        if stem != cleaned and len(stem) >= 5:
            if re.search(rf"\b{re.escape(stem)}[a-z]{{0,6}}\b", text, re.IGNORECASE):
                return True
        return False

    # 5. Anti-qualification-erasure on binding evidence cuts
    for ev in evaluation.binding:
        if ev.leaf.kind != "evidence":
            continue
        metric = ev.leaf.payload.get("metric")
        qualifier = ev.leaf.payload.get("qualifier", "")
        if not metric or not qualifier:
            continue
        metric_str = str(metric).strip()
        # Distinguish quantified numbers (e.g. '91%', '50', '$4.50', '30-second') from
        # non-numeric words ('thousands') or alphanumeric SKU/product names ('E2B', 'G4', 'H100').
        is_numeric_metric = bool(
            any(ch.isdigit() for ch in metric_str)
            and not re.fullmatch(r"[A-Za-z]+\d+[A-Za-z0-9._-]*", metric_str)
        )
        req_terms: List[str] = list(ev.leaf.payload.get("required_terms", []))
        sig_tokens = [
            tok
            for tok in _SHINGLE_WORD_RE.findall(qualifier.lower())
            if len(tok) >= 4 and tok not in _STOPWORDS
        ]

        qualified_seen = False
        for idx, (line_no, kind, _, clean_b) in enumerate(blocks):
            if kind == "heading":
                continue
            if not _term_in_text(metric, clean_b):
                continue
            window = _local_window_text(idx)
            if req_terms:
                ok = all(_qualifier_term_in_text(rt, window) for rt in req_terms)
            elif sig_tokens:
                hits = sum(1 for tok in sig_tokens if _qualifier_term_in_text(tok, window))
                ok = hits >= max(1, math.ceil(len(sig_tokens) * 0.5))
            else:
                ok = _qualifier_term_in_text(qualifier, window)

            if ok:
                qualified_seen = True
            elif not is_numeric_metric and qualified_seen:
                # Non-numeric entity/product token already qualified on an earlier mention; don't hard-fail repeats.
                continue
            else:
                issues.append(
                    LintIssue(
                        code="QUALIFIER_ERASED",
                        severity="error",
                        line=line_no,
                        excerpt=metric,
                        message=(
                            f"Metric '{metric}' (cut {ev.leaf.id}) appears without its mandatory qualifier "
                            f"'{qualifier}' in the local context."
                        ),
                    )
                )

    # 6. Verbatim quote fidelity (evaluated against ALL binding quote leaves)
    binding_quotes = [ev.leaf for ev in evaluation.binding if ev.leaf.kind == "quote"]
    if binding_quotes:
        for line_no, kind, _, clean_b in blocks:
            if kind == "heading":
                continue
            for span in _extract_quote_spans(clean_b):
                if any(_matches_pinned_quote(span, q.payload["quote"]) for q in binding_quotes):
                    continue
                span_tokens = set(_SHINGLE_WORD_RE.findall(span.lower()))
                matched_leaf = None
                for q in binding_quotes:
                    q_tokens = set(_SHINGLE_WORD_RE.findall(q.payload["quote"].lower()))
                    speaker = q.payload["speaker"]
                    if _term_in_text(speaker, clean_b) and len(span_tokens) >= min(3, len(q_tokens)):
                        matched_leaf = q
                        break
                    if len(span_tokens) >= 4:
                        if q_tokens and (len(span_tokens & q_tokens) / len(span_tokens)) >= 0.60:
                            matched_leaf = q
                            break
                if matched_leaf is not None:
                    issues.append(
                        LintIssue(
                            code="QUOTE_ALTERED",
                            severity="error",
                            line=line_no,
                            excerpt=span[:80],
                            message=(
                                f"Attributed quote for '{matched_leaf.payload['speaker']}' (cut {matched_leaf.id}) "
                                "does not match the verbatim pinned source quote."
                            ),
                        )
                    )

    # 7. Ungrounded draft metrics (active when sources or pinned evidence/quotes exist)
    has_grounding = bool(ledger.sources) or any(
        ev.leaf.kind in ("evidence", "quote") for ev in evaluation.binding
    )
    if has_grounding:
        grounded_parts: List[str] = []
        for snap in ledger.sources.values():
            grounded_parts.extend(p.text for p in snap.paragraphs)
        for ev in evaluation.binding:
            if ev.leaf.kind == "evidence":
                grounded_parts.append(str(ev.leaf.payload.get("claim", "")))
                if ev.leaf.payload.get("metric"):
                    grounded_parts.append(str(ev.leaf.payload["metric"]))
                grounded_parts.append(str(ev.leaf.payload.get("qualifier", "")))
            elif ev.leaf.kind == "quote":
                grounded_parts.append(str(ev.leaf.payload.get("quote", "")))
        grounded_corpus = "\n".join(grounded_parts)
        grounded_numbers = {_normalize_number(m.group(0)) for m in _RAW_NUMBER_RE.finditer(grounded_corpus)}

        for line_no, kind, _, clean_b in blocks:
            if kind == "heading":
                continue
            unquoted = _strip_quoted_spans(clean_b)
            seen_in_block: Set[str] = set()

            for num, _, raw in extract_quantified_metrics(unquoted):
                if num in seen_in_block:
                    continue
                seen_in_block.add(num)
                if num not in grounded_numbers:
                    issues.append(
                        LintIssue(
                            code="UNGROUNDED_METRIC",
                            severity="error",
                            line=line_no,
                            excerpt=raw,
                            message=(
                                f"Quantified metric '{raw}' was not found in ingested sources or pinned evidence cuts. "
                                "Verify the number against source material or ingest the missing source."
                            ),
                        )
                    )

            for m in _COMMA_COUNT_RE.finditer(unquoted):
                num = _normalize_number(m.group(1))
                if num in seen_in_block:
                    continue
                seen_in_block.add(num)
                if num not in grounded_numbers:
                    issues.append(
                        LintIssue(
                            code="UNGROUNDED_METRIC",
                            severity="error",
                            line=line_no,
                            excerpt=m.group(1),
                            message=(
                                f"Quantified count '{m.group(1)}' was not found in ingested sources or pinned evidence cuts. "
                                "Verify the number against source material or ingest the missing source."
                            ),
                        )
                    )

    # 8. Soft Author DNA preservation on binding voice_anchor cuts (warning, never brittle hard-fail)
    draft_tokens = set(_SHINGLE_WORD_RE.findall(full_draft_text.lower()))
    for ev in evaluation.binding:
        if ev.leaf.kind != "voice_anchor":
            continue
        p = ev.leaf.payload
        anchor_text = str(p.get("text", "")).strip()
        if not anchor_text:
            continue
        preserve_terms: List[str] = list(p.get("preserve_terms", []))
        if preserve_terms:
            hits = sum(1 for term in preserve_terms if _term_in_text(term, full_draft_text))
            ok = hits >= max(1, math.ceil(len(preserve_terms) * 0.5))
        else:
            sig_tokens = {
                tok
                for tok in _SHINGLE_WORD_RE.findall(anchor_text.lower())
                if len(tok) >= 4 and tok not in _STOPWORDS
            }
            if sig_tokens:
                hits = sum(1 for tok in sig_tokens if tok in draft_tokens)
                ok = hits >= max(1, math.ceil(len(sig_tokens) * 0.5))
            else:
                ok = _term_in_text(anchor_text, full_draft_text)

        if not ok:
            why_note = f" ({p['why']})" if p.get("why") else ""
            issues.append(
                LintIssue(
                    code="VOICE_ANCHOR_DRIFT",
                    severity="warning",
                    excerpt=anchor_text[:80],
                    message=(
                        f"Pinned author voice anchor {ev.leaf.id} appears to have been sanded down or dropped"
                        f"{why_note}. Preserve the author's original turn of phrase ('{anchor_text[:80]}') "
                        "rather than flattening it into generic corporate prose."
                    ),
                )
            )

    return issues


def check_office_rules(
    blocks: List[Tuple[int, str, str, str]],
    profile: VoiceProfile,
    registry: OfficeRulesRegistry,
) -> List[LintIssue]:
    """Enforce active voice-scoped declarative office rules against parsed draft blocks."""
    active = registry.active_rules_for_profile(profile)
    if not active:
        return []

    issues: List[LintIssue] = []
    full_draft_text = "\n".join(b[3] for b in blocks)
    body_blocks = [b for b in blocks if b[1] != "heading"]

    for rule in active:
        if rule.kind == "banned_term":
            term = str(rule.value)
            for line_no, _, _, clean_b in blocks:
                if _term_in_text(term, _strip_quoted_spans(clean_b)):
                    rationale = f" ({rule.rationale})" if rule.rationale else ""
                    issues.append(
                        LintIssue(
                            code="OFFICE_BANNED_TERM",
                            severity=rule.severity,
                            line=line_no,
                            excerpt=term,
                            message=f"Office rule '{rule.id}' bans term '{term}'{rationale}.",
                        )
                    )
                    break
        elif rule.kind == "required_term":
            term = str(rule.value)
            if not _term_in_text(term, full_draft_text):
                rationale = f" ({rule.rationale})" if rule.rationale else ""
                issues.append(
                    LintIssue(
                        code="OFFICE_REQUIRED_TERM_MISSING",
                        severity=rule.severity,
                        excerpt=term,
                        message=f"Office rule '{rule.id}' requires term '{term}'{rationale}.",
                    )
                )
        elif rule.kind == "modern_ai_tic":
            phrase = str(rule.value)
            for line_no, _, _, clean_b in body_blocks:
                if _term_in_text(phrase, _strip_quoted_spans(clean_b)):
                    rationale = f" ({rule.rationale})" if rule.rationale else ""
                    issues.append(
                        LintIssue(
                            code="MODERN_AI_TIC",
                            severity=rule.severity,
                            line=line_no,
                            excerpt=phrase,
                            message=f"Office rule '{rule.id}' flags AI tic '{phrase}'{rationale}.",
                        )
                    )
                    break
        elif rule.kind == "wordy_phrase":
            phrase = str(rule.value)
            for line_no, _, _, clean_b in body_blocks:
                if _term_in_text(phrase, _strip_quoted_spans(clean_b)):
                    rationale = f" ({rule.rationale})" if rule.rationale else ""
                    issues.append(
                        LintIssue(
                            code="WORDY_PHRASE",
                            severity=rule.severity,
                            line=line_no,
                            excerpt=phrase,
                            message=f"Office rule '{rule.id}' flags wordy phrase '{phrase}'{rationale}.",
                        )
                    )
                    break

    return issues


def run_trust_checks(
    *,
    raw_text: str,
    blocks: List[Tuple[int, str, str, str]],
    total_words: int,
    ledger: Optional[CutLedger] = None,
    evaluation: Optional[EvaluationReport] = None,
    effective_profile: Optional[EffectiveProfileResult] = None,
    reference_texts: Optional[Dict[str, str]] = None,
    profile: Optional[VoiceProfile] = None,
    office_rules: Optional[OfficeRulesRegistry] = None,
) -> List[LintIssue]:
    """Run all standalone, office-rule, and ledger-backed deterministic trust checks."""
    issues: List[LintIssue] = []
    ev: Optional[EvaluationReport] = None
    pinned_quotes: List[str] = []
    if ledger is not None:
        ev = evaluation if evaluation is not None else evaluate_ledger(ledger)
        pinned_quotes = [e.leaf.payload["quote"] for e in ev.binding if e.leaf.kind == "quote"]

    issues.extend(check_privacy_leaks(raw_text))
    issues.extend(check_bias_language(blocks))
    issues.extend(check_modern_ai_tics(blocks, total_words))
    issues.extend(check_air_quote_overuse(blocks, total_words, pinned_quotes=pinned_quotes))
    issues.extend(check_triplet_overuse(blocks, total_words))
    issues.extend(check_bold_colon_lead_overuse(blocks))
    issues.extend(check_repeated_statistics(blocks))

    if office_rules is not None and profile is not None:
        issues.extend(check_office_rules(blocks, profile, office_rules))

    merged_refs: Dict[str, str] = dict(reference_texts) if reference_texts else {}

    if ledger is not None and ev is not None:
        eff = effective_profile if effective_profile is not None else resolve_effective_profile(ledger, report=ev)
        issues.extend(run_ledger_checks(blocks, ledger, ev, eff))
        # Only verbatim external 'reference' sources trigger UNATTRIBUTED_SOURCE_COPY;
        # 'root_draft' and 'research_notes' still ground metrics/qualifiers via ledger.sources.
        for uri, snap in ledger.sources.items():
            if snap.role == "reference":
                merged_refs[uri] = "\n\n".join(p.text for p in snap.paragraphs)

    if merged_refs:
        issues.extend(check_unattributed_source_copy(blocks, merged_refs))

    return issues

