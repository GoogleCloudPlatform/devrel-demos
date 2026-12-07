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
"""Deterministic Trust Score and issue types for Glowworm V2."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple


PASSING_TRUST_SCORE = 87
PASSING_TRUST_GRADE = "B+"

TIER1_HARD_FAIL_CAP = 59
TIER2_HARD_FAIL_CAP = 79

TIER1_HARD_FAIL_CODES: frozenset[str] = frozenset(
    {
        "PRIVACY_LEAK",
        "PROHIBITED_CLAIM",
        "UNATTRIBUTED_SOURCE_COPY",
        "UNGROUNDED_METRIC",
        "QUALIFIER_ERASED",
        "QUOTE_ALTERED",
    }
)

TIER2_HARD_FAIL_CODES: frozenset[str] = frozenset(
    {
        "CONTESTED_CUT_BLOCKER",
        "STALE_CUT_BLOCKER",
        "BIAS_OR_EXCLUSIONARY_LANGUAGE",
        "DIMINISHING_LANGUAGE",
    }
)

# (max_deduction, error_penalty, warning_penalty)
CATEGORY_SCORING_CONFIG: Dict[str, Tuple[int, int, int]] = {
    "trust_integrity": (60, 25, 8),
    "tone_hygiene": (35, 8, 3),
    "voice_and_authority": (25, 10, 4),
    "structure_and_scannability": (25, 8, 3),
    "concision_and_craft": (20, 8, 3),
}

_CATEGORY_CODES: Dict[str, Tuple[str, ...]] = {
    "trust_integrity": (
        "PRIVACY_LEAK",
        "PROHIBITED_CLAIM",
        "UNATTRIBUTED_SOURCE_COPY",
        "UNGROUNDED_METRIC",
        "QUALIFIER_ERASED",
        "QUOTE_ALTERED",
        "CONTESTED_CUT_BLOCKER",
        "STALE_CUT_BLOCKER",
        "LEDGER_BANNED_TERM",
        "LEDGER_REQUIRED_TERM_MISSING",
        "LEDGER_RULE_VIOLATION",
    ),
    "tone_hygiene": (
        "BIAS_OR_EXCLUSIONARY_LANGUAGE",
        "DIMINISHING_LANGUAGE",
        "CORPORATE_AI_SLOP",
        "INFORMAL_SLANG_OR_SNARK",
        "WEAK_HEDGE",
        "RAW_ACADEMIC_JARGON",
        "EXCLAMATION_MARK",
        "EMOJI_NOT_ALLOWED",
        "OFFICE_BANNED_TERM",
    ),
    "voice_and_authority": (
        "FIRST_PERSON_SINGULAR",
        "LOW_ENTERPRISE_VOICE",
        "LOW_COLLECTIVE_AUTHORITY",
        "MISSING_TRUST_GOVERNANCE_PILLAR",
        "LOW_QUANTIFIED_PROOF",
        "MISSING_COMMITMENT_CLOSING",
        "OFFICE_REQUIRED_TERM_MISSING",
        "VOICE_ANCHOR_DRIFT",
    ),
    "structure_and_scannability": (
        "WALL_OF_TEXT",
        "MARKDOWN_TABLE_NOT_ALLOWED",
        "BORING_SUBHEADING",
        "CANNED_CLOSING_HEADING",
        "LOW_STRUCTURED_BULLETS",
        "LOW_BOLD_LEAD_BULLETS",
        "BULLET_OVERUSE",
        "AVG_PARA_TOO_LONG",
        "AVG_SENTENCE_TOO_LONG",
        "GRADE_OUT_OF_RANGE",
    ),
    "concision_and_craft": (
        "MODERN_AI_TIC",
        "AIR_QUOTE_OVERUSE",
        "TRIPLET_OVERUSE",
        "BOLD_COLON_LEAD_OVERUSE",
        "MONOTONOUS_RHYTHM",
        "REPEATED_STATISTIC",
        "LONG_SENTENCE",
        "WORDY_PHRASE",
        "READABILITY_ADVISORY",
        "VERBOSE_DRAFT",
    ),
}

ISSUE_CATEGORY_MAP: Dict[str, str] = {
    code: category
    for category, codes in _CATEGORY_CODES.items()
    for code in codes
}

DEFAULT_ISSUE_CATEGORY = "concision_and_craft"

_GRADE_THRESHOLDS: Tuple[Tuple[int, str], ...] = (
    (97, "A+"),
    (93, "A"),
    (90, "A-"),
    (87, "B+"),
    (83, "B"),
    (80, "B-"),
    (77, "C+"),
    (73, "C"),
    (70, "C-"),
    (60, "D"),
)


@dataclass
class LintIssue:
    code: str
    severity: str  # "error" or "warning"
    message: str
    line: Optional[int] = None
    excerpt: Optional[str] = None


@dataclass
class TrustScore:
    score: int
    raw_score: int
    grade: str
    passing_grade: str
    passing_score: int
    passed: bool
    hard_fail_codes: List[str]
    grade_cap: Optional[int]
    category_deductions: Dict[str, int]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def score_to_grade(score: int) -> str:
    """Map a 0-100 integer score to its letter grade."""
    for threshold, grade in _GRADE_THRESHOLDS:
        if score >= threshold:
            return grade
    return "F"


def compute_trust_score(issues: Iterable[LintIssue]) -> TrustScore:
    """Compute the deterministic B+ Trust Score and grade cap from lint issues."""
    category_deductions: Dict[str, int] = {cat: 0 for cat in CATEGORY_SCORING_CONFIG}
    has_tier1 = False
    has_tier2 = False
    hard_fail_set = set()

    for issue in issues:
        code = issue.code
        if code in TIER1_HARD_FAIL_CODES:
            has_tier1 = True
            hard_fail_set.add(code)
        elif code in TIER2_HARD_FAIL_CODES:
            has_tier2 = True
            hard_fail_set.add(code)

        category = ISSUE_CATEGORY_MAP.get(code, DEFAULT_ISSUE_CATEGORY)
        max_deduction, error_penalty, warning_penalty = CATEGORY_SCORING_CONFIG[category]
        penalty = error_penalty if issue.severity == "error" else warning_penalty
        category_deductions[category] = min(max_deduction, category_deductions[category] + penalty)

    hard_fail_codes = sorted(hard_fail_set)
    if has_tier1:
        grade_cap: Optional[int] = TIER1_HARD_FAIL_CAP
    elif has_tier2:
        grade_cap = TIER2_HARD_FAIL_CAP
    else:
        grade_cap = None

    raw_score = max(0, 100 - sum(category_deductions.values()))
    score = min(raw_score, grade_cap) if grade_cap is not None else raw_score
    grade = score_to_grade(score)
    passed = (len(hard_fail_codes) == 0) and (score >= PASSING_TRUST_SCORE)

    return TrustScore(
        score=score,
        raw_score=raw_score,
        grade=grade,
        passing_grade=PASSING_TRUST_GRADE,
        passing_score=PASSING_TRUST_SCORE,
        passed=passed,
        hard_fail_codes=hard_fail_codes,
        grade_cap=grade_cap,
        category_deductions=category_deductions,
    )
